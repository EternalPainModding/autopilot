# SPDX-License-Identifier: Apache-2.0
"""OpenCode harness adapters: real subprocess runner and deterministic stub.

Plan section: 4 (OpenCode is the default harness; adapter contract) and
section 5 (adapters are replaceable; queue logic stays unchanged).
Boundary: stdlib plus sibling harness modules and core models/errors only; no
provider/queue/TUI imports and no legacy code.
"""

from __future__ import annotations

import json
import math
import os
import re
import signal
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Mapping, Sequence

from autopilot.core.env import minimal_env
from autopilot.core.errors import ConfigError
from autopilot.core.models import Task
from .adapter import HarnessAdapter, HarnessEvent, HarnessResult, HarnessStatus
from .redact import REDACTED, redact_text

_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_COST_RE = re.compile(
    r"(?i)\b(?:total_)?cost(?:_usd)?\s*[:=]\s*\$?\s*([0-9]+(?:\.[0-9]+)?)"
)
_TOKEN_RE = re.compile(
    r"(?i)\b(input|prompt|output|completion|total)[_ ]?tokens\s*[:=]\s*([0-9]+)"
)
# Private-key blocks (PEM/PGP) can span lines; per-line redaction cannot see
# the BEGIN/END pair, so the subprocess adapter tracks open blocks.
_PEM_BEGIN_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY[A-Z0-9 ]*-----")
_PEM_END_RE = re.compile(r"-----END [A-Z0-9 ]*PRIVATE KEY[A-Z0-9 ]*-----")
# Deep-but-valid JSON should not blow the interpreter stack while looking for
# cost/token evidence; usage payloads are shallow in practice.
_MAX_USAGE_DEPTH = 32


def _resolve_placeholders(
    value: str,
    env: Mapping[str, str],
    *,
    context: str,
) -> str:
    if "{env:" not in value:
        return value
    parts: list[str] = []
    position = 0
    while True:
        start = value.find("{env:", position)
        if start == -1:
            parts.append(value[position:])
            break
        parts.append(value[position:start])
        end = value.find("}", start + 5)
        if end == -1:
            raise ConfigError(
                f"{context}: malformed environment placeholder "
                "(missing closing brace)"
            )
        name = value[start + 5 : end]
        if not _ENV_NAME.match(name):
            raise ConfigError(
                f"{context}: malformed environment placeholder name {name!r}"
            )
        resolved = env.get(name)
        if resolved is None or not str(resolved).strip():
            raise ConfigError(
                f"{context}: environment variable {name} is not set "
                "(required by placeholder)"
            )
        parts.append(str(resolved))
        position = end + 1
    return "".join(parts)


def _resolve_mapping_env(
    raw: Mapping[str, Any] | None,
    env: Mapping[str, str],
) -> dict[str, str]:
    resolved: dict[str, str] = {}
    if not raw:
        return resolved
    for key, value in raw.items():
        if value is None:
            continue
        resolved[str(key)] = _resolve_placeholders(
            str(value), env, context="harness env"
        )
    return resolved


class OpenCodeHarness(HarnessAdapter):
    """In-memory deterministic stub adapter used by tests and dry fixtures."""

    name = "opencode"

    def __init__(
        self,
        binary: str = "opencode",
        *,
        auto_complete: bool = False,
        stub_exit_code: int = 0,
        stub_changed_files: tuple[str, ...] = (),
        stub_cost_usd: float | None = None,
        stub_error_kind: str | None = None,
        stub_estimate_usd: float | None = None,
        write_files: dict[str, str] | None = None,
        stub_delay_seconds: float = 0.0,
    ) -> None:
        self.binary = binary
        self.auto_complete = auto_complete
        self.stub_exit_code = stub_exit_code
        self.stub_changed_files = tuple(stub_changed_files)
        self.stub_cost_usd = stub_cost_usd
        self.stub_error_kind = stub_error_kind
        self.stub_estimate_usd = stub_estimate_usd
        self.write_files = dict(write_files or {})
        self.stub_delay_seconds = max(0.0, float(stub_delay_seconds or 0.0))
        self._cancel_event = threading.Event()
        self._status = HarnessStatus.IDLE
        self._events: list[HarnessEvent] = []
        self._changed_files: tuple[str, ...] = ()
        self._cost_usd: float | None = None
        self._task_id: str | None = None
        self._workspace: Path | None = None
        self._error: str | None = None
        self._error_kind: str | None = None
        self._exit_code: int | None = None

    def estimate_cost(self, task: Task, model: str | None = None) -> float | None:
        return self.stub_estimate_usd

    def start(self, task: Task, workspace: Path) -> None:
        self._task_id = task.id
        self._workspace = Path(workspace)
        self._cancel_event.clear()
        self._status = HarnessStatus.RUNNING
        self._events = []
        self._changed_files = ()
        self._cost_usd = None
        self._error = None
        self._error_kind = None
        self._exit_code = None
        self._events.append(
            HarnessEvent(
                kind="started",
                message=f"stub start for task {task.id}",
                data={"harness": self.name, "task_id": task.id},
            )
        )
        workspace_root = self._workspace.resolve()
        for rel_path, content in self.write_files.items():
            target = (workspace_root / rel_path).resolve()
            try:
                target.relative_to(workspace_root)
            except ValueError as exc:
                raise ConfigError(
                    f"stub write_files path escapes workspace: {rel_path}"
                ) from exc
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        if self.auto_complete:
            if self.stub_delay_seconds > 0:
                thread = threading.Thread(
                    target=self._complete_after_delay, daemon=True
                )
                thread.start()
            else:
                self.complete_stub(
                    exit_code=self.stub_exit_code,
                    changed_files=self.stub_changed_files or tuple(self.write_files),
                    cost_usd=self.stub_cost_usd,
                    error_kind=self.stub_error_kind,
                )

    def _complete_after_delay(self) -> None:
        if self._cancel_event.wait(self.stub_delay_seconds):
            return
        if self._status is not HarnessStatus.RUNNING:
            return
        self.complete_stub(
            exit_code=self.stub_exit_code,
            changed_files=self.stub_changed_files or tuple(self.write_files),
            cost_usd=self.stub_cost_usd,
            error_kind=self.stub_error_kind,
        )

    def poll_events(self) -> list[HarnessEvent]:
        events, self._events = self._events, []
        return events

    def status(self) -> HarnessStatus:
        return self._status

    def cost(self) -> float | None:
        return self._cost_usd

    def diff(self) -> tuple[str, ...]:
        return self._changed_files

    def result(self) -> HarnessResult:
        return HarnessResult(
            completed=self._status is HarnessStatus.COMPLETED,
            exit_code=self._exit_code,
            summary="" if self._status is not HarnessStatus.COMPLETED else "stub completed",
            cost_usd=self._cost_usd,
            changed_files=self._changed_files,
            error=self._error,
            error_kind=self._error_kind,
        )

    def cancel(self) -> None:
        self._cancel_event.set()
        if self._status is HarnessStatus.RUNNING:
            self._status = HarnessStatus.CANCELLED
            self._error = "cancelled"
            self._events.append(HarnessEvent(kind="cancelled", message="stub cancelled"))

    def activity_snapshot(self) -> dict[str, Any]:
        return {
            "output_lines": len(self._events),
            "output_bytes": 0,
            "status": self._status.value,
        }

    # -- stub helpers (used by tests; not part of the adapter contract) ---
    def complete_stub(
        self,
        *,
        exit_code: int = 0,
        changed_files: tuple[str, ...] = (),
        cost_usd: float | None = None,
        error_kind: str | None = None,
    ) -> HarnessResult:
        self._exit_code = exit_code
        self._changed_files = tuple(changed_files)
        self._cost_usd = cost_usd
        if exit_code == 0:
            self._status = HarnessStatus.COMPLETED
            self._error = None
            self._error_kind = None
            self._events.append(HarnessEvent(kind="completed", message="stub completed"))
        else:
            self._status = HarnessStatus.FAILED
            self._error = f"stub exit code {exit_code}"
            self._error_kind = error_kind
            self._events.append(HarnessEvent(kind="error", message=self._error))
        return self.result()


class RealOpenCodeHarness(HarnessAdapter):
    """Subprocess adapter for ``opencode run --standalone -m <model> <prompt>``.

    The child runs in its own session/process group so cancellation and stall
    policy stop the entire agent process tree as one unit. Output is streamed
    line-by-line, redacted before leaving the adapter, and parsed for optional
    cost/token usage evidence.

    Provider configuration (endpoints, keys, headers) is owned by OpenCode
    itself (its own config/env); Autopilot only selects the model id and
    forwards an allowlisted environment plus explicitly named provider env
    variables. Autopilot's provider registry is metadata/status, not a
    runtime proxy.
    """

    name = "opencode"

    def __init__(
        self,
        binary: str | None = None,
        *,
        extra_args: Sequence[str] = (),
        env: Mapping[str, Any] | None = None,
        env_source: Mapping[str, str] | None = None,
        env_allowlist: Sequence[str] = (),
        termination_grace_s: float = 5.0,
        output_limit: int = 1000,
    ) -> None:
        self.binary = binary or os.environ.get("AUTOPILOT_OPENCODE_BIN") or "opencode"
        self.extra_args = tuple(str(arg) for arg in extra_args)
        self.env = dict(env or {})
        self.env_source = env_source
        self.env_allowlist = tuple(str(name) for name in env_allowlist if name)
        self.termination_grace_s = float(termination_grace_s)
        self.output_limit = int(output_limit)
        self._status = HarnessStatus.IDLE
        self._events: list[HarnessEvent] = []
        self._task_id: str | None = None
        self._workspace: Path | None = None
        self._proc: subprocess.Popen[str] | None = None
        self._pgid: int | None = None
        self._reader: threading.Thread | None = None
        self._lines: deque[str] = deque()
        self._lines_lock = threading.Lock()
        self._reader_done = False
        self._cancelled = False
        self._exit_code: int | None = None
        self._error: str | None = None
        self._error_kind: str | None = None
        self._cost_usd: float | None = None
        self._usage: dict[str, int] = {}
        self._total_tokens_explicit = False
        self._output_lines = 0
        self._output_bytes = 0
        self._tail: list[str] = []
        self._key_block: list[tuple[int, str]] | None = None
        self._changed_files: tuple[str, ...] = ()
        self._summary = ""

    # -- adapter contract -------------------------------------------------
    def estimate_cost(self, task: Task, model: str | None = None) -> float | None:
        # OpenCode does not expose a reliable pre-run price estimate. Unknown
        # is allowed by default; the post-run reported cost still enforces the
        # cap, and AUTOPILOT_COST_CAP_REQUIRE_ESTIMATE=1 opts into fail-closed
        # pre-claim blocking.
        return None

    def start(self, task: Task, workspace: Path) -> None:
        self._task_id = task.id
        self._workspace = Path(workspace)
        self._status = HarnessStatus.IDLE
        self._proc = None
        self._pgid = None
        self._reader = None
        self._events = []
        self._cancelled = False
        self._exit_code = None
        self._error = None
        self._error_kind = None
        self._cost_usd = None
        self._usage = {}
        self._total_tokens_explicit = False
        self._output_lines = 0
        self._output_bytes = 0
        self._tail = []
        self._key_block = None
        self._changed_files = ()
        self._summary = ""
        self._reader_done = False
        self._lines = deque()
        self._lines_lock = threading.Lock()
        env_source = self.env_source if self.env_source is not None else os.environ
        # Resolve placeholders at invocation time, not at construction time.
        binary = _resolve_placeholders(
            self.binary, env_source, context="opencode binary"
        )
        model = (
            _resolve_placeholders(task.model, env_source, context="opencode model")
            if task.model
            else None
        )
        prompt = _resolve_placeholders(
            task.prompt or "", env_source, context="opencode prompt"
        )
        extra_args = [
            _resolve_placeholders(arg, env_source, context="opencode args")
            for arg in self.extra_args
        ]
        env_overrides: dict[str, str] = {}
        env_overrides.update(self.env)
        for key in ("env", "harness_env", "opencode_env"):
            extra_env = task.extra.get(key)
            if isinstance(extra_env, Mapping):
                env_overrides.update(dict(extra_env))
        resolved_env = _resolve_mapping_env(env_overrides, env_source)

        argv = [binary, "run", "--standalone"]
        if model:
            argv.extend(["-m", model])
        if extra_args:
            argv.extend(extra_args)
        argv.append(prompt)

        child_env = minimal_env(
            env_source,
            extra_names=self.env_allowlist,
            prefixes=("OPENCODE_",),
        )
        child_env.update(resolved_env)
        self._status = HarnessStatus.RUNNING
        try:
            self._proc = subprocess.Popen(
                argv,
                cwd=str(self._workspace),
                env=child_env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                bufsize=1,
                start_new_session=True,
            )
        except OSError as exc:
            self._proc = None
            self._pgid = None
            self._status = HarnessStatus.FAILED
            self._error = f"failed to start opencode: {exc}"
            self._events.append(
                HarnessEvent(kind="error", message=redact_text(self._error))
            )
            return
        self._pgid = self._proc.pid
        self._events.append(
            HarnessEvent(
                kind="started",
                message="opencode started",
                data={
                    "harness": self.name,
                    "task_id": task.id,
                    "pid": self._proc.pid,
                    "pgid": self._pgid,
                },
            )
        )
        self._reader = threading.Thread(
            target=self._read_stream, name="opencode-output", daemon=True
        )
        self._reader.start()

    def poll_events(self) -> list[HarnessEvent]:
        self._drain_lines()
        events, self._events = self._events, []
        return events

    def status(self) -> HarnessStatus:
        if self._status is HarnessStatus.RUNNING and self._proc is not None:
            if self._proc.poll() is not None:
                self._finalize()
        return self._status

    def cost(self) -> float | None:
        self._drain_lines()
        return self._cost_usd

    def diff(self) -> tuple[str, ...]:
        if self._changed_files:
            return self._changed_files
        if self._workspace is not None:
            return self._git_changed_files(self._workspace)
        return ()

    def result(self) -> HarnessResult:
        self.status()
        return HarnessResult(
            completed=self._status is HarnessStatus.COMPLETED,
            exit_code=self._exit_code,
            summary=self._summary,
            cost_usd=self._cost_usd,
            changed_files=self._changed_files or self.diff(),
            error=self._error,
            error_kind=self._error_kind,
            usage=dict(self._usage),
        )

    def cancel(self) -> None:
        if self._status is not HarnessStatus.RUNNING:
            return
        self._cancelled = True
        self._terminate_process_group()
        self._status = HarnessStatus.CANCELLED
        self._error = "cancelled"
        self._events.append(
            HarnessEvent(kind="cancelled", message="opencode process group stopped")
        )
        if self._workspace is not None:
            self._changed_files = self._git_changed_files(self._workspace)

    def process_group_id(self) -> int | None:
        if self._status is HarnessStatus.RUNNING and self._proc is not None:
            if self._proc.poll() is None:
                return self._pgid
        return None

    def activity_snapshot(self) -> dict[str, Any]:
        self._drain_lines()
        return {
            "pid": self._pgid,
            "output_lines": self._output_lines,
            "output_bytes": self._output_bytes,
            "cost_usd": self._cost_usd,
            "status": self._status.value,
        }

    def request_checkpoint(self) -> bool:
        if self._status is not HarnessStatus.RUNNING:
            return False
        self._events.append(
            HarnessEvent(
                kind="checkpoint_requested",
                message="checkpoint requested by stall policy",
            )
        )
        return True

    # -- internals --------------------------------------------------------
    def _read_stream(self) -> None:
        proc = self._proc
        try:
            if proc is not None and proc.stdout is not None:
                for line in proc.stdout:
                    with self._lines_lock:
                        self._lines.append(line)
        finally:
            with self._lines_lock:
                self._reader_done = True
            try:
                if proc is not None and proc.stdout is not None:
                    proc.stdout.close()
            except OSError:
                pass

    def _drain_lines(self) -> None:
        while True:
            with self._lines_lock:
                if not self._lines:
                    return
                line = self._lines.popleft()
            self._handle_line(line)

    def _handle_line(self, raw_line: str) -> None:
        line = raw_line.rstrip("\r\n")
        if not line:
            return
        self._output_lines += 1
        self._output_bytes += len(raw_line)
        self._parse_cost_usage(line)
        if self._key_block is not None:
            # Inside a private-key block: collect lines until the matching end
            # marker so the multi-line block can be redacted as one unit.
            self._key_block.append((self._output_lines, line))
            if _PEM_END_RE.search(line):
                self._emit_key_block()
            return
        if _PEM_BEGIN_RE.search(line) and not _PEM_END_RE.search(line):
            # The block starts mid-line: hold it (and everything after it)
            # until the end marker instead of emitting raw key lines.
            self._key_block = [(self._output_lines, line)]
            return
        self._emit_output_line(line)

    def _emit_output_line(self, line: str) -> None:
        safe = redact_text(line, limit=self.output_limit)
        self._tail.append(safe)
        if len(self._tail) > 20:
            self._tail = self._tail[-20:]
        self._events.append(
            HarnessEvent(
                kind="output",
                message=safe,
                data={"harness": self.name, "line": self._output_lines},
            )
        )

    def _emit_key_block(self) -> None:
        held, self._key_block = self._key_block, None
        if not held:
            return
        # Every held line lies inside the block, so the whole block is secret;
        # replace it line by line without re-scanning the body.
        for seq, _ in held:
            self._tail.append(REDACTED)
            if len(self._tail) > 20:
                self._tail = self._tail[-20:]
            self._events.append(
                HarnessEvent(
                    kind="output",
                    message=REDACTED,
                    data={"harness": self.name, "line": seq},
                )
            )

    def _parse_cost_usage(self, line: str) -> None:
        parsed = False
        stripped = line.strip()
        if stripped.startswith("{") or stripped.startswith("["):
            try:
                payload = json.loads(stripped)
            except (json.JSONDecodeError, ValueError):
                payload = None
            if isinstance(payload, (dict, list)):
                self._walk_usage_payload(payload)
                parsed = True
        if not parsed:
            cost_match = _COST_RE.search(line)
            if cost_match:
                self._set_cost(cost_match.group(1))
            for match in _TOKEN_RE.finditer(line):
                self._record_token(match.group(1), match.group(2))

    def _set_cost(self, raw_value: Any) -> None:
        if isinstance(raw_value, bool):
            return
        try:
            value = (
                float(raw_value.strip().lstrip("$"))
                if isinstance(raw_value, str)
                else float(raw_value)
            )
        except (TypeError, ValueError, OverflowError):
            return
        if not math.isfinite(value) or value < 0:
            return
        # Usage evidence is monotonic for cost-cap enforcement: a later line
        # may restate a lower cumulative total or contain a misleading text
        # line, but it must never reduce a cost already observed.
        if self._cost_usd is None or value > self._cost_usd:
            self._cost_usd = value

    def _walk_usage_payload(
        self,
        payload: Any,
        token_context: bool = False,
        depth: int = 0,
    ) -> None:
        if depth > _MAX_USAGE_DEPTH:
            return
        if isinstance(payload, list):
            for item in payload:
                self._walk_usage_payload(item, token_context, depth + 1)
            return
        if not isinstance(payload, dict):
            return
        for key, value in payload.items():
            lowered = str(key).lower()
            if isinstance(value, dict):
                child_tokens = token_context or lowered in {
                    "usage",
                    "token_usage",
                    "tokens",
                    "token_counts",
                }
                self._walk_usage_payload(value, child_tokens, depth + 1)
            elif isinstance(value, list):
                self._walk_usage_payload(value, token_context, depth + 1)
            elif lowered in {"cost_usd", "total_cost_usd", "amount_usd", "cost"}:
                self._set_cost(value)
            elif lowered in {"input_tokens", "prompt_tokens"}:
                self._record_token("input", value)
            elif lowered in {"output_tokens", "completion_tokens"}:
                self._record_token("output", value)
            elif lowered in {"total_tokens"}:
                self._record_token("total", value)
            elif token_context and lowered in {"input", "prompt"}:
                self._record_token("input", value)
            elif token_context and lowered in {"output", "completion"}:
                self._record_token("output", value)
            elif token_context and lowered == "total":
                self._record_token("total", value)

    def _record_token(self, kind: str, raw_value: Any) -> None:
        if isinstance(raw_value, bool):
            return
        try:
            value = int(raw_value)
        except (TypeError, ValueError):
            return
        if value < 0:
            return
        key = {
            "input": "input_tokens",
            "prompt": "input_tokens",
            "output": "output_tokens",
            "completion": "output_tokens",
            "total": "total_tokens",
        }.get(kind.lower(), f"{kind.lower()}_tokens")
        self._usage[key] = value
        if key == "total_tokens":
            self._total_tokens_explicit = True
        elif (
            not self._total_tokens_explicit
            and "input_tokens" in self._usage
            and "output_tokens" in self._usage
        ):
            self._usage["total_tokens"] = (
                self._usage["input_tokens"] + self._usage["output_tokens"]
            )

    def _finalize(self) -> None:
        proc = self._proc
        if proc is None:
            return
        returncode = proc.poll()
        if returncode is None:
            return
        if self._reader is not None:
            self._reader.join(timeout=0.5)
        self._drain_lines()
        # A key block still open at EOF must not be emitted raw either.
        self._emit_key_block()
        try:
            if proc.stdout is not None:
                proc.stdout.close()
        except OSError:
            pass
        self._exit_code = returncode
        if self._workspace is not None:
            self._changed_files = self._git_changed_files(self._workspace)
        tail_text = "\n".join(self._tail[-3:])
        self._summary = redact_text(tail_text, limit=500)
        if self._cancelled:
            self._status = HarnessStatus.CANCELLED
            self._error = self._error or "cancelled"
        elif returncode == 0:
            self._status = HarnessStatus.COMPLETED
            self._events.append(
                HarnessEvent(kind="completed", message="opencode completed")
            )
        else:
            self._status = HarnessStatus.FAILED
            self._error = redact_text(
                tail_text or f"opencode exit code {returncode}", limit=500
            )
            self._error_kind = self._infer_error_kind(tail_text)
            self._events.append(
                HarnessEvent(kind="error", message=self._error)
            )

    @staticmethod
    def _infer_error_kind(text: str) -> str | None:
        lowered = (text or "").lower()
        if any(marker in lowered for marker in ("401", "403", "unauthorized", "invalid api key")):
            return "auth"
        if any(marker in lowered for marker in ("429", "rate limit", "too many requests")):
            return "rate_limit"
        if any(marker in lowered for marker in ("timed out", "timeout")):
            return "timeout"
        if any(marker in lowered for marker in ("quota", "credit", "payment required")):
            return "quota"
        return None

    def _terminate_process_group(self) -> None:
        proc = self._proc
        if proc is None:
            return
        pgid = self._pgid or proc.pid
        if proc.poll() is None:
            try:
                os.killpg(pgid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError, OSError):
                try:
                    proc.terminate()
                except OSError:
                    pass
            try:
                proc.wait(timeout=self.termination_grace_s)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(pgid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    try:
                        proc.kill()
                    except OSError:
                        pass
                try:
                    proc.wait(timeout=self.termination_grace_s)
                except subprocess.TimeoutExpired:
                    pass
        else:
            # Ensure no stragglers remain in the group even after leader exit.
            try:
                os.killpg(pgid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                pass
        # After the leader exits, any child that ignored SIGTERM may still be
        # alive in the same process group; kill the group as a unit.
        try:
            os.killpg(pgid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        if self._reader is not None:
            self._reader.join(timeout=0.5)
        self._drain_lines()
        try:
            if proc.stdout is not None:
                proc.stdout.close()
        except OSError:
            pass

    def _git_changed_files(self, workspace: Path) -> tuple[str, ...]:
        # ``-z`` disables git's C-quoting of unusual paths (spaces, quotes,
        # non-ASCII, backslashes), so reported paths are real workspace paths.
        try:
            completed = subprocess.run(
                ["git", "status", "--porcelain=v1", "-z"],
                cwd=str(workspace),
                capture_output=True,
                text=True,
                check=False,
                timeout=5,
            )
        except (OSError, subprocess.SubprocessError):
            return ()
        if completed.returncode != 0:
            return ()
        changed: list[str] = []
        entries = completed.stdout.split("\0")
        index = 0
        while index < len(entries):
            entry = entries[index]
            if not entry or len(entry) < 3:
                index += 1
                continue
            status = entry[:2]
            path = entry[3:]
            if status[:1] in {"R", "C"}:
                # -z emits rename/copy entries as "<status> <new>\0<old>\0";
                # keep the new path and consume the old path so it is not
                # parsed as a standalone entry.
                index += 2 if index + 1 < len(entries) else 1
            else:
                index += 1
            if path:
                changed.append(path)
        return tuple(sorted(dict.fromkeys(changed)))


# Documented alias names for callers that prefer explicit process naming.
OpenCodeProcessHarness = RealOpenCodeHarness
OpenCodeSubprocessHarness = RealOpenCodeHarness

__all__ = [
    "OpenCodeHarness",
    "OpenCodeProcessHarness",
    "OpenCodeSubprocessHarness",
    "RealOpenCodeHarness",
]
