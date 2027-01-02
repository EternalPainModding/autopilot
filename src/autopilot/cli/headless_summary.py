# SPDX-License-Identifier: Apache-2.0
"""Headless summary projection for parity tests against the TUI view.

Plan section: 5 (TUI projection parity with the headless view is tested) and
section 11 (dashboard parity tests compare output against state/ledger).
Boundary: stdlib plus ``autopilot.core.state`` / ``autopilot.core.ledger``
readers only; no TUI imports and no mutation of state files.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from autopilot.core.ledger import Ledger, cost_summary, scrub
from autopilot.core.state import (
    StateStore,
    current_task_id,
    health_snapshot,
    stall_status,
    task_entries,
)

_ACTIVE = frozenset({"claimed", "running", "verifying"})
_TERMINAL = frozenset(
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


def _rows(raw: Any, *, list_key: str | None = None) -> list[dict[str, Any]]:
    if isinstance(raw, list):
        return [scrub(item) for item in raw if isinstance(item, dict)]
    if isinstance(raw, dict):
        if list_key and list_key in raw:
            return _rows(raw.get(list_key))
        result: list[dict[str, Any]] = []
        for name, entry in raw.items():
            if isinstance(entry, dict):
                row = dict(entry)
                row.setdefault("name", str(name))
            else:
                row = {"name": str(name), "status": "configured"}
            result.append(scrub(row))
        return result
    return []


def summarize_state_dir(state_dir: Path) -> dict[str, Any]:
    """Compute the headless summary from state.json + ledger.jsonl."""
    state_dir = Path(state_dir)
    store = StateStore(state_dir)
    state = store.read_state()
    events = [scrub(event) for event in Ledger(store.ledger_path).read_all()]
    raw_tasks = task_entries(state)
    tasks = [scrub(t) for t in raw_tasks if isinstance(t, dict)]
    providers = _rows(state.get("providers"))
    if not providers:
        seen: set[str] = set()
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
            providers.append({"name": name, "status": "observed"})
    profiles = _rows(
        state.get("profiles", state.get("model_profiles")),
        list_key="profiles",
    )
    if not profiles:
        seen_profiles: set[str] = set()
        for event in events:
            if event.get("kind") not in {"start", "model_fallback"}:
                continue
            profile = event.get("profile")
            model = event.get("model") or event.get("to_model")
            name = str(profile) if profile else (str(model) if model else "")
            if not name or name in seen_profiles:
                continue
            seen_profiles.add(name)
            profiles.append(
                {
                    "name": name,
                    "model": str(model or ""),
                    "source": str(event.get("source") or "ledger"),
                    "fallback": [],
                }
            )
    stop_requested = store.stop_requested()
    stop_reason = str(state.get("stop_reason") or "")
    if stop_requested and not stop_reason:
        stop_reason = store.stop_reason() or "stop requested"
    active = any(str(task.get("state", "")) in _ACTIVE for task in tasks)
    running = bool(state.get("running"))
    raw_status = str(state.get("status") or "")
    if stop_requested:
        status = "stopped"
    elif raw_status in {"stalled", "cost_stopped"}:
        status = raw_status
    elif active or running:
        status = "running"
    elif raw_status in _TERMINAL:
        status = raw_status
    else:
        status = "idle"
    stall = stall_status(state, events)
    health = health_snapshot(state, events, stop_requested=stop_requested)
    cost = cost_summary(events)
    return {
        "repo": str(state.get("repo") or "<your-repo>"),
        "branch": str(state.get("branch") or "<branch>"),
        "mode": str(state.get("mode") or "batch"),
        "endless_phase": (
            scrub(state.get("endless_phase"))
            if isinstance(state.get("endless_phase"), dict)
            else None
        ),
        "status": status,
        "supervisor_status": raw_status or "idle",
        "stop_requested": stop_requested,
        "stop_reason": stop_reason,
        "current_task": current_task_id(
            state, stop_requested=stop_requested
        ),
        "stop_after": (
            str(state["stop_after"]) if state.get("stop_after") is not None else None
        ),
        "tasks": [
            {
                "id": str(task.get("id", "")),
                "state": str(task.get("state", "")),
                "attempts": _safe_int(task.get("attempts", 0)),
                "title": str(task.get("title", "")),
                "last_error": task.get("last_error"),
            }
            for task in tasks
        ],
        "cost": {
            "reported_usd": cost.get("reported_usd", 0.0),
            "estimated_usd": cost.get("estimated_usd", 0.0),
            "unknown_count": cost.get("unknown_count", 0),
            "blocked_count": cost.get("blocked_count", 0),
        },
        "providers": [
            {"name": str(item.get("name", "")), "status": str(item.get("status", ""))}
            for item in providers
        ],
        "profiles": [
            {
                "name": str(item.get("name", "")),
                "model": str(item.get("model", "")),
                "source": str(item.get("source", "")),
            }
            for item in profiles
        ],
        "stall": {
            "detected": bool(stall.get("detected", False)),
            "task_id": stall.get("task_id"),
            "reason": str(stall.get("reason", "")),
            "policy": str(stall.get("policy", "")),
            "last_event": str(stall.get("last_event", "")),
            "cleared": bool(stall.get("cleared", False)),
        },
        "health": {
            "status": str(health.get("status", "idle")),
            "live": bool(health.get("live", True)),
            "ready": bool(health.get("ready", True)),
            "detail": str(health.get("detail", "")),
            "issues": list(health.get("issues", [])),
        },
    }
