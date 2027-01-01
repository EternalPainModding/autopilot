# SPDX-License-Identifier: Apache-2.0
"""Read-only TUI projections and view renderers.

Plan section: 4 (Terminal UI operator view: panels for batch/queue, live
ledger, run-and-cost, provider status, status line, optional ASCII banner)
and section 5 (TUI is a read-only projection of state/ledger).
Boundary: stdlib, sibling ``tui`` modules, and ``autopilot.core.state`` /
``autopilot.core.ledger`` readers only. The TUI never imports queue/policy or
provider/harness implementations and never mutates state.
"""

from __future__ import annotations

import json
import math
import os
import textwrap
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from autopilot.core.ledger import Ledger, cost_summary, scrub
from autopilot.core.state import StateStore, health_snapshot, stall_status
from .config import load_tui_config
from .keymap import KEYMAP, VIEW_LABELS, VIEW_ORDER, View
from .theme import ascii_enabled, high_contrast_enabled, monochrome_enabled

# Subtle, config-optional ASCII-art accent; disabled unless configured.
# The orbit mark and block lettering are deliberately dezent: amber/patina
# accents in the Textual renderer, plain Unicode for headless snapshots.
BANNER = "\n".join(
    [
        "   ╭─╮",
        "  ╭╯ ╰╮   ▄▀█ █░█ ▀█▀ █▀█ █▀█ █ █░░ █▀█ ▀█▀",
        "  ╰╮ ╭╯   █▀█ █▄█ ░█░ █▀▀ █▀▀ █ █▄▄ █▄█ ░█░",
        "   ╰─╯    ✦  AUTOPILOT  ✦",
    ]
)

BANNER_MARKUP = "\n".join(
    [
        "[bold #d6a055]   ╭─╮[/]",
        "[bold #d6a055]  ╭╯ ╰╮[/]   [bold #d6a055]▄▀█ █░█ ▀█▀ █▀█ █▀█ █ █░░ █▀█ ▀█▀[/]",
        "[bold #c58a3a]  ╰╮ ╭╯[/]   [bold #d6a055]█▀█ █▄█ ░█░ █▀▀ █▀▀ █ █▄▄ █▄█ ░█░[/]",
        "[bold #c58a3a]   ╰─╯[/]    [bold #d6a055]✦  AUTOPILOT  ✦[/]",
    ]
)

# ASCII fallback for terminals/fonts without reliable Unicode block/box glyphs.
ASCII_BANNER = "\n".join(
    [
        "   .---.",
        "  /     \\   +----------------------+",
        "  \\     /   |      AUTOPILOT       |",
        "   '---'    +----------------------+",
    ]
)

ASCII_BANNER_MARKUP = "\n".join(
    [
        "[bold #d6a055]   .---.[/]",
        "[bold #d6a055]  /     [/]\\   [bold #d6a055]+----------------------+[/]",
        "[bold #c58a3a]  \\     /[/]   [bold #d6a055]|      AUTOPILOT       |[/]",
        "[bold #c58a3a]   '---'[/]    [bold #d6a055]+----------------------+[/]",
    ]
)

NARROW_WIDTH = 80
COMPACT_HEIGHT = 24

_ASCII_GLYPHS = {
    "◆": "*",
    "─": "-",
    "│": "|",
    "·": "|",
    "…": "...",
    "—": "-",
    "–": "-",
    "▸": ">",
    "✦": "*",
    "╭": "/",
    "╮": "\\",
    "╰": "\\",
    "╯": "/",
    "›": ">",
    "↑": "^",
    "↓": "v",
    "✓": "x",
    "▄": "#",
    "▀": "#",
    "█": "#",
    "░": "#",
    "▁": "_",
    "▂": "_",
    "▃": "_",
    "▅": "_",
    "▆": "_",
    "▇": "_",
}


def _ascii_sanitize(text: str) -> str:
    """Replace TUI decoration glyphs with plain ASCII equivalents."""
    return "".join(_ASCII_GLYPHS.get(char, char) for char in str(text))


_ACTIVE = frozenset({"claimed", "running", "verifying"})
_DONE = frozenset({"done", "completed"})
_LEDGER_WINDOW = 50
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


def _safe_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return default


def _safe_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number):
        return None
    return number


# Friendly, consistent empty states shared by the plain and Textual renderers.
EMPTY_STATES: dict[View, tuple[str, str]] = {
    View.QUEUE: (
        "No tasks yet.",
        "Start a run or load a task registry; tasks will appear here.",
    ),
    View.LEDGER: (
        "No ledger events yet.",
        "Events appear here as soon as the supervisor records task activity.",
    ),
    View.COST: (
        "No cost events yet.",
        "Per-task spend appears once the ledger records reported or estimated cost.",
    ),
    View.PROVIDERS: (
        "No providers or profiles configured.",
        "Add providers or model profiles to inspect their status here.",
    ),
    View.STATUS: (
        "No runtime state yet.",
        "Status metrics appear after the first supervisor run.",
    ),
}

EMPTY_DETAIL_TEXT = "Nothing selected — move with j/k or choose another view."


def empty_state(view: View) -> tuple[str, str]:
    """Return a friendly ``(message, hint)`` pair for an empty view."""
    return EMPTY_STATES.get(
        view, ("Nothing to show yet.", "Switch views with 1-5 or Tab.")
    )


def _short_ts(value: Any) -> str:
    """Compact timestamp for dense tables; detail views keep the full value."""
    text = str(value or "")
    if len(text) >= 19 and text[10] in {"T", " "}:
        return text[11:19]
    return text


def _parse_ts(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _duration_seconds(start: datetime | None, end: datetime | None) -> float | None:
    if start is None or end is None:
        return None
    if start.tzinfo is not None and end.tzinfo is None:
        start = start.replace(tzinfo=None)
    elif start.tzinfo is None and end.tzinfo is not None:
        end = end.replace(tzinfo=None)
    try:
        delta = (end - start).total_seconds()
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(delta) or delta < 0:
        return None
    return delta


def utc_now_iso() -> str:
    """Current UTC timestamp in the same format as ledger/state entries."""
    return datetime.now(timezone.utc).isoformat()


def _format_runtime(seconds: float | None) -> str:
    if seconds is None or not math.isfinite(seconds) or seconds < 0:
        return "-"
    if seconds < 60:
        return f"{seconds:.1f}s"
    total = int(round(seconds))
    if total < 3600:
        return f"{total // 60}m {total % 60:02d}s"
    return f"{total // 3600}h {(total % 3600) // 60:02d}m"


def _task_metrics(
    events: list[dict[str, Any]], *, now: datetime | None = None
) -> dict[str, dict[str, Any]]:
    """Derive per-task cost, verification, phase and runtime from the ledger."""
    metrics: dict[str, dict[str, Any]] = {}

    def row(task_id: str) -> dict[str, Any]:
        return metrics.setdefault(
            task_id,
            {
                "reported": 0.0,
                "estimated": 0.0,
                "unknown": 0,
                "verify": "-",
                "phase": "",
                "start": None,
                "end": None,
            },
        )

    for event in events:
        kind = str(event.get("kind") or "")
        raw_task = event.get("task_id")
        if not raw_task:
            continue
        task_id = str(raw_task)
        if kind == "cost":
            entry = row(task_id)
            amount = _safe_float(event.get("amount_usd"))
            cost_kind = event.get("cost_kind") or "unknown"
            if amount is None or cost_kind == "unknown":
                entry["unknown"] += 1
            elif cost_kind == "reported":
                entry["reported"] += amount
            else:
                entry["estimated"] += amount
        elif kind == "verify_result":
            entry = row(task_id)
            if event.get("skipped"):
                entry["verify"] = "skip"
            elif event.get("passed") is True:
                entry["verify"] = "ok"
            elif event.get("passed") is False:
                entry["verify"] = "fail"
        elif kind == "progress":
            entry = row(task_id)
            phase = str(event.get("status") or "")
            if phase:
                entry["phase"] = phase
            ts = _parse_ts(event.get("ts"))
            if (
                ts is not None
                and entry["start"] is None
                and phase in {"running", "verifying", "committing"}
            ):
                entry["start"] = ts
                entry["end"] = None
        elif kind == "start":
            entry = row(task_id)
            ts = _parse_ts(event.get("ts"))
            if ts is not None:
                entry["start"] = ts
                entry["end"] = None
        elif kind == "completed":
            entry = row(task_id)
            ts = _parse_ts(event.get("ts"))
            if ts is not None:
                entry["end"] = ts
        elif kind == "task_transition":
            new = str(event.get("new") or "")
            entry = row(task_id)
            ts = _parse_ts(event.get("ts"))
            if ts is None:
                continue
            if new == "running" and entry["start"] is None:
                entry["start"] = ts
                entry["end"] = None
            elif new in {"done", "failed", "blocked", "stalled"}:
                entry["end"] = ts

    for entry in metrics.values():
        entry["total"] = entry["reported"] + entry["estimated"]
        end = entry["end"]
        if end is None and entry["start"] is not None and now is not None:
            # Live elapsed time for a task that is still running.
            end = now
        entry["runtime_s"] = _duration_seconds(entry["start"], end)
    return metrics


def _task_cost_text(metrics: dict[str, Any] | None) -> str:
    if not metrics:
        return "-"
    total = _safe_float(metrics.get("total")) or 0.0
    if total > 0:
        return f"${total:.4f}"
    if _safe_int(metrics.get("unknown", 0)) > 0:
        return "?"
    return "-"


def _task_verify_text(
    task: dict[str, Any], metrics: dict[str, Any] | None
) -> str:
    if metrics and metrics.get("verify") not in {None, "-"}:
        return str(metrics["verify"])
    if task.get("verify") is False:
        return "off"
    return "-"


def _task_runtime_text(metrics: dict[str, Any] | None) -> str:
    if not metrics:
        return "-"
    return _format_runtime(metrics.get("runtime_s"))


def _projection_now(projection: Projection) -> datetime | None:
    return _parse_ts(projection.now)


def task_progress(projection: Projection) -> tuple[int, int]:
    """Return ``(done, total)`` task counts for the header progress readout."""
    total = len(projection.tasks)
    done = sum(
        1
        for task in projection.tasks
        if str(task.get("state") or "") in _DONE
    )
    return done, total


def active_task_id(projection: Projection) -> str | None:
    """The running task id (state ``current_task`` or first active row)."""
    if projection.current_task:
        return str(projection.current_task)
    for task in projection.tasks:
        if str(task.get("state") or "") in _ACTIVE:
            task_id = str(task.get("id") or "")
            if task_id:
                return task_id
    return None


def active_task_phase(
    projection: Projection, metrics: dict[str, dict[str, Any]] | None = None
) -> str:
    """Current phase of the active task: running/verifying/committing."""
    task_id = active_task_id(projection)
    if not task_id:
        return ""
    if metrics is None:
        metrics = _task_metrics(
            projection.events, now=_projection_now(projection)
        )
    entry = metrics.get(task_id, {})
    phase = str(entry.get("phase") or "")
    state = ""
    for task in projection.tasks:
        if str(task.get("id") or "") == task_id:
            state = str(task.get("state") or "")
            break
    if state == "verifying" or phase == "verifying":
        return "verifying"
    if phase == "committing":
        return "committing"
    if state in {"running", "claimed"} or phase in {"running"}:
        return "running"
    return phase or state


def activity_text(
    projection: Projection, metrics: dict[str, dict[str, Any]] | None = None
) -> str:
    """Short live indicator such as ``running… 2m 34s`` or ``verifying… 4.0s``."""
    task_id = active_task_id(projection)
    if not task_id:
        return ""
    if metrics is None:
        metrics = _task_metrics(
            projection.events, now=_projection_now(projection)
        )
    phase = active_task_phase(projection, metrics)
    if phase == "verifying":
        label = "verifying…"
    elif phase == "committing":
        label = "committing…"
    elif phase in {"running", "claimed"}:
        label = "running…"
    else:
        return ""
    runtime = _task_runtime_text(metrics.get(task_id))
    if runtime and runtime != "-":
        return f"{label} {runtime}"
    return label


def failure_summary(task: dict[str, Any]) -> str:
    """Short human summary of a task failure (verify/crash/timeout/etc.)."""
    raw = str(task.get("last_error") or "").strip()
    state = str(task.get("state") or "")
    if not raw:
        if state == "blocked":
            return "blocked"
        if state == "failed":
            return "failed (no error detail)"
        if state == "stalled":
            return "stalled"
        return ""
    low = raw.lower()
    detail = ""
    if "verify_failed" in low:
        kind = "verify failed"
        detail = raw.split("verify_failed:", 1)[1] if "verify_failed:" in raw else ""
    elif "harness_failed" in low:
        if "timeout" in low or "timed out" in low:
            kind = "timeout"
        elif "stall" in low:
            kind = "harness stalled"
        else:
            kind = "harness crash"
        detail = (
            raw.split("harness_failed:", 1)[1]
            if "harness_failed:" in raw
            else ""
        )
    elif "timeout" in low or "timed out" in low:
        kind = "timeout"
        detail = raw
    elif "missing_commit" in low:
        kind = "missing commit"
        detail = raw
    elif "retries_exhausted" in low:
        kind = "retries exhausted"
        detail = ""
    elif "missing_dependency" in low:
        kind = "missing dependency"
        detail = raw.split("missing_dependency:", 1)[1] if "missing_dependency:" in raw else ""
    elif "dependency_failed" in low:
        kind = "dependency failed"
        detail = raw.split("dependency_failed:", 1)[1] if "dependency_failed:" in raw else ""
    elif "stall" in low:
        kind = "stalled"
        detail = raw
    elif "cost" in low:
        kind = "cost stop"
        detail = raw
    elif "unauthorized" in low or "forbidden" in low or "auth" in low:
        kind = "auth/config error"
        detail = raw
    else:
        kind = "error"
        detail = raw
    detail = detail.strip()
    if len(detail) > 80:
        detail = detail[:77] + "..."
    return f"{kind}: {detail}" if detail else kind


def status_explanation(projection: Projection) -> str:
    """Plain-language explanation of the current run status."""
    if projection.state_error:
        return (
            "state.json is corrupt or unreadable — repair it or rebuild "
            "from the ledger with 'autopilot run --rebuild-state'"
        )
    status = str(projection.status or "")
    reason = str(projection.stop_reason or "")
    if status == "stopped_after_boundary":
        boundary = projection.stop_after or ""
        if not boundary and reason.startswith("stop_after:"):
            boundary = reason.split(":", 1)[1]
        where = f" at {boundary}" if boundary else ""
        return (
            f"configured stop_after boundary reached{where} — "
            "expected pause, not an error or manual STOP"
        )
    if status == "stopped":
        detail = f" ({reason})" if reason else ""
        return (
            f"manual STOP requested{detail} — no further tasks claimed; "
            "cooperative: the active task runs to completion and can commit"
        )
    if status == "cost_stopped":
        detail = f" ({reason})" if reason else ""
        return f"cost brake/cap engaged{detail} — spending guard, not a crash"
    if status == "stalled":
        detail = f" ({reason})" if reason else ""
        return f"stalled run detected{detail} — inspect stall section"
    if status == "partial_failure":
        return "one or more tasks failed or were blocked — see failures below"
    if status == "completed":
        return "all tasks completed"
    if status == "running":
        task = active_task_id(projection)
        return f"running {task}" if task else "running"
    return "idle — waiting for a run"


def event_flash(event: dict[str, Any]) -> str | None:
    """Short transient message for verify/commit/push ledger events."""
    kind = str(event.get("kind") or "")
    if kind == "verify_result":
        if event.get("skipped"):
            return "verify: skipped"
        return "verify: ok" if event.get("passed") is True else "verify: failed"
    if kind == "verify_failed":
        reason = str(event.get("reason") or "").strip()
        return f"verify failed: {reason}" if reason else "verify failed"
    if kind == "commit":
        sha = str(event.get("sha") or "")[:7]
        return f"commit: {sha}" if sha else "commit: created"
    if kind == "commit_check":
        return (
            "commit: present"
            if event.get("commit_present")
            else "commit: missing"
        )
    if kind == "push":
        branch = str(event.get("branch") or "").strip()
        return f"push: ok {branch}".strip()
    if kind == "push_failed":
        return "push: failed"
    if kind == "push_skipped":
        reason = str(event.get("reason") or "policy").strip()
        return f"push: skipped ({reason})"
    if kind == "harness_failed":
        return "harness failed"
    return None


def control_availability(view: View, projection: Projection) -> set[str]:
    """Actions that currently make sense in ``view`` for ``projection``."""
    available: set[str] = set()
    if item_count(view, projection) > 0:
        available.update({"move_down", "move_up", "drilldown"})
    terminal = projection.status in {
        "stopped_after_boundary",
        "completed",
    }
    active_or_pending = (
        projection.status == "running"
        or projection.running
        or active_task_id(projection) is not None
        or any(
            str(task.get("state") or "")
            in {"claimed", "running", "verifying", "pending", "ready"}
            for task in projection.tasks
        )
    )
    if active_or_pending and not terminal:
        available.update({"stop", "cost_brake"})
    if projection.stall.get("detected") or any(
        str(task.get("state") or "") == "stalled"
        for task in projection.tasks
    ):
        available.add("restart_stalled")
    return available


def _ledger_window(
    events: list[dict[str, Any]], ledger_scroll: int = 0
) -> tuple[int, list[dict[str, Any]]]:
    """Return ``(start, visible)`` for the scrollable ledger tail window."""
    total = len(events)
    if total <= 0:
        return 0, []
    max_scroll = max(0, total - _LEDGER_WINDOW)
    scroll = max(0, min(_safe_int(ledger_scroll), max_scroll))
    start = max(0, total - _LEDGER_WINDOW - scroll)
    end = min(total, start + _LEDGER_WINDOW)
    return start, events[start:end]


def ledger_scroll_limit(projection: Projection) -> int:
    """Maximum number of events the ledger window can scroll back."""
    return max(0, len(projection.events) - _LEDGER_WINDOW)


def _view_title(view: View) -> str:
    index = list(VIEW_ORDER).index(view) + 1
    return f"◆ [{index}] {VIEW_LABELS[view]}"


def _empty_state_lines(view: View) -> list[str]:
    message, hint = empty_state(view)
    return ["", f"  {message}", f"  {hint}"]


@dataclass
class Projection:
    """Snapshot consumed by every TUI view; no secrets are ever included."""

    state_dir: Path
    repo: str = "<your-repo>"
    branch: str = ""
    mode: str = "batch"
    status: str = "idle"
    supervisor_status: str = "idle"
    running: bool = False
    stop_requested: bool = False
    stop_reason: str = ""
    current_task: str | None = None
    stop_after: str | None = None
    tasks: list[dict[str, Any]] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    cost: dict[str, Any] = field(default_factory=dict)
    providers: list[dict[str, Any]] = field(default_factory=list)
    profiles: list[dict[str, Any]] = field(default_factory=list)
    stall: dict[str, Any] = field(default_factory=dict)
    health: dict[str, Any] = field(default_factory=dict)
    alerts: dict[str, Any] = field(default_factory=dict)
    supervision: dict[str, Any] = field(default_factory=dict)
    endless: dict[str, Any] = field(default_factory=dict)
    endless_phase: dict[str, Any] | None = None
    banner_enabled: bool = False
    high_contrast: bool = False
    monochrome: bool = False
    ascii_mode: bool = False
    state_error: str = ""
    updated_at: str = ""
    now: str = ""

    def to_summary(self) -> dict[str, Any]:
        """Deterministic summary comparable with the headless CLI view."""
        cost = self.cost or cost_summary([])
        return {
            "repo": self.repo,
            "branch": self.branch,
            "mode": self.mode,
            "endless_phase": (
                dict(self.endless_phase)
                if self.endless_phase is not None
                else None
            ),
            "status": self.status,
            "supervisor_status": self.supervisor_status,
            "stop_requested": self.stop_requested,
            "stop_reason": self.stop_reason,
            "current_task": self.current_task,
            "stop_after": self.stop_after,
            "tasks": [
                {
                    "id": str(task.get("id", "")),
                    "state": str(task.get("state", "")),
                    "attempts": _safe_int(task.get("attempts", 0)),
                    "title": str(task.get("title", "")),
                    "last_error": task.get("last_error"),
                }
                for task in self.tasks
            ],
            "cost": {
                "reported_usd": cost.get("reported_usd", 0.0),
                "estimated_usd": cost.get("estimated_usd", 0.0),
                "unknown_count": cost.get("unknown_count", 0),
                "blocked_count": cost.get("blocked_count", 0),
            },
            "providers": [
                {
                    "name": str(item.get("name", "")),
                    "status": str(item.get("status", "")),
                }
                for item in self.providers
            ],
            "profiles": [
                {
                    "name": str(item.get("name", "")),
                    "model": str(item.get("model", "")),
                    "source": str(item.get("source", "")),
                }
                for item in self.profiles
            ],
            "stall": {
                "detected": bool(self.stall.get("detected", False)),
                "task_id": self.stall.get("task_id"),
                "reason": str(self.stall.get("reason", "")),
                "policy": str(self.stall.get("policy", "")),
                "last_event": str(self.stall.get("last_event", "")),
                "cleared": bool(self.stall.get("cleared", False)),
            },
            "health": {
                "status": str(self.health.get("status", "idle")),
                "live": bool(self.health.get("live", True)),
                "ready": bool(self.health.get("ready", True)),
                "detail": str(self.health.get("detail", "")),
                "issues": list(self.health.get("issues", [])),
            },
        }


def state_signature(state_dir: Path) -> tuple[tuple[str, int | None, int | None], ...]:
    """Cheap poll signature for state.json, ledger.jsonl, and STOP."""
    root = Path(state_dir)
    parts: list[tuple[str, int | None, int | None]] = []
    for name in ("state.json", "ledger.jsonl", "STOP"):
        try:
            stat = os.stat(root / name)
        except OSError:
            parts.append((name, None, None))
        else:
            parts.append((name, stat.st_mtime_ns, stat.st_size))
    return tuple(parts)


def _safe_rows(raw: Any, *, list_key: str | None = None) -> list[dict[str, Any]]:
    if isinstance(raw, list):
        return [scrub(item) for item in raw if isinstance(item, dict)]
    if isinstance(raw, dict):
        if list_key and list_key in raw:
            return _safe_rows(raw.get(list_key))
        rows: list[dict[str, Any]] = []
        for name, entry in raw.items():
            if isinstance(entry, dict):
                row = dict(entry)
                row.setdefault("name", str(name))
            else:
                row = {"name": str(name), "status": "configured"}
            rows.append(scrub(row))
        return rows
    return []


def _observed_providers(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    rows: list[dict[str, Any]] = []
    for event in events:
        if event.get("kind") not in {"start", "cost", "model_fallback"}:
            continue
        provider = event.get("provider")
        model = event.get("model") or event.get("to_model")
        if not provider and isinstance(model, str) and "/" in model:
            provider = model.split("/", 1)[0]
        name = str(provider or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        rows.append({"name": name, "status": "observed"})
    return rows


def _observed_profiles(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    rows: list[dict[str, Any]] = []
    for event in events:
        if event.get("kind") not in {"start", "model_fallback"}:
            continue
        profile = event.get("profile")
        model = event.get("model") or event.get("to_model")
        if profile:
            name = str(profile)
        elif model:
            name = str(model)
        else:
            continue
        if name in seen:
            continue
        seen.add(name)
        rows.append(
            {
                "name": name,
                "model": str(model or ""),
                "source": str(event.get("source") or "ledger"),
                "fallback": [],
            }
        )
    return rows


def _load_alerts(
    state_dir: Path, log_file: str = "alerts.jsonl"
) -> dict[str, Any]:
    """Read local alert log/state for the Status view (read-only, redacted)."""
    root = Path(state_dir)
    records: list[dict[str, Any]] = []
    configured = Path(log_file)
    log_path = configured if configured.is_absolute() else root / configured
    try:
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    for line in lines:
        if not line.strip():
            continue
        try:
            parsed = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(parsed, dict):
            records.append(scrub(parsed))
    counts: dict[str, Any] = {}
    try:
        parsed_state = json.loads(
            (root / "alerts-state.json").read_text(encoding="utf-8")
        )
        if isinstance(parsed_state, dict):
            counts = parsed_state
    except (OSError, ValueError, RecursionError):
        counts = {}
    failures = counts.get("delivery_failures")
    last = records[-1] if records else {}
    return {
        "total": len(records),
        "delivered": _safe_int(counts.get("delivered", 0)),
        "duplicates": _safe_int(counts.get("duplicates", 0)),
        "rate_limited": _safe_int(counts.get("rate_limited", 0)),
        "delivery_failures": len(failures) if isinstance(failures, list) else 0,
        "last_event": str(last.get("event") or ""),
        "last_ts": str(last.get("ts") or ""),
        "last_severity": str(last.get("severity") or ""),
        "recent": records[-10:],
    }


def _state_file_error(state_dir: Path) -> str:
    """Read-only corrupt-state detection for a clear TUI error state."""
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


def load_projection(
    state_dir: Path,
    *,
    banner: bool | None = None,
    config_path: Path | str | None = None,
    env: dict[str, str] | None = None,
    now: str | None = None,
) -> Projection:
    """Read state.json and ledger.jsonl without mutating the state directory."""
    state_dir = Path(state_dir)
    store = StateStore(state_dir)
    state = store.read_state()
    state_error = _state_file_error(state_dir)
    ledger = Ledger(store.ledger_path)
    events = [scrub(event) for event in ledger.read_all()]
    tui_config = load_tui_config(state_dir, config_path=config_path, env=env)
    tui_options = tui_config["tui"]
    if banner is None:
        banner = bool(tui_options["banner"])
    high_contrast = high_contrast_enabled(
        env, configured=bool(tui_options.get("high_contrast", False))
    )
    monochrome = monochrome_enabled(env)
    ascii_mode = ascii_enabled(
        env, configured=bool(tui_options.get("ascii", False))
    )
    raw_tasks = state.get("tasks")
    tasks: list[dict[str, Any]] = []
    if isinstance(raw_tasks, list):
        tasks = [scrub(t) for t in raw_tasks if isinstance(t, dict)]
    raw_providers = state.get("providers")
    providers = _safe_rows(raw_providers)
    if not providers:
        providers = _observed_providers(events)
    raw_profiles = state.get("profiles", state.get("model_profiles"))
    profiles = _safe_rows(raw_profiles, list_key="profiles")
    if not profiles:
        profiles = _observed_profiles(events)
    stop_requested = store.stop_requested()
    stop_file_reason = store.stop_reason() if stop_requested else ""
    state_stop_reason = str(state.get("stop_reason") or "")
    stop_reason = state_stop_reason or stop_file_reason
    if stop_requested and not stop_reason:
        stop_reason = "stop requested"
    active = any(str(task.get("state", "")) in _ACTIVE for task in tasks)
    running = bool(state.get("running"))
    raw_status = str(state.get("status") or "")
    if stop_requested:
        status = "stopped"
    elif raw_status in {"stalled", "cost_stopped"}:
        status = raw_status
    elif active or running:
        status = "running"
    elif raw_status in _TERMINAL_STATUSES:
        status = raw_status
    else:
        status = "idle"
    stall = stall_status(state, events)
    health = health_snapshot(
        state, events, stop_requested=stop_requested
    )
    alerts = _load_alerts(state_dir, tui_config["alerts"]["log_file"])
    supervision = {
        "config_source": tui_config["source"],
        "health_host": tui_config["health"]["host"],
        "health_port": tui_config["health"]["port"],
        "watchdog_interval_seconds": tui_config["watchdog"]["interval_seconds"],
        "watchdog_max_consecutive_failures": tui_config["watchdog"][
            "max_consecutive_failures"
        ],
        "alert_dedupe_window_seconds": tui_config["alerts"][
            "dedupe_window_seconds"
        ],
        "alert_max_per_minute": tui_config["alerts"]["max_per_minute"],
        "alert_stdout": tui_config["alerts"]["stdout"],
        "alert_webhook_configured": tui_config["alerts"][
            "webhook_configured"
        ],
        "alert_command_configured": tui_config["alerts"][
            "command_configured"
        ],
    }
    endless = state.get("endless") if isinstance(state.get("endless"), dict) else {}
    endless_phase_raw = state.get("endless_phase")
    endless_phase = (
        scrub(endless_phase_raw)
        if isinstance(endless_phase_raw, dict)
        else None
    )
    return Projection(
        state_dir=state_dir,
        repo=str(state.get("repo") or "<your-repo>"),
        branch=str(state.get("branch") or "<branch>"),
        mode=str(state.get("mode") or "batch"),
        status=status,
        supervisor_status=raw_status or "idle",
        running=running,
        stop_requested=stop_requested,
        stop_reason=stop_reason,
        current_task=(
            str(state["current_task"]) if state.get("current_task") else None
        ),
        stop_after=(
            str(state["stop_after"]) if state.get("stop_after") is not None else None
        ),
        tasks=tasks,
        events=events,
        cost=cost_summary(events),
        providers=providers,
        profiles=profiles,
        stall=stall,
        health=health,
        alerts=alerts,
        supervision=supervision,
        endless=dict(endless),
        endless_phase=endless_phase,
        banner_enabled=bool(banner),
        high_contrast=high_contrast,
        monochrome=monochrome,
        ascii_mode=ascii_mode,
        state_error=state_error,
        updated_at=str(state.get("updated_at") or ""),
        now=str(now) if now is not None else utc_now_iso(),
    )


def _truncate(text: Any, width: int, *, ascii_mode: bool = False) -> str:
    """Clip text to ``width`` cells, marking truncation with an ellipsis."""
    value = str(text)
    if width <= 0:
        return ""
    if len(value) <= width:
        return value
    marker = "..." if ascii_mode else "…"
    if width <= len(marker):
        return value[:width]
    return value[: width - len(marker)] + marker


def _wrap_tokens(
    tokens: list[str], width: int | None, *, sep: str = "  "
) -> list[str]:
    """Greedy word/token wrap; hard-splits tokens longer than ``width``."""
    if width is None or width <= 0:
        return [sep.join(tokens)]
    lines: list[str] = []
    current = ""
    for raw in tokens:
        token = str(raw)
        if not token:
            continue
        while len(token) > width:
            if current:
                lines.append(current)
                current = ""
            lines.append(token[:width])
            token = token[width:]
        if not token:
            continue
        if not current:
            current = token
        elif len(current) + len(sep) + len(token) <= width:
            current = current + sep + token
        else:
            lines.append(current)
            current = token
    if current or not lines:
        lines.append(current)
    return lines


def _wrap_line(line: str, width: int | None) -> list[str]:
    """Wrap a single line without exceeding ``width`` cells."""
    if width is None or width <= 0 or len(line) <= width:
        return [line]
    wrapper_width = max(4, width)
    wrapped = textwrap.wrap(
        line,
        width=wrapper_width,
        subsequent_indent="  ",
        break_long_words=True,
        break_on_hyphens=False,
        replace_whitespace=False,
        drop_whitespace=True,
    )
    return wrapped or [_truncate(line, width)]


def _header_tokens(projection: Projection) -> list[str]:
    tokens = [
        f"repo={projection.repo}",
        f"branch={projection.branch}",
        f"mode={projection.mode}",
        f"status={projection.status}",
    ]
    done, total = task_progress(projection)
    if total:
        tokens.append(f"progress={done}/{total} tasks done")
    task_id = active_task_id(projection)
    if task_id:
        activity = activity_text(projection)
        tokens.append(f"current={task_id} {activity}".rstrip())
    if projection.state_error:
        tokens.append("state=unreadable")
    if projection.stop_requested:
        tokens.append("STOP=active")
    if projection.status == "cost_stopped" or str(
        projection.stop_reason or ""
    ).startswith(("cost_brake", "cost_cap")):
        tokens.append("BRAKE=active")
    return tokens


def render_header(
    projection: Projection,
    width: int | None = None,
    height: int | None = None,
) -> str:
    lines: list[str] = []
    if projection.banner_enabled:
        banner = ASCII_BANNER if projection.ascii_mode else BANNER
        banner_width = max((len(line) for line in banner.splitlines()), default=0)
        if (
            (width is not None and banner_width > width)
            or (height is not None and height < COMPACT_HEIGHT)
        ):
            lines.append("AUTOPILOT")
        else:
            lines.append(banner)
    else:
        lines.append("AUTOPILOT")
    tokens = _header_tokens(projection)
    if width is None:
        lines.append("  ".join(tokens))
    else:
        lines.extend(_wrap_tokens(tokens, width, sep="  "))
    result = "\n".join(lines)
    return _ascii_sanitize(result) if projection.ascii_mode else result


def _header(projection: Projection) -> str:
    return render_header(projection)


def _marker(index: int, selection: int) -> str:
    return ">" if index == selection else " "


def _clamp_selection(count: int, selection: int) -> int:
    if count <= 0:
        return 0
    return max(0, min(int(selection), count - 1))


def _cell(value: Any) -> str:
    return str(value).replace("\n", " ").replace("\r", " ")


def _table_lines(
    headers: list[str],
    rows: list[list[Any]],
    *,
    aligns: list[str] | None = None,
    indent: int = 2,
    gap: str = "  ",
    first_gap: str | None = None,
    max_width: int | None = None,
    ascii_mode: bool = False,
) -> list[str]:
    """Render a deterministic, column-aligned plain-text table.

    Textual uses Rich ``Table`` for the same data; this helper keeps the
    headless/CLI snapshot readable and aligned without Rich.  When
    ``max_width`` is supplied columns shrink and cells are ellipsized so no
    line ever exceeds the available terminal width.
    """
    if not rows:
        return []
    cols = len(headers)
    widths = [len(str(header)) for header in headers]
    clean_rows = [[_cell(cell) for cell in row] for row in rows]
    for row in clean_rows:
        for index in range(min(cols, len(row))):
            widths[index] = max(widths[index], len(row[index]))
    aligns = aligns or ["left"] * cols

    if max_width is not None and max_width > 0:
        sep_first = first_gap if first_gap is not None else gap
        gaps = (len(sep_first) + max(0, cols - 2) * len(gap)) if cols > 1 else 0
        available = max(1, max_width - indent - gaps)
        while sum(widths) > available:
            candidates = [i for i in range(cols) if widths[i] > 1]
            if not candidates:
                break
            widest = max(candidates, key=lambda i: widths[i])
            widths[widest] -= 1

    ellipsis_ascii = ascii_mode

    def fit(value: Any, width: int, align: str) -> str:
        text = _truncate(_cell(value), width, ascii_mode=ellipsis_ascii)
        if align == "right":
            return text.rjust(width)
        if align == "center":
            return text.center(width)
        return text.ljust(width)

    def join_cells(cells: list[str]) -> str:
        if cols <= 1:
            return cells[0] if cells else ""
        head = cells[0]
        rest = gap.join(cells[1:])
        return head + (first_gap if first_gap is not None else gap) + rest

    rule = "-" if ascii_mode else "─"
    lines: list[str] = []
    prefix = " " * indent
    lines.append(
        (
            prefix
            + join_cells(
                [
                    fit(str(headers[index]), widths[index], aligns[index])
                    for index in range(cols)
                ]
            )
        ).rstrip()
    )
    lines.append(
        (
            prefix
            + join_cells(
                [rule * widths[index] for index in range(cols)]
            )
        ).rstrip()
    )
    for row in clean_rows:
        cells = [
            fit(
                row[index] if index < len(row) else "",
                widths[index],
                aligns[index],
            )
            for index in range(cols)
        ]
        lines.append((prefix + join_cells(cells)).rstrip())
    if max_width is not None and max_width > 0:
        lines = [
            line if len(line) <= max_width else _truncate(line, max_width, ascii_mode=ascii_mode)
            for line in lines
        ]
    return lines


def _queue_columns(
    width: int | None,
) -> tuple[list[str], list[str], list[int]]:
    headers = [
        "",
        "id",
        "state",
        "attempts",
        "model",
        "verify",
        "cost",
        "runtime",
        "title",
    ]
    aligns = [
        "left",
        "left",
        "left",
        "right",
        "left",
        "left",
        "right",
        "right",
        "left",
    ]
    if width is None or width >= 100:
        return headers, aligns, list(range(len(headers)))
    if width >= 80:
        indices = [0, 1, 2, 4, 5, 6, 8]
    elif width >= 40:
        indices = [0, 1, 2, 6, 8]
    else:
        indices = [0, 1, 2]
    return (
        [headers[i] for i in indices],
        [aligns[i] for i in indices],
        indices,
    )


def _queue_body(
    projection: Projection,
    selection: int = 0,
    width: int | None = None,
) -> list[str]:
    lines = [_view_title(View.QUEUE)]
    meta: list[str] = []
    task_id = active_task_id(projection)
    if task_id:
        activity = activity_text(projection)
        meta.append(f"current={task_id} {activity}".rstrip())
    if projection.stop_after:
        meta.append(f"stop_after={projection.stop_after}")
    if projection.tasks:
        done, total = task_progress(projection)
        meta.append(f"tasks={len(projection.tasks)}")
        meta.append(f"progress={done}/{total} done")
    if meta:
        lines.append("")
        if width is None:
            lines.append("  " + "  ·  ".join(meta))
        else:
            for meta_line in _wrap_tokens(
                meta, max(4, width - 2), sep="  ·  "
            ):
                lines.append("  " + meta_line)
    if not projection.tasks:
        if projection.state_error:
            lines.append("")
            lines.append(f"  ! {projection.state_error}")
        lines.extend(_empty_state_lines(View.QUEUE))
        return lines
    selection = _clamp_selection(len(projection.tasks), selection)
    metrics = _task_metrics(projection.events, now=_projection_now(projection))
    rows: list[list[Any]] = []
    for index, task in enumerate(projection.tasks):
        task_id = str(task.get("id", "?"))
        model = str(task.get("model_used") or task.get("model") or "-")
        task_metric = metrics.get(task_id)
        rows.append(
            [
                _marker(index, selection),
                task_id,
                task.get("state", "?"),
                task.get("attempts", 0),
                model,
                _task_verify_text(task, task_metric),
                _task_cost_text(task_metric),
                _task_runtime_text(task_metric),
                task.get("title", ""),
            ]
        )
    headers, aligns, indices = _queue_columns(width)
    if indices != list(range(9)):
        rows = [[row[i] for i in indices] for row in rows]
    lines.append("")
    lines.extend(
        _table_lines(
            headers,
            rows,
            aligns=aligns,
            first_gap=" ",
            max_width=width,
            ascii_mode=projection.ascii_mode,
        )
    )
    task = projection.tasks[selection]
    error = task.get("last_error")
    if error:
        summary = failure_summary(task)
        suffix = f"  [{summary}]" if summary else ""
        error_line = f"      last_error: {error}{suffix}"
        if width is None:
            lines.append(error_line)
        else:
            lines.extend(_wrap_line(error_line, width))
    return lines


def _event_summary(event: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in (
        "status",
        "event",
        "reason",
        "model",
        "to_model",
        "amount_usd",
        "cost_kind",
        "policy",
        "error",
        "message",
    ):
        value = event.get(key)
        if value is not None and value != "":
            text = str(value)
            if len(text) > 80:
                text = text[:77] + "..."
            parts.append(f"{key}={text}")
    return " ".join(parts)


def _ledger_columns(
    width: int | None,
) -> tuple[list[str], list[str], list[int]]:
    headers = ["", "#", "ts", "kind", "task", "summary"]
    aligns = ["left", "right", "left", "left", "left", "left"]
    if width is None or width >= 80:
        return headers, aligns, list(range(len(headers)))
    if width >= 30:
        indices = [0, 3, 4, 5]
    else:
        indices = [0, 3, 5]
    return (
        [headers[i] for i in indices],
        [aligns[i] for i in indices],
        indices,
    )


def _ledger_body(
    projection: Projection,
    selection: int = 0,
    *,
    ledger_scroll: int = 0,
    width: int | None = None,
) -> list[str]:
    lines = [_view_title(View.LEDGER)]
    if not projection.events:
        lines.extend(_empty_state_lines(View.LEDGER))
        return lines
    start, visible = _ledger_window(projection.events, ledger_scroll)
    selection = _clamp_selection(len(visible), selection)
    end = start + len(visible)
    older = start
    newer = len(projection.events) - end
    indicator = [
        f"showing events {start + 1}-{end} of {len(projection.events)} (redacted)"
    ]
    if older:
        indicator.append(f"{older} older hidden")
    if newer:
        indicator.append(f"{newer} newer hidden")
    indicator.append(f"row {selection + 1}/{len(visible)}")
    lines.append("")
    if width is None:
        lines.append("  " + "  ·  ".join(indicator))
    else:
        for indicator_line in _wrap_tokens(
            indicator, max(4, width - 2), sep="  ·  "
        ):
            lines.append("  " + indicator_line)
    rows: list[list[Any]] = []
    for offset, event in enumerate(visible):
        index = start + offset
        rows.append(
            [
                _marker(offset, selection),
                index + 1,
                _short_ts(event.get("ts")),
                str(event.get("kind", "?")),
                event.get("task_id", "-"),
                _event_summary(event),
            ]
        )
    headers, aligns, indices = _ledger_columns(width)
    if indices != list(range(6)):
        rows = [[row[i] for i in indices] for row in rows]
    lines.append("")
    lines.extend(
        _table_lines(
            headers,
            rows,
            aligns=aligns,
            first_gap=" ",
            max_width=width,
            ascii_mode=projection.ascii_mode,
        )
    )
    return lines


def _cost_detail(projection: Projection, selection: int = 0) -> dict[str, Any]:
    """Cost row plus the underlying ledger events for task drill-down."""
    rows = _cost_rows(projection.events)
    if not rows:
        return dict(projection.cost or cost_summary([]))
    selection = _clamp_selection(len(rows), selection)
    detail = dict(rows[selection])
    detail["total_usd"] = detail["reported"] + detail["estimated"]
    task = detail["task"]
    detail["events"] = [
        scrub(event)
        for event in projection.events
        if event.get("kind") == "cost"
        and str(event.get("task_id") or "-") == task
    ]
    return detail


def _cost_rows(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for event in events:
        if event.get("kind") != "cost":
            continue
        task_id = str(event.get("task_id") or "-")
        row = rows.setdefault(
            task_id,
            {"task": task_id, "reported": 0.0, "estimated": 0.0, "unknown": 0},
        )
        amount = _safe_float(event.get("amount_usd"))
        kind = event.get("cost_kind") or "unknown"
        if amount is None or kind == "unknown":
            row["unknown"] += 1
        elif kind == "reported":
            row["reported"] += amount
        else:
            row["estimated"] += amount
    return [rows[key] for key in sorted(rows)]


def _cost_columns(
    width: int | None,
) -> tuple[list[str], list[str], list[int] | None]:
    headers = ["", "task", "reported", "estimated", "unknown", "share"]
    aligns = ["left", "left", "right", "right", "right", "right"]
    if width is None or width >= 80:
        return headers, aligns, list(range(len(headers)))
    if width >= 50:
        indices = [0, 1, 2, 3, 5]
        return [headers[i] for i in indices], [aligns[i] for i in indices], indices
    # Very narrow: show a compact task + total column.
    return ["", "task", "total"], ["left", "left", "right"], None


def _cost_body(
    projection: Projection,
    selection: int = 0,
    width: int | None = None,
) -> list[str]:
    cost = projection.cost or cost_summary([])
    rows = _cost_rows(projection.events)
    selection = _clamp_selection(len(rows), selection)
    reported = _safe_float(cost.get("reported_usd", 0.0)) or 0.0
    estimated = _safe_float(cost.get("estimated_usd", 0.0)) or 0.0
    total = reported + estimated
    lines = [
        _view_title(View.COST),
        "",
        f"  reported_usd : {reported:.4f}",
        f"  estimated_usd: {estimated:.4f}",
        f"  total_usd    : {total:.4f}",
        f"  unknown      : {cost.get('unknown_count', 0)}",
        f"  blocked      : {cost.get('blocked_count', 0)}",
        "",
        "  per-task cost",
    ]
    if width is not None:
        wrapped: list[str] = []
        for line in lines:
            wrapped.extend(_wrap_line(line, width))
        lines = wrapped
    if rows:
        grand_total = sum(row["reported"] + row["estimated"] for row in rows)
        headers, aligns, indices = _cost_columns(width)
        table_rows: list[list[Any]] = []
        for index, row in enumerate(rows):
            row_total = row["reported"] + row["estimated"]
            share = (row_total / grand_total * 100.0) if grand_total > 0 else 0.0
            full = [
                _marker(index, selection),
                row["task"],
                f"{row['reported']:.4f}",
                f"{row['estimated']:.4f}",
                row["unknown"],
                f"{share:.0f}%",
            ]
            if indices is None:
                table_rows.append([full[0], full[1], f"{row_total:.4f}"])
            else:
                table_rows.append([full[i] for i in indices])
        lines.append("")
        lines.extend(
            _table_lines(
                headers,
                table_rows,
                aligns=aligns,
                first_gap=" ",
                max_width=width,
                ascii_mode=projection.ascii_mode,
            )
        )
    else:
        lines.extend(_empty_state_lines(View.COST)[1:])
    return lines


def _providers_columns(
    width: int | None,
) -> tuple[list[str], list[str], list[int]]:
    headers = ["", "kind", "name", "status", "detail"]
    aligns = ["left", "left", "left", "left", "left"]
    if width is None or width >= 80:
        return headers, aligns, list(range(len(headers)))
    if width >= 50:
        indices = [0, 2, 3, 4]
    else:
        indices = [0, 2, 3]
    return (
        [headers[i] for i in indices],
        [aligns[i] for i in indices],
        indices,
    )


def _providers_body(
    projection: Projection,
    selection: int = 0,
    width: int | None = None,
) -> list[str]:
    lines = [_view_title(View.PROVIDERS), ""]
    summary = (
        f"  providers={len(projection.providers)}  ·  "
        f"profiles={len(projection.profiles)}"
    )
    if width is None or len(summary) <= width:
        lines.append(summary)
    else:
        lines.extend(_wrap_line(summary, width))
    rows: list[list[Any]] = []
    for provider in projection.providers:
        name = str(provider.get("name", "?"))
        status = str(provider.get("status", "configured"))
        detail: list[str] = []
        if provider.get("base_url"):
            detail.append(f"base_url={provider['base_url']}")
        if provider.get("api_key_env"):
            detail.append(f"key_env={provider['api_key_env']}")
        if provider.get("default_model_profile"):
            detail.append(f"profile={provider['default_model_profile']}")
        rows.append(["provider", name, status, "  ".join(detail)])
    for profile in projection.profiles:
        name = str(profile.get("name", "?"))
        model = str(profile.get("model", ""))
        source = str(profile.get("source", ""))
        fallback = profile.get("fallback") or []
        detail = []
        if source:
            detail.append(f"source={source}")
        if fallback:
            detail.append(f"fallback={','.join(str(x) for x in fallback)}")
        rows.append(["profile", name, model, "  ".join(detail)])
    if not rows:
        lines.extend(_empty_state_lines(View.PROVIDERS))
        return lines
    selection = _clamp_selection(len(rows), selection)
    table_rows = [
        [_marker(index, selection), *row]
        for index, row in enumerate(rows)
    ]
    headers, aligns, indices = _providers_columns(width)
    if indices != list(range(5)):
        table_rows = [[row[i] for i in indices] for row in table_rows]
    lines.append("")
    lines.extend(
        _table_lines(
            headers,
            table_rows,
            aligns=aligns,
            first_gap=" ",
            max_width=width,
            ascii_mode=projection.ascii_mode,
        )
    )
    return lines


def _status_body(
    projection: Projection,
    selection: int = 0,
    width: int | None = None,
) -> list[str]:
    counts: dict[str, int] = {}
    for task in projection.tasks:
        state = str(task.get("state", "unknown"))
        counts[state] = counts.get(state, 0) + 1
    summary = ", ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "none"
    stall = projection.stall or stall_status({}, [])
    health = projection.health or health_snapshot({})
    alerts = projection.alerts or {}
    supervision = projection.supervision or {}
    endpoint = (
        f"{supervision.get('health_host', '127.0.0.1')}:"
        f"{supervision.get('health_port', 18765)}"
    )
    destinations = ["file"]
    if supervision.get("alert_stdout"):
        destinations.append("stdout")
    if supervision.get("alert_webhook_configured"):
        destinations.append("webhook")
    if supervision.get("alert_command_configured"):
        destinations.append("command")
    last_alert = (
        f"{alerts.get('last_event')} @ {alerts.get('last_ts')}"
        if alerts.get("last_event")
        else "-"
    )
    def kv(label: str, value: Any) -> str:
        return f"  {label:<18}: {value}"

    failures: list[str] = []
    for task in projection.tasks:
        state = str(task.get("state") or "")
        if state in {"failed", "blocked", "stalled"} or task.get("last_error"):
            reason_text = failure_summary(task) or state or "failed"
            failures.append(
                kv(
                    f"failure_{task.get('id', '?')}",
                    f"{state} — {reason_text}",
                )
            )

    lines = [
        _view_title(View.STATUS),
        "",
        "  ── runtime",
        kv("health_status", health.get("status", "idle")),
        kv("health_live", health.get("live", True)),
        kv("health_ready", health.get("ready", True)),
        kv("running", projection.running),
        kv("status", projection.status),
        kv("supervisor_status", projection.supervisor_status),
        kv("stop_requested", projection.stop_requested),
        kv("stop_reason", projection.stop_reason or "-"),
        kv("status_note", status_explanation(projection)),
        kv("current_task", projection.current_task or "-"),
        kv("health_detail", health.get("detail", "") or "-"),
        kv(
            "health_issues",
            ",".join(str(i) for i in health.get("issues", [])) or "-",
        ),
        kv("health_endpoint", endpoint),
        kv("state_error", projection.state_error or "-"),
        "",
        "  ── stall",
        kv("stall_detected", stall.get("detected", False)),
        kv("stall_task", stall.get("task_id") or "-"),
        kv("stall_policy", stall.get("policy") or "-"),
        kv("stall_last_event", stall.get("last_event") or "-"),
        kv("stall_cleared", stall.get("cleared", False)),
        "",
        "  ── alerts",
        kv(
            "alert_dedupe_s",
            supervision.get("alert_dedupe_window_seconds", 300),
        ),
        kv("alert_destinations", ",".join(destinations)),
        kv("alerts_total", alerts.get("total", 0)),
        kv("alerts_delivered", alerts.get("delivered", 0)),
        kv("alerts_duplicates", alerts.get("duplicates", 0)),
        kv("alerts_rate_limited", alerts.get("rate_limited", 0)),
        kv("alerts_failures", alerts.get("delivery_failures", 0)),
        kv("alerts_last", last_alert),
        "",
        "  ── failures",
        *failures,
        *([] if failures else [kv("failures", "none")]),
        "",
        "  ── context",
        kv("repo/branch", f"{projection.repo} @ {projection.branch}"),
        kv("mode", projection.mode),
        kv("stop_after", projection.stop_after or "-"),
        kv("tasks", summary),
        kv("state_dir", projection.state_dir),
        kv("updated_at", projection.updated_at or "-"),
    ]
    phase = projection.endless_phase
    if phase:
        # The endless phase summary is persisted at the end of a phase; show
        # it so the last endless outcome is visible in the TUI status view
        # instead of only in the headless summary/ledger.
        lines.extend(
            [
                "",
                "  ── endless phase",
                kv("endless_end_reason", phase.get("end_reason", "-")),
                kv("endless_rounds", phase.get("rounds", "-")),
                kv("endless_failures", phase.get("failures", "-")),
            ]
        )
        if phase.get("stopped"):
            lines.append(kv("endless_stopped", True))
        if phase.get("stalled"):
            lines.append(
                kv("endless_stalled_task", phase.get("stalled_task") or "-")
            )
        if phase.get("cost_stop"):
            lines.append(kv("endless_cost_stop", True))
    if width is None:
        return lines
    wrapped: list[str] = []
    for line in lines:
        if len(line) <= width:
            wrapped.append(line)
        else:
            wrapped.extend(_wrap_line(line, width))
    return wrapped


_BODY = {
    View.QUEUE: _queue_body,
    View.LEDGER: _ledger_body,
    View.COST: _cost_body,
    View.PROVIDERS: _providers_body,
    View.STATUS: _status_body,
}


def item_count(view: View, projection: Projection) -> int:
    """Number of selectable rows in a view for j/k navigation."""
    if view is View.QUEUE:
        return len(projection.tasks)
    if view is View.LEDGER:
        return min(len(projection.events), _LEDGER_WINDOW)
    if view is View.COST:
        return len(_cost_rows(projection.events))
    if view is View.PROVIDERS:
        return len(projection.providers) + len(projection.profiles)
    return 0


def render_view(
    view: View,
    projection: Projection,
    *,
    selection: int = 0,
    ledger_scroll: int = 0,
    width: int | None = None,
) -> str:
    if view is View.LEDGER:
        lines = _ledger_body(
            projection,
            selection,
            ledger_scroll=ledger_scroll,
            width=width,
        )
    else:
        lines = _BODY[view](projection, selection, width=width)
    if width is not None:
        wrapped: list[str] = []
        for line in lines:
            wrapped.extend(_wrap_line(line, width))
        lines = wrapped
    result = "\n".join(lines)
    return _ascii_sanitize(result) if projection.ascii_mode else result


def _json_block(value: Any) -> list[str]:
    return json.dumps(scrub(value), indent=2, sort_keys=True).splitlines()


def render_detail(
    view: View,
    projection: Projection,
    *,
    selection: int = 0,
    ledger_scroll: int = 0,
    width: int | None = None,
) -> str:
    """Drill-down detail for the selected row (Enter)."""
    lines = [f"◆ [detail] {VIEW_LABELS[view]}", ""]
    if view is View.QUEUE:
        if projection.tasks:
            selection = _clamp_selection(len(projection.tasks), selection)
            lines.extend(_json_block(projection.tasks[selection]))
        else:
            lines.append(f"  {EMPTY_DETAIL_TEXT}")
    elif view is View.LEDGER:
        if projection.events:
            _start, visible = _ledger_window(
                projection.events, ledger_scroll
            )
            selection = _clamp_selection(len(visible), selection)
            lines.extend(_json_block(visible[selection]))
        else:
            lines.append(f"  {EMPTY_DETAIL_TEXT}")
    elif view is View.COST:
        rows = _cost_rows(projection.events)
        if rows:
            lines.extend(_json_block(_cost_detail(projection, selection)))
        else:
            lines.append(f"  {EMPTY_DETAIL_TEXT}")
    elif view is View.PROVIDERS:
        rows: list[dict[str, Any]] = list(projection.providers) + list(
            projection.profiles
        )
        if rows:
            selection = _clamp_selection(len(rows), selection)
            lines.extend(_json_block(rows[selection]))
        else:
            lines.append(f"  {EMPTY_DETAIL_TEXT}")
    else:
        lines.extend(
            _json_block(
                {
                    "status": projection.status,
                    "supervisor_status": projection.supervisor_status,
                    "stop_reason": projection.stop_reason,
                    "stall": projection.stall,
                    "health": projection.health,
                    "alerts": projection.alerts,
                    "supervision": projection.supervision,
                    "current_task": projection.current_task,
                    "endless": projection.endless,
                }
            )
        )
    lines.append("")
    lines.append("Esc:back")
    if width is not None:
        wrapped: list[str] = []
        for line in lines:
            wrapped.extend(_wrap_line(line, width))
        lines = wrapped
    result = "\n".join(lines)
    return _ascii_sanitize(result) if projection.ascii_mode else result


def render_screen(
    view: View,
    projection: Projection,
    *,
    status_message: str = "",
    help_open: bool = False,
    selection: int = 0,
    detail_open: bool = False,
    ledger_scroll: int = 0,
    width: int | None = None,
    height: int | None = None,
) -> str:
    """Full-screen text projection (header, body, status line, footer hints)."""
    if help_open:
        body_lines = KEYMAP.help_lines(view)
        if width is not None:
            wrapped_help: list[str] = []
            for line in body_lines:
                wrapped_help.extend(_wrap_line(line, width))
            body_lines = wrapped_help
    elif detail_open:
        body_lines = render_detail(
            view,
            projection,
            selection=selection,
            ledger_scroll=ledger_scroll,
            width=width,
        ).splitlines()
    else:
        body_lines = render_view(
            view,
            projection,
            selection=selection,
            ledger_scroll=ledger_scroll,
            width=width,
        ).splitlines()
    status_line = f"-- {status_message or 'ready'} --"
    if width is not None and len(status_line) > width:
        status_line = _truncate(
            status_line, width, ascii_mode=projection.ascii_mode
        )
    available = control_availability(view, projection)
    footer = KEYMAP.footer_hints(view, available=available, width=width)
    header = render_header(projection, width=width, height=height)
    header_lines = header.splitlines()
    use_blanks = True
    if height is not None:
        # Reserve header, status and footer; blank separators are dropped on
        # very short terminals so the body still gets at least one row.
        fixed = len(header_lines) + 4
        available_rows = height - fixed
        if available_rows < 1:
            use_blanks = False
            fixed = len(header_lines) + 2
            available_rows = height - fixed
        if available_rows < 1 and len(header_lines) > 1:
            # Clip context header lines rather than overflowing the screen.
            max_header = max(1, height - 3)
            header_lines = header_lines[:max_header]
            available_rows = max(1, height - len(header_lines) - 2)
        available_rows = max(1, available_rows)
        if len(body_lines) > available_rows:
            selected_index = next(
                (
                    index
                    for index, line in enumerate(body_lines)
                    if line.lstrip().startswith("> ")
                ),
                0,
            )
            start = max(
                0,
                min(
                    selected_index - available_rows // 2,
                    len(body_lines) - available_rows,
                ),
            )
            body_lines = body_lines[start : start + available_rows]
    if use_blanks:
        lines = [*header_lines, "", *body_lines, "", status_line, footer]
    else:
        lines = [*header_lines, *body_lines, status_line, footer]
    if height is not None and len(lines) > height:
        lines = lines[:height]
    result = "\n".join(lines)
    return _ascii_sanitize(result) if projection.ascii_mode else result
