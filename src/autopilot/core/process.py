# SPDX-License-Identifier: Apache-2.0
"""PID-safe process identity, leader locking, and process-group cleanup.

Plan section: 7 (Autonomy & Supervision: PID-safe restart semantics, stale PID
handling, duplicate-leader refusal, orphan process-group cleanup) and section 5
(supervision uses process helpers without provider/harness implementations).
Boundary: stdlib only; no provider, harness, TUI, or legacy imports.
"""

from __future__ import annotations

import fcntl
import json
import os
import signal
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

PID_FILENAME = "supervisor.pid"
LOCK_FILENAME = "supervisor.lock"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _proc_stat_fields(pid: int) -> list[str] | None:
    try:
        raw = Path(f"/proc/{int(pid)}/stat").read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return None
    marker = raw.rfind(")")
    if marker < 0:
        return None
    tail = raw[marker + 1 :].strip().split()
    if len(tail) < 20:
        return None
    # Field 3 (state) is tail[0]; field 22 (starttime) is tail[19].
    return tail


def process_start_ticks(pid: int) -> int | None:
    """Return the kernel start-time ticks for ``pid`` (reuse-safe identity)."""
    fields = _proc_stat_fields(pid)
    if fields is None:
        return None
    try:
        return int(fields[19])
    except (IndexError, ValueError):
        return None


def process_state(pid: int) -> str | None:
    fields = _proc_stat_fields(pid)
    if fields is None:
        return None
    return fields[0] if fields else None


def process_alive(pid: int | None, *, start_ticks: int | None = None) -> bool:
    """Check liveness; a recycled PID with different start ticks is not live."""
    if pid is None or isinstance(pid, bool):
        return False
    try:
        value = int(pid)
    except (TypeError, ValueError):
        return False
    if value <= 0:
        return False
    try:
        os.kill(value, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    except OSError:
        return False
    state = process_state(value)
    if state in {"Z", "X", "x"}:
        return False
    if start_ticks is not None:
        if isinstance(start_ticks, bool):
            return False
        try:
            expected_ticks = int(start_ticks)
        except (TypeError, ValueError):
            return False
        current = process_start_ticks(value)
        if current is None or current != expected_ticks:
            return False
    return True


def process_group_alive(pgid: int | None) -> bool:
    if pgid is None or isinstance(pgid, bool):
        return False
    try:
        value = int(pgid)
    except (TypeError, ValueError):
        return False
    if value <= 1:
        return False
    try:
        os.killpg(value, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    # killpg(0) also succeeds for unreaped zombies; require a live member.
    try:
        entries = list(Path("/proc").iterdir())
    except OSError:
        return True
    scanned = False
    for entry in entries:
        if not entry.name.isdigit():
            continue
        fields = _proc_stat_fields(int(entry.name))
        if fields is None or len(fields) < 3:
            continue
        try:
            member_pgid = int(fields[2])
        except (IndexError, ValueError):
            continue
        if member_pgid != value:
            continue
        scanned = True
        if fields[0] not in {"Z", "X", "x"}:
            return True
    if scanned:
        return False
    return True


def terminate_process_group(pgid: int | None, *, grace_s: float = 2.0) -> bool:
    """Terminate a recorded process group; never targets pid 1 or our own group."""
    if pgid is None or isinstance(pgid, bool):
        return False
    try:
        value = int(pgid)
    except (TypeError, ValueError):
        return False
    if value <= 1 or value == os.getpgrp():
        return False
    if not process_group_alive(value):
        return False
    try:
        os.killpg(value, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    deadline = time.monotonic() + max(0.0, float(grace_s))
    while time.monotonic() < deadline:
        if not process_group_alive(value):
            return True
        time.sleep(0.05)
    try:
        os.killpg(value, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    time.sleep(0.05)
    return not process_group_alive(value)


def read_pid_file(path: Path) -> dict[str, Any] | None:
    """Read a JSON PID file; tolerate stale/legacy plain-int content."""
    path = Path(path)
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        try:
            parsed = {"pid": int(raw.split()[0])}
        except (ValueError, IndexError):
            return None
    if isinstance(parsed, int) and not isinstance(parsed, bool):
        return {"pid": parsed}
    if isinstance(parsed, Mapping):
        return dict(parsed)
    return None


def write_pid_file(path: Path, entry: Mapping[str, Any]) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(entry)
    payload.setdefault("pid", os.getpid())
    payload.setdefault("pgid", os.getpgrp())
    payload.setdefault("started_at", _utc_now())
    if "start_ticks" not in payload:
        payload["start_ticks"] = process_start_ticks(int(payload["pid"]))
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f"{path.name}.",
        suffix=".tmp",
    )
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    return path


def clear_pid_file(path: Path, *, expected_pid: int | None = None) -> bool:
    path = Path(path)
    entry = read_pid_file(path)
    if entry is None:
        return False
    if expected_pid is not None:
        try:
            if int(entry.get("pid")) != int(expected_pid):
                return False
        except (TypeError, ValueError):
            return False
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True


def _valid_start_ticks(value: Any) -> int | None:
    """Return integer start ticks from a pid entry, or None if unusable.

    Bools and unparseable values are deliberately not coerced: a corrupt
    ``start_ticks`` must not silently become "any live PID counts".
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def pid_entry_ticks(entry: Mapping[str, Any] | None) -> int | None:
    """Return the recorded start ticks for a pid entry, if usable."""
    if not isinstance(entry, Mapping):
        return None
    return _valid_start_ticks(entry.get("start_ticks"))


def pid_entry_alive(entry: Mapping[str, Any] | None) -> bool:
    """True only when the entry's PID still holds the recorded identity.

    A missing or unparseable ``start_ticks`` cannot tie the PID to a process,
    so it is not treated as proof of liveness: a reused or foreign PID would
    otherwise mask a dead supervisor.
    """
    if not isinstance(entry, Mapping):
        return False
    ticks = _valid_start_ticks(entry.get("start_ticks"))
    if ticks is None:
        return False
    try:
        pid = int(entry.get("pid"))
    except (TypeError, ValueError, OverflowError):
        return False
    return process_alive(pid, start_ticks=ticks)


def supervisor_lock_held(state_dir: Path) -> bool:
    """True while the supervisor leader lock is held by a live leader.

    ``flock`` is released automatically when the leader exits, so a held lock
    is positive proof of a running supervisor even if the PID file is stale,
    missing, or lacks start-time identity. A free or missing lock proves no
    live leader.
    """
    path = Path(state_dir) / LOCK_FILENAME
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def supervisor_leader_alive(
    entry: Mapping[str, Any] | None, state_dir: Path
) -> bool:
    """True when a live supervisor leader can be proven.

    A verified PID entry (matching start ticks) is authoritative. When it is
    missing/unverifiable, the leader lock is the fallback: a held lock proves
    a live leader, while a free lock means the PID entry cannot be trusted
    (a live but foreign PID with an unverifiable entry must not mask a crash).
    """
    if entry is not None:
        ticks = pid_entry_ticks(entry)
        if ticks is not None:
            try:
                pid = int(entry.get("pid"))
            except (TypeError, ValueError, OverflowError):
                pid = None
            if pid is not None and process_alive(pid, start_ticks=ticks):
                return True
    return supervisor_lock_held(state_dir)


def pid_entry_pgid(entry: Mapping[str, Any] | None) -> int | None:
    if not isinstance(entry, Mapping):
        return None
    raw = entry.get("pgid")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


class LeaderLock:
    """Non-blocking exclusive flock proving a single live supervisor leader."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = Path(state_dir)
        self.path = self.state_dir / LOCK_FILENAME
        self._handle: Any | None = None

    def acquire(self) -> bool:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+", encoding="utf-8")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        try:
            handle.seek(0)
            handle.truncate()
            handle.write(f"{os.getpid()}\n")
            handle.flush()
        except OSError:
            pass
        self._handle = handle
        return True

    def release(self) -> None:
        handle = self._handle
        self._handle = None
        if handle is None:
            return
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            handle.close()
        except OSError:
            pass

    def __enter__(self) -> "LeaderLock":
        if not self.acquire():
            raise RuntimeError("supervisor leader lock already held")
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


__all__ = [
    "LOCK_FILENAME",
    "PID_FILENAME",
    "LeaderLock",
    "clear_pid_file",
    "pid_entry_alive",
    "pid_entry_pgid",
    "pid_entry_ticks",
    "process_alive",
    "process_group_alive",
    "process_start_ticks",
    "process_state",
    "read_pid_file",
    "supervisor_leader_alive",
    "supervisor_lock_held",
    "terminate_process_group",
    "write_pid_file",
]
