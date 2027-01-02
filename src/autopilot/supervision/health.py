# SPDX-License-Identifier: Apache-2.0
"""Local health evaluation and minimal loopback health endpoint.

Plan section: 7 (health checks distinguish idle/running/degraded/stopped,
report supervisor state/current task/stop reason/stall state, expose no
secrets, local and minimal) and section 5 (supervision boundary).
Boundary: stdlib plus core state/ledger/process helpers only; consumes plain
state mappings and never imports provider/harness implementations, TUI, or
legacy code.
"""

from __future__ import annotations

import json
import os
import threading
import urllib.request
from dataclasses import dataclass, field
from enum import Enum
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Mapping

from autopilot.core.errors import ConfigError
from autopilot.core.ledger import Ledger, cost_summary, scrub
from autopilot.core.process import (
    PID_FILENAME,
    pid_entry_alive,
    pid_entry_ticks,
    process_alive,
    read_pid_file,
    supervisor_lock_held,
)
from autopilot.core.state import StateStore, health_snapshot, task_entries
from .config import (
    DEFAULT_HEALTH_HOST,
    DEFAULT_HEALTH_PORT,
    SupervisionConfig,
    load_supervision_config,
    validate_host,
)

_ACTIVE = frozenset({"claimed", "running", "verifying"})
# Bounded ledger tail for per-request health evaluation (large ledgers must
# not make /health probes O(file size)).
HEALTH_LEDGER_MAX_BYTES = 1 << 20
HEALTH_LEDGER_MAX_EVENTS = 2000


class HealthStatus(str, Enum):
    IDLE = "idle"
    RUNNING = "running"
    DEGRADED = "degraded"
    STOPPED = "stopped"


@dataclass(frozen=True)
class HealthReport:
    status: HealthStatus
    live: bool = True
    ready: bool = True
    detail: str = ""
    issues: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "live": self.live,
            "ready": self.ready,
            "detail": self.detail,
            "issues": list(self.issues),
        }


def evaluate_health(
    state: Mapping[str, Any] | None,
    *,
    stop_requested: bool = False,
    degraded: bool = False,
    ledger_ok: bool = True,
    issues: tuple[str, ...] = (),
) -> HealthReport:
    """Classify run health; STOP always wins over idle/running."""
    snapshot = health_snapshot(
        state,
        stop_requested=stop_requested,
        degraded=degraded,
        ledger_ok=ledger_ok,
        issues=issues,
    )
    return HealthReport(
        status=HealthStatus(str(snapshot["status"])),
        live=bool(snapshot["live"]),
        ready=bool(snapshot["ready"]),
        detail=str(snapshot["detail"]),
        issues=tuple(snapshot["issues"]),
    )


def _state_file_unreadable(store: StateStore) -> bool:
    """True when state.json exists but cannot be parsed as a JSON object."""
    if not store.state_path.exists():
        return False
    try:
        parsed = json.loads(store.state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return True
    return not isinstance(parsed, dict)


def _pid_entry_unverified(entry: Mapping[str, Any] | None) -> bool:
    """True when a live PID cannot be tied to the supervisor via ticks.

    A live PID with no usable start-time identity (legacy bare integer,
    corrupt value) may be a foreign/recycled process, so it must not be
    reported as the running leader.
    """
    if entry is None or pid_entry_ticks(entry) is not None:
        return False
    try:
        pid = int(entry.get("pid"))
    except (TypeError, ValueError, OverflowError):
        return False
    return process_alive(pid)


def health_payload(
    state_dir: Path,
    *,
    state: Mapping[str, Any] | None = None,
    issues: tuple[str, ...] | list[str] = (),
    degraded: bool = False,
) -> dict[str, Any]:
    """Build the local health payload from state, ledger, STOP, and leader pid."""
    store = StateStore(Path(state_dir))
    state_unreadable = state is None and _state_file_unreadable(store)
    current_state = (
        dict(state) if isinstance(state, Mapping) else store.read_state()
    )
    ledger = Ledger(store.ledger_path)
    ledger_ok = True
    try:
        if ledger.path.exists() and (
            not ledger.path.is_file() or not os.access(ledger.path, os.R_OK)
        ):
            ledger_ok = False
    except OSError:
        ledger_ok = False
    events = (
        ledger.read_tail(
            max_bytes=HEALTH_LEDGER_MAX_BYTES,
            max_events=HEALTH_LEDGER_MAX_EVENTS,
        )
        if ledger_ok
        else []
    )
    stop_requested = store.stop_requested()
    found: list[str] = list(issues)
    is_degraded = bool(degraded)
    if state_unreadable:
        found.append("state_unreadable")
        is_degraded = True
    if not ledger_ok:
        found.append("ledger_unreadable")
        is_degraded = True
    pid_path = store.state_dir / PID_FILENAME
    entry = read_pid_file(pid_path)
    # Only a PID whose start ticks tie it to the live process can be published
    # as the supervisor identity. The leader lock is a separate liveness proof:
    # when it is held, the supervisor is alive even if the pid file is stale,
    # but an unverifiable or foreign entry must not be reported (and must not
    # mask a crash) as the leader.
    pid_verified = bool(entry is not None and pid_entry_alive(entry))
    leader_alive = pid_verified or supervisor_lock_held(state_dir)
    if entry is not None and not pid_verified and not stop_requested:
        unverified = _pid_entry_unverified(entry)
        if unverified:
            found.append("supervisor_pid_identity_unverified")
            if not leader_alive:
                is_degraded = True
        elif not leader_alive:
            found.append("stale_supervisor_pid")
            is_degraded = True
    if entry is None and not leader_alive and not stop_requested:
        active = any(
            isinstance(task, Mapping)
            and str(task.get("state", "")) in _ACTIVE
            for task in task_entries(current_state)
        )
        if current_state.get("running") or active:
            found.append("supervisor_not_running")
            is_degraded = True
    snapshot = health_snapshot(
        current_state,
        events,
        stop_requested=stop_requested,
        degraded=is_degraded,
        ledger_ok=ledger_ok,
        issues=tuple(found),
    )
    stop_reason = str(current_state.get("stop_reason") or "")
    if stop_requested and not stop_reason:
        # An empty state reason falls back to the STOP file reason; a
        # persisted state reason always wins. (The previous second branch
        # was unreachable: ``stop_reason`` is derived from
        # ``current_state.get("stop_reason")``, so both conditions were
        # equivalent.)
        stop_reason = store.stop_reason() or stop_reason
    if not stop_reason:
        stop_reason = snapshot.get("stop_reason", "")
    snapshot["stop_reason"] = stop_reason
    supervisor = dict(snapshot.get("supervisor") or {})
    supervisor["stop_reason"] = stop_reason or None
    supervisor["pid"] = entry.get("pid") if pid_verified else None
    supervisor["leader_alive"] = leader_alive
    snapshot["supervisor"] = supervisor
    snapshot["cost"] = cost_summary(events)
    snapshot["updated_at"] = str(current_state.get("updated_at") or "")
    snapshot["state_dir"] = str(store.state_dir)
    return scrub(snapshot)


def _handler_for(state_dir: Path):
    root = Path(state_dir)

    class HealthHandler(BaseHTTPRequestHandler):
        server_version = "AutopilotHealth/1"
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, code: int, payload: Mapping[str, Any]) -> None:
            body = json.dumps(payload, sort_keys=True).encode("utf-8")
            try:
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            except OSError:
                # Client disconnected mid-request; never crash the server thread.
                return

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path in {"/health", "/healthz"}:
                try:
                    payload = health_payload(root)
                except Exception as exc:  # pragma: no cover - defensive
                    self._send_json(
                        500,
                        {
                            "status": "degraded",
                            "live": True,
                            "ready": False,
                            "detail": f"health_error:{exc.__class__.__name__}",
                            "issues": ["health_error"],
                        },
                    )
                    return
                self._send_json(200, payload)
                return
            self._send_json(404, {"error": "not_found"})

        def _method_not_allowed(self) -> None:
            self._send_json(405, {"error": "method_not_allowed"})

        def do_POST(self) -> None:  # noqa: N802
            self._method_not_allowed()

        def do_PUT(self) -> None:  # noqa: N802
            self._method_not_allowed()

        def do_PATCH(self) -> None:  # noqa: N802
            self._method_not_allowed()

        def do_DELETE(self) -> None:  # noqa: N802
            self._method_not_allowed()

    return HealthHandler


def create_health_server(
    state_dir: Path,
    *,
    host: str = "127.0.0.1",
    port: int = 0,
) -> ThreadingHTTPServer:
    """Create a loopback health HTTP server (default bind 127.0.0.1)."""
    server = ThreadingHTTPServer((host, int(port)), _handler_for(Path(state_dir)))
    server.daemon_threads = True
    return server


def resolve_health_bind(
    *,
    config: SupervisionConfig | None = None,
    state_dir: Path | str | None = None,
    config_path: Path | str | None = None,
    host: str | None = None,
    port: int | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[str, int]:
    """Resolve health bind host/port: CLI > env > central config > safe default."""
    source = os.environ if env is None else env
    cfg = config or load_supervision_config(
        config_path, state_dir=state_dir, env=source
    )
    resolved_host = (
        (host or "").strip()
        or str(source.get("AUTOPILOT_HEALTH_HOST", "") or "").strip()
        or cfg.health.host
        or DEFAULT_HEALTH_HOST
    )
    resolved_host = validate_host(resolved_host)
    raw_port: Any = port
    if raw_port is None:
        env_port = str(source.get("AUTOPILOT_HEALTH_PORT", "") or "").strip()
        raw_port = env_port if env_port else cfg.health.port
    if isinstance(raw_port, bool):
        raise ConfigError(f"invalid health port: {raw_port!r}")
    try:
        resolved_port = int(raw_port)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ConfigError(f"invalid health port: {raw_port!r}") from exc
    if resolved_port < 0 or resolved_port > 65535:
        raise ConfigError(f"health port out of range: {resolved_port}")
    return resolved_host, resolved_port


def serve_health(
    state_dir: Path,
    *,
    host: str | None = None,
    port: int | None = None,
    config: SupervisionConfig | None = None,
    config_path: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> int:
    """Serve the minimal local health endpoint until interrupted.

    Bind defaults come from the central supervision config (safe default
    ``127.0.0.1:18765``, avoiding common dev/proxy port collisions);
    ``--host``/``--port`` and
    ``AUTOPILOT_HEALTH_HOST``/``AUTOPILOT_HEALTH_PORT`` override it.
    """
    resolved_host, resolved_port = resolve_health_bind(
        config=config,
        state_dir=state_dir,
        config_path=config_path,
        host=host,
        port=port,
        env=env,
    )
    try:
        server = create_health_server(
            state_dir, host=resolved_host, port=resolved_port
        )
    except OSError as exc:
        raise ConfigError(
            f"cannot bind health endpoint {resolved_host}:{resolved_port}: {exc}"
        ) from exc
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        return 0
    finally:
        server.server_close()
    return 0


def health_endpoint_smoke(state_dir: Path) -> dict[str, Any]:
    """Start an ephemeral loopback endpoint, fetch /health, and validate it."""
    server = create_health_server(state_dir, host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[:2]
        url = f"http://{host}:{port}/health"
        with urllib.request.urlopen(url, timeout=5) as response:
            if response.status != 200:
                raise RuntimeError(f"health endpoint status {response.status}")
            payload = json.loads(response.read().decode("utf-8"))
        required = {
            "status",
            "live",
            "ready",
            "supervisor",
            "current_task",
            "stop_requested",
            "stop_reason",
            "stall",
        }
        missing = sorted(required - set(payload))
        if missing:
            raise RuntimeError(f"health payload missing keys: {missing}")
        if payload.get("status") not in {"idle", "running", "degraded", "stopped"}:
            raise RuntimeError(f"unexpected health status: {payload.get('status')!r}")
        return payload
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


__all__ = [
    "DEFAULT_HEALTH_HOST",
    "DEFAULT_HEALTH_PORT",
    "HealthReport",
    "HealthStatus",
    "create_health_server",
    "evaluate_health",
    "health_endpoint_smoke",
    "health_payload",
    "resolve_health_bind",
    "serve_health",
]
