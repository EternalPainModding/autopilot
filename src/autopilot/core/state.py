# SPDX-License-Identifier: Apache-2.0
"""Crash-tolerant state persistence, sanitization, rebuild, and STOP sentinel.

Plan section: 4 (STOP semantics, recovery from corrupt state) and section 5
(state.json is derived; ledger.jsonl is authoritative and can rebuild state).
Boundary: stdlib and sibling core modules only; no provider/harness imports.
"""

from __future__ import annotations

import copy
import fcntl
import json
import math
import os
import re
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping

from .ledger import Ledger, cost_summary

_ACTIVE_STATES = frozenset({"claimed", "running", "verifying"})
_TERMINAL_STATUSES = frozenset(
    {
        "completed",
        "partial_failure",
        "stopped_after_boundary",
        "stopped",
        "stalled",
        "cost_stopped",
    }
)
_VALID_STATES = frozenset(
    {
        "pending",
        "ready",
        "claimed",
        "running",
        "verifying",
        "verified",
        "failed",
        "blocked",
        "stopped",
        "done",
    }
)


@dataclass(frozen=True)
class SanitizeReport:
    """Deterministic description of repairs applied to a state mapping."""

    issues: tuple[str, ...] = ()
    stale_leases: tuple[str, ...] = ()
    sanitized: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "issues": list(self.issues),
            "stale_leases": list(self.stale_leases),
            "sanitized": self.sanitized,
        }


def _coerce_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number):
        return None
    return number


def resolved_status(
    state: Mapping[str, Any] | None, *, stop_requested: bool = False
) -> str:
    """Return the run status shown by read-only projections.

    The supervisor writes ``status="running"`` with ``current_task=None`` and
    ``running=False`` between endless rounds and between batch tasks; the loop
    is still live, so that must not be reported as idle. Active task rows,
    the live ``running`` flag, and the explicit terminal statuses are handled
    here so the TUI, the headless summary, and health never disagree.
    """
    if not isinstance(state, Mapping):
        return "idle"
    if stop_requested:
        return "stopped"
    raw = str(state.get("status") or "")
    if raw in {"stalled", "cost_stopped"}:
        return raw
    if any(
        isinstance(entry, Mapping)
        and str(entry.get("state") or "") in _ACTIVE_STATES
        for entry in task_entries(state)
    ):
        return "running"
    if bool(state.get("running")) or raw == "running":
        return "running"
    if raw in _TERMINAL_STATUSES:
        return raw
    return "idle"


def current_task_id(
    state: Mapping[str, Any] | None,
    *,
    stop_requested: bool = False,
) -> str | None:
    """Return the task a projection should show as current.

    Uses the explicit ``current_task`` when present (it is authoritative), and
    otherwise falls back to the first active task while a run is live. After a
    STOP the sentinel is authoritative even if task rows still say "running"
    until the loop observes it, so callers get an explicit null instead of a
    stale id.
    """
    if not isinstance(state, Mapping):
        return None
    if stop_requested:
        return None
    explicit = str(state.get("current_task") or "")
    if explicit:
        return explicit
    if stop_requested:
        return None
    for entry in task_entries(state):
        if not isinstance(entry, Mapping):
            continue
        if str(entry.get("state") or "") not in _ACTIVE_STATES:
            continue
        task_id = str(entry.get("id") or "")
        if task_id:
            return task_id
    return None


def task_entries(state: Mapping[str, Any] | None) -> list[Any]:
    """Return task entries from a state document as a list, without writing.

    ``tasks.json`` conventionally stores ``tasks`` as a list, but
    ``sanitize_state`` also accepts a mapping keyed by task id (older or
    hand-edited shape) and flattens it on the next write. Read-only
    projections flatten that shape too so the queue and summaries never hide
    valid tasks behind the mapping representation. This is shape-only: states,
    attempts, and leases are left untouched for callers to interpret, and no
    files are modified.
    """
    if not isinstance(state, Mapping):
        return []
    raw = state.get("tasks")
    if isinstance(raw, Mapping):
        entries: list[Any] = []
        for key, value in raw.items():
            if not isinstance(value, Mapping):
                continue
            entry = dict(value)
            entry.setdefault("id", str(key))
            entries.append(entry)
        return entries
    if isinstance(raw, list):
        return list(raw)
    return []


def state_read_error(state_dir: Path) -> str:
    """Return an actionable error when ``state.json`` is unreadable/invalid.

    Read-only projection helper: never quarantines or rewrites the state
    file. A missing file or a valid JSON object returns ``""``; anything
    else (parse errors, non-object JSON, OS errors) returns a message that
    names the repair command. Callers use this to degrade health instead of
    reporting a healthy idle run for corrupt state.
    """
    path = Path(state_dir) / "state.json"
    if not path.exists():
        return ""
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return (
            "state.json is corrupt or unreadable — repair the file or "
            "rebuild from the ledger with 'autopilot run --rebuild-state'"
        )
    if not isinstance(parsed, dict):
        return (
            "state.json is not a JSON object — repair the file or "
            "rebuild from the ledger with 'autopilot run --rebuild-state'"
        )
    return ""


def sanitize_state(
    state: Mapping[str, Any] | None,
    *,
    lease_ttl_s: float | None = None,
    now: float | None = None,
) -> tuple[dict[str, Any], SanitizeReport]:
    """Repair malformed task entries and requeue expired active leases."""
    if not isinstance(state, Mapping):
        return {}, SanitizeReport(issues=("state_not_mapping",), sanitized=True)
    if now is None:
        now = time.time()
    cleaned = copy.deepcopy(dict(state))
    issues: list[str] = []
    stale_leases: list[str] = []
    if "tasks" not in cleaned:
        no_tasks_issues: list[str] = []
        if cleaned.get("current_task"):
            cleaned["current_task"] = None
            no_tasks_issues.append("current_task_cleared")
        if cleaned.get("running"):
            cleaned["running"] = False
            no_tasks_issues.append("running_flag_cleared")
        if no_tasks_issues:
            return cleaned, SanitizeReport(
                issues=tuple(no_tasks_issues), sanitized=True
            )
        return cleaned, SanitizeReport()
    raw_tasks = cleaned.get("tasks")
    entries: list[Any]
    if isinstance(raw_tasks, list):
        entries = raw_tasks
    elif isinstance(raw_tasks, dict):
        issues.append("tasks_mapping_converted")
        entries = []
        for task_id, value in raw_tasks.items():
            if isinstance(value, Mapping):
                entry = dict(value)
                entry.setdefault("id", task_id)
                entries.append(entry)
            else:
                issues.append(f"invalid_task_entry:{task_id}")
    else:
        issues.append("tasks_not_list")
        entries = []
    tasks: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in entries:
        if not isinstance(raw, Mapping):
            issues.append("invalid_task_entry")
            continue
        task_id = str(raw.get("id") or "").strip()
        if not task_id:
            issues.append("task_missing_id")
            continue
        if task_id in seen:
            issues.append(f"duplicate_task_id:{task_id}")
            continue
        seen.add(task_id)
        entry = copy.deepcopy(dict(raw))
        entry["id"] = task_id
        raw_state = entry.get("state")
        if raw_state is None or raw_state == "":
            raw_state = entry.get("status", "pending")
        state_value = str(raw_state or "pending")
        if state_value not in _VALID_STATES:
            issues.append(f"invalid_state:{task_id}:{state_value}")
            state_value = "pending"
        entry["state"] = state_value
        attempts_raw = entry.get("attempts", 0)
        if isinstance(attempts_raw, bool):
            attempts = 0
            issues.append(f"invalid_attempts:{task_id}")
        else:
            try:
                attempts = int(attempts_raw)
            except (TypeError, ValueError, OverflowError):
                attempts = 0
                issues.append(f"invalid_attempts:{task_id}")
        if attempts < 0:
            attempts = 0
            issues.append(f"negative_attempts:{task_id}")
        entry["attempts"] = attempts
        retries_raw = entry.get("retries", 0)
        if isinstance(retries_raw, bool):
            retries = 0
        else:
            try:
                retries = int(retries_raw)
            except (TypeError, ValueError, OverflowError):
                retries = 0
        if retries < 0:
            retries = 0
        entry["retries"] = retries
        entry["lease_owner"] = entry.get("lease_owner") or None
        entry["leased_at"] = _coerce_float(entry.get("leased_at"))
        entry["lease_expires_at"] = _coerce_float(entry.get("lease_expires_at"))
        if entry.get("last_error") is not None:
            entry["last_error"] = str(entry["last_error"])
        if state_value in _ACTIVE_STATES:
            stale = False
            expires = entry["lease_expires_at"]
            leased_at = entry["leased_at"]
            if expires is not None and now is not None and expires <= now:
                stale = True
            elif lease_ttl_s is not None and now is not None:
                if leased_at is None:
                    stale = True
                elif leased_at + lease_ttl_s <= now:
                    stale = True
            if stale:
                stale_leases.append(task_id)
                issues.append(f"stale_lease:{task_id}")
                # A dead leader must not silently grant an extra paid attempt
                # when the task already spent its retry budget. Treat an
                # exhausted active lease like a failed last attempt: block it
                # instead of requeueing it for another run.
                if attempts > entry["retries"]:
                    entry["state"] = "blocked"
                    entry["last_error"] = "retries_exhausted"
                    issues.append(f"retries_exhausted:{task_id}")
                else:
                    entry["state"] = "ready"
                    entry["last_error"] = "stale_lease_recovered"
                entry["lease_owner"] = None
                entry["leased_at"] = None
                entry["lease_expires_at"] = None
        else:
            entry["lease_owner"] = None
            entry["leased_at"] = None
            entry["lease_expires_at"] = None
        tasks.append(entry)
    cleaned["tasks"] = tasks
    if cleaned.get("running") and not any(
        task.get("state") in _ACTIVE_STATES for task in tasks
    ):
        cleaned["running"] = False
        issues.append("running_flag_cleared")
    current_task = cleaned.get("current_task")
    if current_task:
        matching = next(
            (task for task in tasks if task.get("id") == str(current_task)),
            None,
        )
        if matching is None or matching.get("state") not in _ACTIVE_STATES:
            cleaned["current_task"] = None
            issues.append("current_task_cleared")
    report = SanitizeReport(
        issues=tuple(dict.fromkeys(issues)),
        stale_leases=tuple(stale_leases),
        sanitized=bool(issues),
    )
    return cleaned, report


def rebuild_state_from_ledger(
    events: list[dict[str, Any]],
    *,
    base_state: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Deterministically reconstruct a state view from ledger events."""
    state = copy.deepcopy(dict(base_state or {}))
    tasks: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    base_tasks = state.get("tasks")
    if isinstance(base_tasks, list):
        for raw in base_tasks:
            if not isinstance(raw, Mapping) or not raw.get("id"):
                continue
            task_id = str(raw["id"])
            tasks[task_id] = copy.deepcopy(dict(raw))
            order.append(task_id)
    elif isinstance(base_tasks, dict):
        for task_id, raw in base_tasks.items():
            if isinstance(raw, Mapping):
                entry = copy.deepcopy(dict(raw))
                entry.setdefault("id", str(task_id))
                tasks[str(task_id)] = entry
                order.append(str(task_id))

    def ensure(task_id: str) -> dict[str, Any]:
        if task_id not in tasks:
            tasks[task_id] = {
                "id": task_id,
                "state": "pending",
                "attempts": 0,
                "lease_owner": None,
                "last_error": None,
            }
            order.append(task_id)
        return tasks[task_id]

    stop_reason: str | None = state.get("stop_reason")

    def apply_transition(
        entry: dict[str, Any], new_state: str, reason: Any
    ) -> None:
        old_state = str(entry.get("state") or "pending")
        if new_state in _VALID_STATES:
            entry["state"] = new_state
        if new_state in {"failed", "blocked", "stopped"} and reason:
            entry["last_error"] = str(reason)
        elif new_state == "ready" and (
            # A retry/requeue out of a failure state is not an error of the
            # task; the live retry path clears last_error too. Keeping it
            # here would report a ready task as stalled after a rebuild.
            old_state in {"failed", "blocked", "stopped"}
            or reason in {"retry", None}
        ):
            entry["last_error"] = None
        if new_state not in _ACTIVE_STATES:
            entry["lease_owner"] = None
            entry["leased_at"] = None
            entry["lease_expires_at"] = None

    for event in events:
        if not isinstance(event, Mapping):
            continue
        kind = event.get("kind")
        task_id = event.get("task_id")
        if kind in {"task_transition", "retry_blocked"} and task_id:
            entry = ensure(str(task_id))
            if kind == "retry_blocked":
                # ``apply_retry_blocked`` records both a task_transition and a
                # retry_blocked event; accept the latter as a requeue so a
                # rebuild mirrors the live retry path even without the pair.
                new_state = str(event.get("new_state") or "ready")
            else:
                new_state = str(event.get("new") or "pending")
            apply_transition(entry, new_state, event.get("reason"))
        elif kind == "start" and task_id:
            entry = ensure(str(task_id))
            try:
                attempt = int(event.get("attempt", 0))
            except (TypeError, ValueError, OverflowError):
                attempt = 0
            try:
                current_attempts = int(entry.get("attempts", 0) or 0)
            except (TypeError, ValueError, OverflowError):
                current_attempts = 0
            if attempt > current_attempts:
                entry["attempts"] = attempt
            if event.get("model"):
                entry["model_used"] = str(event["model"])
            if entry.get("state") in {None, "pending", "ready"}:
                entry["state"] = "running"
        elif kind == "completed" and task_id:
            entry = ensure(str(task_id))
            entry["state"] = "done"
            entry["lease_owner"] = None
            entry["leased_at"] = None
            entry["lease_expires_at"] = None
            if event.get("model"):
                entry["model_used"] = str(event["model"])
        elif kind == "verify_failed" and task_id:
            entry = ensure(str(task_id))
            if event.get("reason"):
                entry["last_error"] = str(event["reason"])
        elif kind in {"cost_blocked", "cost_stop"} and task_id:
            # A run-level spend cap is breached either before the claim or
            # after a harness attempt. The runner saves ``cost_stopped`` with
            # the run reason ``cost_cap:<task>`` but does not write a paired
            # ``stop`` event (round 33: crash/rebuild otherwise loses the
            # terminal reason). Derive it from the event; a later ``stop``
            # still overrides when one exists.
            stop_reason = f"cost_cap:{task_id}"
        elif kind == "stop_after_reached":
            # The runner writes this immediately before the paired ``stop``.
            # If the process crashes between the two writes, a rebuild must
            # still recover the boundary run; a later ``stop`` (for example an
            # operator STOP) overrides this value, so recording it first is
            # safe. The reason mirrors what ``stop`` would carry.
            reason = event.get("reason")
            if reason:
                stop_reason = str(reason)
        elif kind == "stop":
            reason = event.get("reason")
            if reason:
                stop_reason = str(reason)
    state["version"] = 2
    state["tasks"] = [tasks[task_id] for task_id in order]
    state["cost"] = cost_summary(events)
    state["rebuilt_from_ledger"] = True
    if stop_reason:
        state["stop_reason"] = stop_reason
        if stop_reason.startswith(("cost_brake", "cost_cap")):
            state["status"] = "cost_stopped"
        elif stop_reason.startswith("stop_after:"):
            state["status"] = "stopped_after_boundary"
        else:
            state["status"] = "stopped"
    return state


_STALL_CLEAR_KINDS = frozenset({"stall_cleared", "stall_state_cleared", "stall_restart"})
_STALL_EVENT_KINDS = frozenset(
    {
        "stall_detected",
        "stall_action",
        "stall_wait",
        "stall_checkpoint_requested",
        "stall_process_group_stopped",
        "stall_end_run",
        "stall_cleared",
        "stall_state_cleared",
        "stall_restart",
    }
)
_STALL_RESOLVE_KINDS = frozenset(
    {
        "start",
        "completed",
        "harness_event",
        "harness_failed",
        "harness_error",
        "failed",
        "verify_result",
        "verify_failed",
        "progress",
        "task_transition",
        "retry",
        "blocked",
        "stop",
        "stop_after_reached",
        "cost",
    }
)


def stall_status(
    state: Mapping[str, Any] | None,
    events: list[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Derive a read-only stall projection from state and ledger events."""
    state = state or {}
    events = list(events or [])
    stop_reason = str(state.get("stop_reason") or "")
    state_task: str | None = None
    if stop_reason.startswith("stall:"):
        state_task = stop_reason.split(":", 1)[1].strip() or None
    tasks = task_entries(state)
    if tasks:
        for entry in tasks:
            if not isinstance(entry, Mapping):
                continue
            if str(entry.get("state") or "") == "done":
                continue
            error = str(entry.get("last_error") or "")
            if re.search(r"\bstall(?:ed)?\b", error, re.IGNORECASE):
                state_task = state_task or str(entry.get("id") or "") or None
                break

    last_detected: Mapping[str, Any] | None = None
    last_event: Mapping[str, Any] | None = None
    last_clear: Mapping[str, Any] | None = None
    detected_task_id: str | None = None
    stall_open = False
    for event in events:
        if not isinstance(event, Mapping):
            continue
        kind = str(event.get("kind") or "")
        if kind in _STALL_EVENT_KINDS:
            last_event = event
            if kind == "stall_detected":
                last_detected = event
                detected_task_id = str(event.get("task_id") or "") or detected_task_id
                stall_open = True
            elif kind in _STALL_CLEAR_KINDS:
                last_clear = event
                stall_open = False
            else:
                stall_open = True
            continue
        if stall_open and kind in _STALL_RESOLVE_KINDS:
            event_task = str(event.get("task_id") or "") or None
            if (
                event_task is None
                or detected_task_id is None
                or event_task == detected_task_id
            ):
                stall_open = False
    stalled_task = state_task
    if stalled_task is None and last_detected is not None:
        stalled_task = str(last_detected.get("task_id") or "") or None

    state_stalled = (
        str(state.get("status") or "") == "stalled"
        or stop_reason.startswith("stall:")
        or state_task is not None
    )
    ledger_active = stall_open
    detected = bool(state_stalled or ledger_active)
    if not detected and last_clear is not None:
        stalled_task = None
    reason = stop_reason if stop_reason.startswith("stall:") else (
        f"stall:{stalled_task}" if detected and stalled_task else ""
    )
    last_kind = str(last_event.get("kind") or "") if last_event else ""
    return {
        "detected": detected,
        "task_id": stalled_task if detected else None,
        "reason": reason if detected else "",
        "policy": str(last_detected.get("policy") or "") if last_detected else "",
        "pgid": last_detected.get("pgid") if last_detected else None,
        "last_activity": (
            str(last_detected.get("last_activity_reason") or "")
            if last_detected
            else ""
        ),
        "window_s": last_detected.get("window_s") if last_detected else None,
        "empty_windows": (
            last_detected.get("empty_windows") if last_detected else None
        ),
        "last_event": last_kind,
        "cleared": bool(last_clear is not None and not detected),
        "restart_event": bool(
            last_clear is not None
            and str(last_clear.get("kind") or "") == "stall_restart"
        ),
    }


def health_snapshot(
    state: Mapping[str, Any] | None,
    events: list[Mapping[str, Any]] | None = None,
    *,
    stop_requested: bool = False,
    degraded: bool = False,
    ledger_ok: bool = True,
    issues: tuple[str, ...] | list[str] = (),
) -> dict[str, Any]:
    """Derive the minimal local health projection (no secrets, no mutations).

    Plan section 7: distinguish idle, running, degraded, and stopped, and
    expose supervisor state, current task, stop reason, and stall state.
    """
    state = state or {}
    event_list = list(events or [])
    found: list[str] = list(issues)
    active_task: str | None = None
    if not stop_requested:
        if state.get("current_task"):
            active_task = str(state["current_task"])
        else:
            tasks: list[Any] = []
            for entry in task_entries(state):
                if isinstance(entry, Mapping) and str(entry.get("state", "")) in _ACTIVE_STATES:
                    active_task = str(entry.get("id") or "")
                    break
    if stop_requested:
        found.append("stop_active")
        status = "stopped"
        ready = False
        detail = "STOP is active; no new work may start"
    elif degraded or not ledger_ok:
        if not ledger_ok:
            found.append("ledger_unreadable")
        if degraded:
            found.append("degraded")
        status = "degraded"
        ready = False
        detail = "supervision degraded; inspect ledger/state"
    elif active_task is not None or bool(
        state.get("running")
    ) or str(state.get("status") or "") == "running":
        status = "running"
        ready = True
        detail = (
            f"task active: {active_task}"
            if active_task
            else "run active between tasks or endless rounds"
        )
    elif str(state.get("status") or "") in {"stalled", "cost_stopped"}:
        # A run explicitly ended by a stall or cost brake is not a healthy
        # idle. An active task wins above, and STOP wins earlier, so this
        # only covers terminal run-end states with no live work.
        found.append("terminal_run_status")
        status = "degraded"
        ready = False
        detail = (
            f"run ended with status {state.get('status')}; "
            "inspect the task queue"
        )
    else:
        status = "idle"
        ready = True
        detail = "idle"
    stop_reason = str(state.get("stop_reason") or "")
    return {
        "status": status,
        "live": True,
        "ready": ready,
        "detail": detail,
        "issues": list(dict.fromkeys(found)),
        "supervisor": {
            "status": str(state.get("status") or "idle"),
            "running": bool(state.get("running")),
            "current_task": active_task,
            "stop_reason": stop_reason or None,
        },
        "current_task": active_task,
        "stop_requested": bool(stop_requested),
        "stop_reason": stop_reason,
        "stall": stall_status(state, event_list),
    }


class StateStore:
    """Owns ``state.json``, ``ledger.jsonl``, and ``STOP`` under a state dir."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = Path(state_dir)
        self.state_path = self.state_dir / "state.json"
        self.ledger_path = self.state_dir / "ledger.jsonl"
        self.stop_path = self.state_dir / "STOP"
        self.recovered_from: Path | None = None
        self.last_sanitize_report: SanitizeReport | None = None

    def ensure_dir(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)

    def quarantine(self, suffix: str = "corrupt") -> Path | None:
        """Preserve an unreadable state file instead of trusting or deleting it."""
        if not self.state_path.exists():
            return None
        candidate = self.state_path.with_name(f"{self.state_path.name}.{suffix}")
        counter = 1
        while candidate.exists():
            candidate = self.state_path.with_name(
                f"{self.state_path.name}.{suffix}.{counter}"
            )
            counter += 1
        os.replace(self.state_path, candidate)
        self.recovered_from = candidate
        return candidate

    def load(
        self,
        *,
        sanitize: bool = True,
        lease_ttl_s: float | None = None,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Load state, quarantining corrupt/partial files and returning ``{}``."""
        self.recovered_from = None
        self.last_sanitize_report = None
        if not self.state_path.exists():
            return {}
        try:
            raw = self.state_path.read_text(encoding="utf-8")
            parsed = json.loads(raw)
        except (OSError, ValueError, RecursionError):
            self.quarantine("corrupt")
            return {}
        if not isinstance(parsed, dict):
            self.quarantine("corrupt")
            return {}
        if not sanitize:
            return parsed
        try:
            cleaned, report = sanitize_state(
                parsed, lease_ttl_s=lease_ttl_s, now=now
            )
        except RecursionError:
            self.quarantine("corrupt")
            return {}
        self.last_sanitize_report = report
        return cleaned

    def read_state(self) -> dict[str, Any]:
        """Read-only state access for TUI projections; never mutates files."""
        if not self.state_path.exists():
            return {}
        try:
            parsed = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return {}
        return parsed if isinstance(parsed, dict) else {}

    @contextmanager
    def lock(self) -> Iterator[None]:
        """Exclusive cross-process lock serializing state read-modify-write."""
        self.ensure_dir()
        handle = (self.state_dir / "state.lock").open("a+", encoding="utf-8")
        try:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            except OSError:
                pass
            yield
        finally:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                handle.close()
            except OSError:
                pass

    def _write_unlocked(self, state: dict[str, Any]) -> Path:
        payload = json.dumps(state, indent=2, sort_keys=True) + "\n"
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.state_dir),
            prefix=f"{self.state_path.name}.",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self.state_path)
        except BaseException:
            try:
                tmp_path.unlink()
            except OSError:
                pass
            raise
        return self.state_path

    def save(
        self, state: dict[str, Any], *, preserve_control: bool = False
    ) -> Path:
        """Atomically replace ``state.json`` under the shared state lock.

        With ``preserve_control`` an active STOP sentinel's control fields
        (stop_reason and stopped/cost_stopped status) are not clobbered by a
        concurrent supervisor save.
        """
        self.ensure_dir()
        with self.lock():
            payload = dict(state)
            if preserve_control and self.stop_path.exists():
                existing = self.read_state()
                if existing:
                    existing_reason = existing.get("stop_reason")
                    if not payload.get("stop_reason") and existing_reason:
                        payload["stop_reason"] = existing_reason
                        if existing.get("status") in {
                            "stopped",
                            "cost_stopped",
                        }:
                            payload["status"] = existing["status"]
            return self._write_unlocked(payload)

    def update(
        self, mutator: Callable[[dict[str, Any]], Mapping[str, Any] | None]
    ) -> dict[str, Any]:
        """Run a locked load -> mutate -> atomic save transaction.

        The mutator may mutate the loaded dict in place and return it (or a
        replacement mapping) to persist; returning ``None`` skips the write.
        """
        with self.lock():
            state = self.load()
            updated = mutator(state)
            if updated is None:
                return state
            if isinstance(updated, Mapping):
                state = dict(updated)
            self._write_unlocked(state)
            return state

    def rebuild_from_ledger(
        self,
        ledger: Ledger | None = None,
        *,
        base_state: Mapping[str, Any] | None = None,
        save: bool = True,
    ) -> dict[str, Any]:
        """Rebuild ``state.json`` deterministically from ``ledger.jsonl``."""
        source = ledger or Ledger(self.ledger_path)
        if base_state is not None:
            base: Mapping[str, Any] = base_state
        else:
            # A corrupt/partial state file is preserved as .corrupt before the
            # rebuilt state replaces it.
            base = self.load(sanitize=False)
        state = rebuild_state_from_ledger(source.read_all(), base_state=base)
        if save:
            self.save(state)
        return state

    # STOP sentinel is a first-class control file, never a log message.
    def stop_requested(self) -> bool:
        return self.stop_path.exists()

    def stop_reason(self) -> str:
        if not self.stop_path.exists():
            return ""
        try:
            return self.stop_path.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def request_stop(self, reason: str = "") -> Path:
        self.ensure_dir()
        self.stop_path.write_text(reason.strip() + "\n" if reason else "", encoding="utf-8")
        return self.stop_path

    def clear_stop(self) -> None:
        try:
            self.stop_path.unlink()
        except FileNotFoundError:
            return
