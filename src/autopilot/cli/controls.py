# SPDX-License-Identifier: Apache-2.0
"""Policy-mediated operator controls shared by CLI commands and the TUI.

Plan section: 4 (STOP semantics, cost brake, stall response; TUI controls go
through the same policy engine as the CLI) and section 5 (single policy path).
Boundary: stdlib plus ``autopilot.core.policy``, ``autopilot.core.state``,
``autopilot.core.ledger``, and core models; no TUI, provider, harness, or
legacy imports.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from autopilot.core.ledger import Ledger
from autopilot.core.policy import Policy
from autopilot.core.state import StateStore, stall_status
from autopilot.supervision.alerts import emit_alerts_from_ledger


@dataclass(frozen=True)
class ControlResult:
    """Outcome of a policy-mediated operator control action."""

    ok: bool
    action: str
    message: str
    changed: bool = False
    task_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "action": self.action,
            "message": self.message,
            "changed": self.changed,
            "task_id": self.task_id,
        }


def record_stop_effect(
    store: StateStore,
    ledger: Ledger,
    reason: str,
    *,
    source: str = "operator",
    status: str = "stopped",
    event_kinds: tuple[str, ...] = ("stop",),
) -> dict[str, Any]:
    """Write the canonical STOP state and ledger effect (shared by CLI/TUI)."""
    text = str(reason or "stop requested").strip() or "stop requested"

    def mutate(existing: dict[str, Any]) -> dict[str, Any]:
        existing.update(
            {
                "status": status,
                "stop_reason": text,
                "running": False,
                "current_task": None,
            }
        )
        return existing

    store.update(mutate)
    if store.recovered_from is not None:
        ledger.append(
            "state_recovered",
            action="quarantined",
            path=str(store.recovered_from),
            source=source,
        )
    last: dict[str, Any] = {}
    for kind in event_kinds:
        last = ledger.append(kind, reason=text, source=source)
    try:
        emit_alerts_from_ledger(store.state_dir)
    except Exception:
        pass
    return last


def apply_stop(
    state_dir: Path,
    reason: str = "operator stop",
    *,
    policy: Policy | None = None,
) -> ControlResult:
    """Graceful STOP: sentinel prevents new claims; active work completes."""
    text = str(reason or "operator stop").strip() or "operator stop"
    store = StateStore(state_dir)
    ledger = Ledger(store.ledger_path)
    store.request_stop(text)
    record_stop_effect(store, ledger, text)
    return ControlResult(
        ok=True,
        action="stop",
        message=f"STOP requested: {text}",
        changed=True,
    )


def apply_cost_brake(
    state_dir: Path,
    reason: str = "operator cost brake",
    *,
    policy: Policy | None = None,
) -> ControlResult:
    """Emergency cost brake: STOP + cost_stopped state + ledger evidence."""
    raw = str(reason or "operator cost brake").strip() or "operator cost brake"
    label = raw if raw.startswith("cost_brake:") else f"cost_brake:{raw}"
    store = StateStore(state_dir)
    ledger = Ledger(store.ledger_path)
    store.request_stop(label)
    record_stop_effect(
        store,
        ledger,
        label,
        source="operator_cost_brake",
        status="cost_stopped",
        event_kinds=("cost_stop", "stop"),
    )
    return ControlResult(
        ok=True,
        action="cost_brake",
        message=f"cost brake engaged: {label}",
        changed=True,
    )


def apply_restart_stalled(
    state_dir: Path,
    reason: str = "operator restart",
    *,
    policy: Policy | None = None,
) -> ControlResult:
    """Restart a stalled task group by requeuing it through policy gates.

    The stalled task is only moved back to ``ready``; the next supervisor
    pass still runs the full verification, commit, and push policy. STOP or an
    active cost brake always refuses the restart.
    """
    text = str(reason or "operator restart").strip() or "operator restart"
    store = StateStore(state_dir)
    ledger = Ledger(store.ledger_path)
    active_policy = policy or Policy.from_env(state_dir=state_dir)
    outcome: dict[str, Any] = {}

    def mutate(state: dict[str, Any]) -> dict[str, Any] | None:
        events = ledger.read_all()
        stall = stall_status(state, events)
        allowed, denial = active_policy.restart_stalled_allowed(
            state,
            stop_requested=store.stop_requested(),
            stalled=bool(stall.get("detected")),
        )
        if not allowed:
            outcome["result"] = ControlResult(
                ok=False,
                action="restart_stalled",
                message=f"restart refused: {denial}",
                task_id=stall.get("task_id"),
            )
            return None
        task_id = stall.get("task_id")
        tasks = state.get("tasks")
        if not isinstance(tasks, list):
            tasks = []
        target: dict[str, Any] | None = None
        for entry in tasks:
            if not isinstance(entry, dict):
                continue
            if task_id is not None and str(entry.get("id")) == str(task_id):
                target = entry
                break
            if task_id is None and "stall" in str(entry.get("last_error") or "").lower():
                target = entry
                task_id = str(entry.get("id"))
                break
        if target is None:
            outcome["result"] = ControlResult(
                ok=False,
                action="restart_stalled",
                message="restart refused: stalled task not found in state",
                task_id=task_id,
            )
            return None
        old_state = str(target.get("state") or "failed")
        if old_state in {"done", "ready", "pending"}:
            outcome["result"] = ControlResult(
                ok=False,
                action="restart_stalled",
                message=(
                    f"restart refused: task {task_id} is {old_state}, not stalled"
                ),
                task_id=str(task_id),
            )
            return None
        target["state"] = "ready"
        target["lease_owner"] = None
        target["leased_at"] = None
        target["lease_expires_at"] = None
        target["last_error"] = None
        state["tasks"] = tasks
        state["status"] = "ready"
        state["stop_reason"] = None
        state["running"] = False
        state["current_task"] = None
        outcome["old_state"] = old_state
        outcome["task_id"] = str(task_id)
        outcome["policy"] = stall.get("policy")
        outcome["pgid"] = stall.get("pgid")
        return state

    store.update(mutate)
    result = outcome.get("result")
    if result is not None:
        return result
    task_id = outcome["task_id"]
    old_state = outcome["old_state"]
    ledger.append(
        "task_transition",
        task_id=task_id,
        old=old_state,
        new="ready",
        reason=text,
        source="operator",
    )
    ledger.append(
        "stall_restart",
        task_id=task_id,
        old_state=old_state,
        new_state="ready",
        reason=text,
        policy=outcome.get("policy"),
        pgid=outcome.get("pgid"),
        source="operator",
    )
    return ControlResult(
        ok=True,
        action="restart_stalled",
        message=f"restarted stalled task {task_id}: {old_state} -> ready",
        changed=True,
        task_id=task_id,
    )


class OperatorControls:
    """Controller injected into the TUI by the CLI (same functions as CLI)."""

    def __init__(self, state_dir: Path, *, policy: Policy | None = None) -> None:
        self.state_dir = Path(state_dir)
        self.policy = policy

    def stop(self, reason: str = "operator stop") -> ControlResult:
        return apply_stop(self.state_dir, reason, policy=self.policy)

    def cost_brake(self, reason: str = "operator cost brake") -> ControlResult:
        return apply_cost_brake(self.state_dir, reason, policy=self.policy)

    def restart_stalled(self, reason: str = "operator restart") -> ControlResult:
        return apply_restart_stalled(self.state_dir, reason, policy=self.policy)
