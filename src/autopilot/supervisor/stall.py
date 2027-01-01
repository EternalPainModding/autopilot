# SPDX-License-Identifier: Apache-2.0
"""CPU-activity-window stall detection with configurable policy (no timeouts).

Plan section: 4 (stall detection uses CPU-activity windows and harness/process
activity rather than a wall-clock time limit) and section 7 (no hidden global
time limit; any timeout is explicit).
Boundary: stdlib plus core errors only; no provider/TUI/legacy imports.
"""

from __future__ import annotations

import hashlib
import math
import os
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from autopilot.core.errors import ConfigError


class StallPolicy(str, Enum):
    """Configured response when activity stops across configured windows."""

    WAIT = "wait"
    CHECKPOINT_REQUEST = "checkpoint_request"
    STOP_PROCESS_GROUP = "stop_process_group"
    END_RUN = "end_run"


_POLICY_ALIASES = {
    "wait": StallPolicy.WAIT,
    "continue": StallPolicy.WAIT,
    "checkpoint": StallPolicy.CHECKPOINT_REQUEST,
    "checkpoint_request": StallPolicy.CHECKPOINT_REQUEST,
    "request_checkpoint": StallPolicy.CHECKPOINT_REQUEST,
    "stop_process_group": StallPolicy.STOP_PROCESS_GROUP,
    "stop_group": StallPolicy.STOP_PROCESS_GROUP,
    "stop_process": StallPolicy.STOP_PROCESS_GROUP,
    "stop": StallPolicy.STOP_PROCESS_GROUP,
    "kill": StallPolicy.STOP_PROCESS_GROUP,
    "end_run": StallPolicy.END_RUN,
    "end": StallPolicy.END_RUN,
    "abort": StallPolicy.END_RUN,
}


def parse_stall_policy(value: str | StallPolicy | None) -> StallPolicy:
    """Normalize configured policy names; unknown values fail closed as config errors."""
    if isinstance(value, StallPolicy):
        return value
    text = str(value or "").strip().lower()
    if not text:
        return StallPolicy.STOP_PROCESS_GROUP
    if text in _POLICY_ALIASES:
        return _POLICY_ALIASES[text]
    raise ConfigError(f"unknown stall policy: {value!r}")


@dataclass(frozen=True)
class StallObservation:
    """One completed activity-window sample."""

    stalled: bool
    empty_windows: int
    window_s: float
    total_windows: int
    activity: tuple[str, ...] = ()
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "stalled": self.stalled,
            "empty_windows": self.empty_windows,
            "window_s": self.window_s,
            "total_windows": self.total_windows,
            "activity": list(self.activity),
            **dict(self.details),
        }


def _clock_ticks() -> float:
    try:
        return float(os.sysconf("SC_CLK_TCK"))
    except (ValueError, OSError, AttributeError):
        return 100.0


def process_group_cpu_seconds(
    pgid: int | None,
    *,
    proc_root: Path = Path("/proc"),
) -> float:
    """Sum CPU time (utime+stime) of all processes in ``pgid`` from /proc."""
    if not pgid or pgid <= 0:
        return 0.0
    ticks = _clock_ticks()
    total = 0.0
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return 0.0
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            stat_text = (entry / "stat").read_text(
                encoding="utf-8", errors="replace"
            )
        except OSError:
            continue
        close = stat_text.rfind(")")
        if close < 0:
            continue
        fields = stat_text[close + 2 :].split()
        if len(fields) < 13:
            continue
        try:
            pgrp = int(fields[2])
            utime = int(fields[11])
            stime = int(fields[12])
        except (TypeError, ValueError):
            continue
        if pgrp == pgid:
            total += (utime + stime) / ticks
    return total


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except (OSError, RuntimeError, ValueError):
        # OSError = unreadable/path issues, RuntimeError = symlink loop,
        # ValueError = not a subpath (pathlib <relative_to> semantics).
        return False


def workspace_fingerprint(
    workspace: Path,
    *,
    exclude_paths: Sequence[Path | str] = (),
) -> str:
    """Cheap deterministic workspace change fingerprint (paths/sizes/mtimes).

    ``exclude_paths`` prunes whole subtrees so autopilot's own bookkeeping
    (state, ledger, endless memory/snapshot) is not mistaken for task work
    by callers that compare fingerprints across a task or round.
    """
    root = Path(workspace)
    if not root.is_dir():
        return ""
    skip = {".git", "__pycache__", ".venv", "node_modules"}
    resolved_root = root.resolve()
    excludes: list[Path] = []
    for raw in exclude_paths:
        if raw is None:
            continue
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            candidate = root / candidate
        try:
            resolved = candidate.resolve()
        except (OSError, RuntimeError):
            # Symlink loops cannot be resolved for exclusion purposes.
            resolved = candidate
        if resolved != resolved_root:
            excludes.append(resolved)
    digest = hashlib.sha1()
    count = 0
    for current, dirs, files in os.walk(root):
        current_path = Path(current)
        kept: list[str] = []
        for name in dirs:
            if name in skip:
                continue
            path = current_path / name
            if any(_is_within(path, excluded) for excluded in excludes):
                continue
            kept.append(name)
        dirs[:] = sorted(kept)
        for name in sorted(files):
            path = current_path / name
            if excludes and any(
                _is_within(path, excluded) for excluded in excludes
            ):
                # Directory pruning above handles subtrees; also honor
                # exclusions that are single files (e.g. a lockfile or a
                # state file kept next to the workspace content).
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            rel = str(path.relative_to(root))
            digest.update(f"{rel}:{stat.st_size}:{stat.st_mtime_ns}\n".encode())
            count += 1
            if count >= 5000:
                break
        if count >= 5000:
            break
    return digest.hexdigest()


class StallDetector:
    """Windowed activity detector; never imposes a total runtime limit."""

    def __init__(
        self,
        window_s: float,
        *,
        windows: int = 1,
        clock: Callable[[], float] | None = None,
        cpu_sampler: Callable[[int | None], float] | None = None,
    ) -> None:
        try:
            window = float(window_s)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ConfigError("stall window must be > 0") from exc
        if not math.isfinite(window) or window <= 0:
            raise ConfigError("stall window must be > 0")
        if isinstance(windows, bool):
            raise ConfigError("stall windows must be >= 1")
        if windows < 1:
            raise ConfigError("stall windows must be >= 1")
        self.window_s = window
        self.windows = int(windows)
        self._clock = clock or time.monotonic
        self._cpu_sampler = cpu_sampler or process_group_cpu_seconds
        self._initialized = False
        self._window_start = 0.0
        self._cpu_base = 0.0
        self._output_base = 0
        self._event_base = 0
        self._fingerprint_base = ""
        self.empty_windows = 0
        self.total_windows = 0
        self.last_activity_reason: str | None = None
        self.last_activity_at: float | None = None

    def _baseline(
        self,
        *,
        now: float,
        pgid: int | None,
        cpu_seconds: float | None,
        output_count: int,
        event_count: int,
        fingerprint: str,
    ) -> None:
        self._initialized = True
        self._window_start = now
        self._cpu_base = (
            float(cpu_seconds)
            if cpu_seconds is not None
            else self._cpu_sampler(pgid)
        )
        self._output_base = int(output_count)
        self._event_base = int(event_count)
        self._fingerprint_base = str(fingerprint or "")

    def observe(
        self,
        *,
        now: float | None = None,
        pgid: int | None = None,
        cpu_seconds: float | None = None,
        output_count: int = 0,
        event_count: int = 0,
        workspace_fingerprint: str = "",
    ) -> StallObservation | None:
        """Sample one point; returns an observation when a window completes."""
        current = self._clock() if now is None else float(now)
        cpu = (
            float(cpu_seconds)
            if cpu_seconds is not None
            else self._cpu_sampler(pgid)
        )
        if not self._initialized:
            self._baseline(
                now=current,
                pgid=pgid,
                cpu_seconds=cpu,
                output_count=output_count,
                event_count=event_count,
                fingerprint=workspace_fingerprint,
            )
            return None
        if current - self._window_start < self.window_s:
            return None
        reasons: list[str] = []
        if cpu > self._cpu_base + 1e-6:
            reasons.append("cpu")
        if int(output_count) > self._output_base:
            reasons.append("output")
        if int(event_count) > self._event_base:
            reasons.append("events")
        if workspace_fingerprint and workspace_fingerprint != self._fingerprint_base:
            reasons.append("workspace")
        self.total_windows += 1
        if reasons:
            self.empty_windows = 0
            self.last_activity_reason = ",".join(reasons)
            self.last_activity_at = current
            stalled = False
        else:
            self.empty_windows += 1
            stalled = self.empty_windows >= self.windows
        self._baseline(
            now=current,
            pgid=pgid,
            cpu_seconds=cpu,
            output_count=output_count,
            event_count=event_count,
            fingerprint=workspace_fingerprint,
        )
        return StallObservation(
            stalled=stalled,
            empty_windows=self.empty_windows,
            window_s=self.window_s,
            total_windows=self.total_windows,
            activity=tuple(reasons),
            details={
                "cpu_seconds": round(cpu, 6),
                "output_count": int(output_count),
                "event_count": int(event_count),
                "last_activity_reason": self.last_activity_reason,
                "last_activity_at": self.last_activity_at,
                "pgid": pgid,
                "windows_required": self.windows,
            },
        )

    def acknowledge(self) -> None:
        """Reset the empty-window streak after a wait/checkpoint response."""
        self.empty_windows = 0


__all__ = [
    "StallDetector",
    "StallObservation",
    "StallPolicy",
    "parse_stall_policy",
    "process_group_cpu_seconds",
    "workspace_fingerprint",
]
