# SPDX-License-Identifier: Apache-2.0
"""Verification command gate: run user commands and capture per-command results.

Plan section: 4 (verify gates: exit status, output, timing are meaningful;
verification is separated from generation) and section 9 (fail closed).
Boundary: stdlib plus ``autopilot.core.ledger`` text redaction only; no
provider/harness/queue internals or legacy code.
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from autopilot.core.env import minimal_env
from autopilot.core.ledger import redact_text


def _kill_process_group(proc: subprocess.Popen[str]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass


@dataclass(frozen=True)
class CommandResult:
    command: str
    returncode: int | None
    passed: bool
    duration_s: float
    stdout_tail: str = ""
    stderr_tail: str = ""
    timed_out: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "command": self.command,
            "returncode": self.returncode,
            "passed": self.passed,
            "duration_s": round(self.duration_s, 4),
            "stdout_tail": self.stdout_tail,
            "stderr_tail": self.stderr_tail,
            "timed_out": self.timed_out,
        }


@dataclass(frozen=True)
class VerifyResult:
    passed: bool
    skipped: bool = False
    reason: str = ""
    commands: tuple[CommandResult, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "skipped": self.skipped,
            "reason": self.reason,
            "commands": [command.to_dict() for command in self.commands],
        }


def run_verify_commands(
    commands: Sequence[str],
    workspace: Path,
    *,
    timeout_s: float | None = None,
    env: Mapping[str, str] | None = None,
) -> VerifyResult:
    """Run every verify command in order; any non-zero exit fails the gate.

    Verify commands receive a minimal allowlisted environment (no provider
    keys or unrelated secrets) unless an explicit ``env`` mapping is passed.
    """
    if not commands:
        return VerifyResult(
            passed=False,
            skipped=False,
            reason="verify_commands_missing",
        )
    workspace = Path(workspace)
    if not workspace.is_dir():
        return VerifyResult(
            passed=False,
            reason=f"workspace_missing:{workspace}",
        )
    child_env = dict(env) if env is not None else minimal_env()
    results: list[CommandResult] = []
    for command in commands:
        started = time.monotonic()
        timed_out = False
        returncode: int | None
        stdout = ""
        stderr = ""
        try:
            proc = subprocess.Popen(
                command,
                shell=True,
                cwd=str(workspace),
                env=child_env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                errors="replace",
                start_new_session=True,
            )
            try:
                stdout, stderr = proc.communicate(timeout=timeout_s)
                returncode = proc.returncode
            except subprocess.TimeoutExpired:
                timed_out = True
                returncode = None
                _kill_process_group(proc)
                try:
                    stdout, stderr = proc.communicate(timeout=0.5)
                except subprocess.TimeoutExpired:
                    try:
                        proc.kill()
                    except OSError:
                        pass
                    for stream in (proc.stdout, proc.stderr):
                        try:
                            if stream is not None:
                                stream.close()
                        except OSError:
                            pass
                stdout = stdout or ""
                stderr = stderr or ""
        except OSError as exc:
            returncode = None
            stderr = str(exc)
        duration = time.monotonic() - started
        passed = (not timed_out) and returncode == 0
        results.append(
            CommandResult(
                command=command,
                returncode=returncode,
                passed=passed,
                duration_s=duration,
                stdout_tail=redact_text(stdout),
                stderr_tail=redact_text(stderr),
                timed_out=timed_out,
            )
        )
        if not passed:
            reason = "verify_timeout" if timed_out else "verify_command_failed"
            return VerifyResult(
                passed=False,
                reason=reason,
                commands=tuple(results),
            )
    return VerifyResult(
        passed=True,
        reason="verify_passed",
        commands=tuple(results),
    )
