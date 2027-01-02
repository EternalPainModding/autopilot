# SPDX-License-Identifier: Apache-2.0
"""Headless supervisor: claim -> harness -> verify -> commit -> ledger.

Plan section: 4 (batch mode, verify gates, commit/push policy, STOP, cost
guard, fallback chains) and section 5 (supervisor sits above queue, provider
layer, and harness adapter without bypassing policy).
Boundary: stdlib plus core queue/state/ledger/policy/models/errors, provider
registry/profiles, and harness adapter contract only; no TUI, no legacy code.
"""

from __future__ import annotations

import math
import os
import re
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from autopilot.core.env import minimal_env
from autopilot.core.errors import (
    ConfigError,
    CostCapExceeded,
    MissingCommitError,
    PolicyError,
    StopRequested,
)
from autopilot.core.ledger import Ledger, cost_summary, redact_text
from autopilot.core.models import (
    ACTIVE_STATES,
    DEFAULT_VERIFY_TIMEOUT_SECONDS,
    CostRecord,
    Task,
    TaskState,
)
from autopilot.core.policy import Policy
from autopilot.core.process import (
    PID_FILENAME,
    LeaderLock,
    clear_pid_file,
    process_start_ticks,
    terminate_process_group,
    write_pid_file,
)
from autopilot.core.queue import Queue
from autopilot.core.state import StateStore
from autopilot.harness.adapter import (
    HarnessAdapter,
    HarnessEvent,
    HarnessResult,
    HarnessStatus,
)
from autopilot.harness.factory import task_harness_factory
from autopilot.providers.config import provider_statuses
from autopilot.providers.profiles import (
    ModelChoice,
    ModelProfile,
    build_model_chain,
)
from autopilot.providers.registry import ProviderRegistry
from autopilot.supervision.alerts import (
    emit_alert_for_ledger_event,
    emit_phase_end_alert,
)
from .commit import (
    commit_verified_work,
    current_head,
    ensure_task_branch,
    is_git_workspace,
    pre_task_snapshot,
    push_if_allowed,
)
from .endless import (
    append_endless_memory,
    evaluate_progress_hooks,
    resolve_round_spec,
    write_state_snapshot,
)
from .fallback import FailureClass, classify_failure
from .stall import (
    StallDetector,
    StallPolicy,
    parse_stall_policy,
    workspace_fingerprint,
)
from .verify import VerifyResult, run_verify_commands


class RunOutcome(str, Enum):
    COMPLETED = "completed"
    PARTIAL_FAILURE = "partial_failure"
    STOPPED = "stopped"
    COST_STOPPED = "cost_stopped"
    STALLED = "stalled"
    ERROR = "error"


@dataclass(frozen=True)
class RunReport:
    outcome: RunOutcome
    stop_reason: str | None = None
    boundary_reached: bool = False
    errors: tuple[str, ...] = ()
    cost: dict[str, Any] = field(default_factory=dict)
    endless: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome.value,
            "stop_reason": self.stop_reason,
            "boundary_reached": self.boundary_reached,
            "errors": list(self.errors),
            "cost": dict(self.cost),
            "endless": dict(self.endless),
        }


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _optional_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _safe_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


_DEFAULT_HARNESS_FACTORY = task_harness_factory(default="stub")


def _default_harness_factory(task: Task) -> HarnessAdapter:
    if task.harness is None and os.environ.get("AUTOPILOT_OPENCODE_BIN"):
        return task_harness_factory(default="opencode")(task)
    return _DEFAULT_HARNESS_FACTORY(task)


def _verify_budget_seconds(task: Task, defaults: Any | None) -> float:
    """Per-command verification budget, independent of the stall window.

    A task's ``verify_timeout_seconds`` wins; otherwise the registry default is
    used. Missing, non-finite, or non-positive values fall back to the module
    constant so verification can never block without a bound. ``stall_seconds
    = 0`` still disables stall detection but does not disable this budget.
    """
    candidate = task.verify_timeout_seconds
    if candidate is None:
        candidate = getattr(
            defaults,
            "verify_timeout_seconds",
            DEFAULT_VERIFY_TIMEOUT_SECONDS,
        )
    if candidate is None:
        candidate = DEFAULT_VERIFY_TIMEOUT_SECONDS
    try:
        budget = float(candidate)
    except (TypeError, ValueError):
        return DEFAULT_VERIFY_TIMEOUT_SECONDS
    if not math.isfinite(budget) or budget <= 0:
        return DEFAULT_VERIFY_TIMEOUT_SECONDS
    return budget


def _task_timeout_seconds(task: Task, defaults: Any | None) -> float:
    """Resolve the per-attempt wall-clock budget; ``0``/absent disables."""
    candidate = task.task_timeout_seconds
    if candidate is None:
        candidate = getattr(defaults, "task_timeout_seconds", None)
    if candidate is None:
        return 0.0
    if isinstance(candidate, bool):
        raise ConfigError("task_timeout_seconds must be a number")
    try:
        seconds = float(candidate)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ConfigError("task_timeout_seconds must be a number") from exc
    if not math.isfinite(seconds) or seconds < 0:
        raise ConfigError(
            "task_timeout_seconds must be finite and >= 0 (0 disables)"
        )
    return seconds


_ENDLESS_ROUND_ID_RE = re.compile(r"^endless-\d+$")


def _preserved_endless_round_ids(tasks: Any) -> set[str]:
    """IDs of completed endless rounds that should survive a supervisor restart."""
    preserved: set[str] = set()
    if not isinstance(tasks, list):
        return preserved
    for row in tasks:
        if not isinstance(row, dict):
            continue
        task_id = str(row.get("id") or "")
        if (
            _ENDLESS_ROUND_ID_RE.fullmatch(task_id)
            and row.get("state") == TaskState.DONE.value
        ):
            preserved.add(task_id)
    return preserved


class Supervisor:
    """Drives a Queue through harness, verification, and commit policy."""

    def __init__(
        self,
        queue: Queue,
        store: StateStore,
        ledger: Ledger,
        policy: Policy,
        *,
        registry: Any | None = None,
        providers: ProviderRegistry | None = None,
        profiles: Mapping[str, ModelProfile] | None = None,
        harness_factory: Callable[[Task], HarnessAdapter] | None = None,
        cost_estimator: Callable[[Task, str | None], float | None] | None = None,
        owner: str = "supervisor",
        lease_ttl_s: float = 3600.0,
        poll_interval_s: float = 0.05,
        now_fn: Callable[[], float] | None = None,
        restore: bool = True,
        max_tasks: int | None = None,
        stall_policy: str | None = None,
        stall_windows: int | None = None,
        progress_hooks: Sequence[Callable[[Mapping[str, Any]], Any]] | None = None,
        check_progress_hooks: Sequence[Callable[[Mapping[str, Any]], Any]] | None = None,
        check_progress_hook: Callable[[Mapping[str, Any]], Any] | None = None,
        check_progress: bool | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        monotonic_fn: Callable[[], float] | None = None,
        pid_metadata: Mapping[str, Any] | None = None,
    ) -> None:
        self.queue = queue
        if self.queue.ledger is None:
            self.queue.ledger = ledger
        self.store = store
        self.ledger = ledger
        self.policy = policy
        self.registry = registry
        self.providers = providers
        self.profiles = dict(profiles or {})
        self.harness_factory = harness_factory or _default_harness_factory
        self.cost_estimator = cost_estimator
        self.owner = owner
        self.lease_ttl_s = float(lease_ttl_s)
        self.poll_interval_s = float(poll_interval_s)
        self.now_fn = now_fn or time.time
        self.restore = restore
        self.max_tasks = max_tasks
        self._stall_policy_override = stall_policy
        self._stall_windows_override = stall_windows
        combined_hooks: list[Callable[[Mapping[str, Any]], Any]] = []
        combined_hooks.extend(progress_hooks or ())
        combined_hooks.extend(check_progress_hooks or ())
        if check_progress_hook is not None:
            combined_hooks.append(check_progress_hook)
        self.progress_hooks = tuple(combined_hooks)
        self._check_progress_override = check_progress
        self.sleep_fn = sleep_fn or time.sleep
        self._monotonic_fn = monotonic_fn or time.monotonic
        self._model_indices: dict[str, int] = {}
        self._task_models: dict[str, str] = {}
        self._state_meta: dict[str, Any] = {}
        self._status = "idle"
        self._stop_reason: str | None = None
        self._errors: list[str] = []
        self._stall_end_run_task: str | None = None
        self._endless_summary: dict[str, Any] = {}
        self.pid_metadata = dict(pid_metadata or {})
        self._active_pgid: int | None = None

    # -- helpers ---------------------------------------------------------
    def _now(self) -> float:
        return float(self.now_fn())

    def _ledger(self, kind: str, task_id: str | None = None, **fields: Any) -> dict[str, Any]:
        event = self.ledger.append(kind, task_id=task_id, **fields)
        if kind in {"stall_detected", "cost_stop", "endless_phase_end", "phase_end"}:
            try:
                emit_alert_for_ledger_event(self.store.state_dir, event)
            except Exception:
                pass
        return event

    def _task_state_rows(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for task in self.queue.tasks():
            row = task.to_dict()
            if task.id in self._task_models:
                row["model_used"] = self._task_models[task.id]
            rows.append(row)
        return rows

    def _state_payload(
        self,
        *,
        status: str,
        current_task: str | None,
        running: bool,
        stop_reason: str | None,
    ) -> dict[str, Any]:
        tasks = self.queue.tasks()
        first = tasks[0] if tasks else None
        meta = self._state_meta if isinstance(self._state_meta, dict) else {}
        repo = (
            (first.repo if first and first.repo else None)
            or meta.get("repo")
            or "<your-repo>"
        )
        branch = (
            (first.branch if first and first.branch else None)
            or meta.get("branch")
            or "<branch>"
        )
        events = self.ledger.read_all()
        endless_cfg = getattr(self.registry, "endless", None)
        mode = (
            "endless"
            if endless_cfg is not None and getattr(endless_cfg, "enabled", False)
            else "batch"
        )
        payload: dict[str, Any] = {
            "version": 2,
            "repo": repo,
            "branch": branch,
            "mode": mode,
            "status": status,
            "stop_reason": stop_reason,
            "current_task": current_task,
            "running": running,
            "active_pgid": self._active_pgid,
            "supervisor_pid": os.getpid(),
            "tasks": self._task_state_rows(),
            "providers": provider_statuses(self.providers),
            "profiles": [
                self.profiles[name].to_public_dict()
                for name in sorted(self.profiles)
                if hasattr(self.profiles[name], "to_public_dict")
            ],
            "cost": cost_summary(events),
            "updated_at": _utc_now(),
        }
        if self.queue.stop_after is not None:
            payload["stop_after"] = self.queue.stop_after
        endless = getattr(self.registry, "endless", None)
        if endless is not None:
            payload["endless"] = endless.to_dict()
        if self._endless_summary:
            payload["endless_phase"] = dict(self._endless_summary)
        return payload

    def _save(
        self,
        *,
        status: str | None = None,
        current_task: str | None = None,
        running: bool = False,
        stop_reason: str | None = None,
    ) -> None:
        if status is not None:
            self._status = status
        if stop_reason is not None:
            self._stop_reason = stop_reason
        payload = self._state_payload(
            status=self._status,
            current_task=current_task,
            running=running,
            stop_reason=self._stop_reason,
        )
        self.store.save(payload, preserve_control=True)

    def _stop_signal(self) -> bool:
        return bool(
            self.store.stop_requested()
            or self.policy.stop_requested()
            or self.queue.stop_active
        )

    def _report(
        self,
        outcome: RunOutcome,
        *,
        stop_reason: str | None = None,
        boundary_reached: bool = False,
    ) -> RunReport:
        report = RunReport(
            outcome=outcome,
            stop_reason=stop_reason,
            boundary_reached=boundary_reached,
            errors=tuple(self._errors),
            cost=cost_summary(self.ledger.read_all()),
            endless=dict(self._endless_summary),
        )
        try:
            emit_phase_end_alert(
                self.store.state_dir,
                outcome=outcome.value,
                stop_reason=stop_reason,
                boundary_reached=boundary_reached,
                errors=report.errors,
                cost=report.cost,
            )
        except Exception:
            pass
        return report

    def _progress(self, task_id: str, status: str, **fields: Any) -> None:
        self._ledger("progress", task_id=task_id, status=status, **fields)

    def _resolve_stall_policy(self, task: Task) -> StallPolicy:
        extra = task.extra if isinstance(task.extra, Mapping) else {}
        raw = (
            task.stall_policy
            or extra.get("stall_action")
            or extra.get("stall_policy")
            or self._stall_policy_override
            or self.policy.stall_policy
        )
        return parse_stall_policy(raw)

    def _resolve_stall_windows(self, task: Task) -> int:
        raw = (
            task.stall_windows
            if task.stall_windows is not None
            else self._stall_windows_override
        )
        if raw is None:
            raw = self.policy.stall_windows
        try:
            value = int(raw)
        except (TypeError, ValueError, OverflowError):
            value = 1
        return max(1, value)

    def _finish_stopped(self, reason: str | None = None) -> RunReport:
        stop_reason = (
            reason
            or self.store.stop_reason()
            or "stop requested"
        )
        self.queue.honor_stop(stop_reason)
        self._stop_reason = stop_reason
        is_cost_brake = stop_reason.startswith(
            ("cost_brake", "cost_cap")
        )
        self._save(
            status="cost_stopped" if is_cost_brake else "stopped",
            current_task=None,
            running=False,
            stop_reason=stop_reason,
        )
        outcome = (
            RunOutcome.COST_STOPPED if is_cost_brake else RunOutcome.STOPPED
        )
        return self._report(outcome, stop_reason=stop_reason)

    def _model_chain(self, task: Task) -> tuple[ModelChoice, ...]:
        try:
            return build_model_chain(task.model, task.fallback_model, self.profiles)
        except ConfigError as exc:
            self._errors.append(str(exc))
            return ()

    def _estimate_cost(self, task: Task, model: str | None) -> float | None:
        if self.cost_estimator is not None:
            try:
                return self.cost_estimator(task, model)
            except Exception:
                return None
        try:
            harness = self.harness_factory(task)
        except Exception:
            return None
        estimator = getattr(harness, "estimate_cost", None)
        if estimator is None:
            return None
        try:
            return estimator(task, model)
        except Exception:
            return None

    def _provider_env_names(self) -> tuple[str, ...]:
        names: set[str] = set()
        if self.providers is not None:
            try:
                specs = self.providers.all()
            except Exception:
                specs = []
            for spec in specs:
                api_key_env = getattr(spec, "api_key_env", None)
                if api_key_env:
                    names.add(str(api_key_env))
                headers_env = getattr(spec, "headers_env", None) or {}
                if isinstance(headers_env, Mapping):
                    for value in headers_env.values():
                        if value:
                            names.add(str(value))
        return tuple(sorted(names))

    def _configure_harness_env(self, harness: HarnessAdapter) -> None:
        if not hasattr(harness, "env_allowlist"):
            return
        try:
            if not getattr(harness, "env_allowlist", ()):
                harness.env_allowlist = self._provider_env_names()
        except Exception:
            pass

    def _task_spent_usd(self, task_id: str) -> float:
        total = 0.0
        for event in self.ledger.read_all():
            if event.get("kind") != "cost":
                continue
            if str(event.get("task_id") or "") != task_id:
                continue
            amount = event.get("amount_usd")
            if amount is None or isinstance(amount, bool):
                continue
            try:
                value = float(amount)
            except (TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(value) and value > 0:
                total += value
        return total

    def _record_events(
        self, task_id: str, events: list[HarnessEvent]
    ) -> None:
        for event in events:
            self._ledger(
                "harness_event",
                task_id=task_id,
                event=event.kind,
                message=redact_text(event.message),
                data=event.data,
            )

    def _mark_blocked(self, task_id: str, reason: str) -> Task:
        task = self.queue.get(task_id)
        if task.state in {
            TaskState.CLAIMED,
            TaskState.RUNNING,
            TaskState.VERIFYING,
            TaskState.VERIFIED,
        }:
            self.queue.fail(task_id, reason, retry=False)
        if task.state is TaskState.FAILED:
            self.queue.transition(task_id, TaskState.BLOCKED, reason=reason)
        self._ledger("blocked", task_id=task_id, reason=reason)
        return task

    @staticmethod
    def _safe_activity(harness: HarnessAdapter) -> dict[str, Any]:
        try:
            snapshot = harness.activity_snapshot()
        except Exception:
            return {}
        return snapshot if isinstance(snapshot, dict) else {}

    @staticmethod
    def _safe_pgid(harness: HarnessAdapter) -> int | None:
        try:
            value = harness.process_group_id()
        except Exception:
            return None
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _safe_cost(harness: HarnessAdapter) -> float | None:
        try:
            value = harness.cost()
        except Exception:
            return None
        try:
            return float(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    def _handle_stall(
        self,
        harness: HarnessAdapter,
        task: Task,
        task_id: str,
        policy: StallPolicy,
        observation: Any,
    ) -> HarnessResult | None:
        details = observation.details if isinstance(observation.details, Mapping) else {}
        activity = list(observation.activity)
        self._ledger(
            "stall_detected",
            task_id=task_id,
            policy=policy.value,
            window_s=observation.window_s,
            empty_windows=observation.empty_windows,
            windows_required=details.get("windows_required"),
            total_windows=observation.total_windows,
            task_state=task.state.value,
            last_activity_window_s=observation.window_s,
            activity=activity,
            harness_changed=any(item in {"output", "events", "cpu"} for item in activity),
            repo_changed="workspace" in activity,
            cpu_seconds=details.get("cpu_seconds"),
            pgid=details.get("pgid"),
            last_activity_reason=details.get("last_activity_reason"),
        )
        self._ledger("stall_action", task_id=task_id, policy=policy.value)
        if policy is StallPolicy.WAIT:
            self._ledger(
                "stall_wait",
                task_id=task_id,
                empty_windows=observation.empty_windows,
                window_s=observation.window_s,
            )
            return None
        if policy is StallPolicy.CHECKPOINT_REQUEST:
            delivered = False
            requester = getattr(harness, "request_checkpoint", None)
            if callable(requester):
                try:
                    delivered = bool(requester())
                except Exception:
                    delivered = False
            self._ledger(
                "stall_checkpoint_requested",
                task_id=task_id,
                delivered=delivered,
                empty_windows=observation.empty_windows,
            )
            return None
        pgid = self._safe_pgid(harness)
        try:
            harness.cancel()
        except Exception as exc:
            self._ledger(
                "stall_cancel_error",
                task_id=task_id,
                error=redact_text(str(exc)),
            )
        self._ledger(
            "stall_process_group_stopped",
            task_id=task_id,
            pgid=pgid,
            policy=policy.value,
        )
        message = (
            f"stall: no activity for {observation.empty_windows} x "
            f"{observation.window_s:g}s"
        )
        result = HarnessResult(
            completed=False,
            exit_code=None,
            error=message,
            error_kind="stall",
            cost_usd=self._safe_cost(harness),
        )
        if policy is StallPolicy.END_RUN:
            self._stall_end_run_task = task_id
            self._ledger(
                "stall_end_run",
                task_id=task_id,
                reason=f"stall:{task_id}",
                window_s=observation.window_s,
            )
        else:
            self._ledger(
                "stall_cleared",
                task_id=task_id,
                lease_cleared=True,
                state_cleared=True,
            )
        return result

    def _timeout_result(
        self,
        harness: HarnessAdapter,
        task_id: str,
        timeout_s: float,
    ) -> HarnessResult:
        """Terminate the harness process group and report a ``timeout`` failure.

        SIGTERM is sent to the whole group first; a short grace period is
        allowed before SIGKILL, so orphaned children cannot survive. The
        harness adapter is cancelled afterwards too so its own bookkeeping
        trips even when it exposes no process-group id. Classification comes
        from ``HarnessResult.error_kind="timeout"``.
        """
        pgid = self._safe_pgid(harness)
        self._ledger(
            "timeout_detected",
            task_id=task_id,
            timeout_s=timeout_s,
            pgid=pgid,
            policy="terminate_process_group",
        )
        terminated = False
        if pgid is not None:
            try:
                terminated = terminate_process_group(pgid, grace_s=2.0)
            except Exception:
                terminated = False
        try:
            harness.cancel()
        except Exception as exc:  # pragma: no cover - defensive cleanup
            self._ledger(
                "timeout_cancel_error",
                task_id=task_id,
                error=redact_text(str(exc), limit=300),
            )
        self._ledger(
            "timeout_action",
            task_id=task_id,
            pgid=pgid,
            terminated=terminated,
            grace_s=2.0,
        )
        return HarnessResult(
            completed=False,
            error=f"task timeout after {timeout_s:g}s",
            error_kind="timeout",
            cost_usd=self._safe_cost(harness),
        )

    def _drive_harness(
        self, harness: HarnessAdapter, task_id: str, task: Task, workspace: Path
    ) -> HarnessResult:
        timeout_s = _task_timeout_seconds(
            task, getattr(self.registry, "defaults", None)
        )
        deadline = (
            self._monotonic_fn() + timeout_s if timeout_s > 0 else None
        )
        events = harness.poll_events()
        self._record_events(task_id, events)
        events_total = len(events)
        status = harness.status()
        if status is HarnessStatus.RUNNING:
            policy = self._resolve_stall_policy(task)
            window_s = (
                float(task.stall_seconds)
                if task.stall_seconds is not None and task.stall_seconds > 0
                else None
            )
            detector: StallDetector | None = None
            if window_s is not None:
                detector = StallDetector(
                    window_s,
                    windows=self._resolve_stall_windows(task),
                    clock=self._monotonic_fn,
                )
                snapshot = self._safe_activity(harness)
                detector.observe(
                    pgid=self._safe_pgid(harness),
                    output_count=_safe_int(snapshot.get("output_lines", 0)),
                    event_count=events_total,
                    workspace_fingerprint=workspace_fingerprint(workspace),
                )
            # Keep polling even when poll_interval_s is 0 so a watchdog can
            # still fire; the tiny interval only applies with a deadline.
            interval_s = (
                self.poll_interval_s
                if self.poll_interval_s > 0
                else (0.001 if deadline is not None else 0.0)
            )
            while interval_s > 0 and status is HarnessStatus.RUNNING:
                now_s = self._monotonic_fn()
                if deadline is not None:
                    remaining_s = deadline - now_s
                    if remaining_s <= 0:
                        return self._timeout_result(harness, task_id, timeout_s)
                # Never sleep past the deadline: a large poll interval must not stretch
                # the hard wall-clock budget.
                interval_for_sleep = (
                    min(interval_s, remaining_s)
                    if deadline is not None
                    else interval_s
                )
                if interval_for_sleep <= 0:
                    return self._timeout_result(harness, task_id, timeout_s)
                self.sleep_fn(interval_for_sleep)
                events = harness.poll_events()
                events_total += len(events)
                if events:
                    self._record_events(task_id, events)
                new_status = harness.status()
                if new_status is not status:
                    status = new_status
                if status is not HarnessStatus.RUNNING:
                    break
                if detector is not None:
                    snapshot = self._safe_activity(harness)
                    observation = detector.observe(
                        pgid=self._safe_pgid(harness),
                        output_count=_safe_int(snapshot.get("output_lines", 0)),
                        event_count=events_total,
                        workspace_fingerprint=workspace_fingerprint(workspace),
                    )
                    if observation is not None and observation.stalled:
                        stall_result = self._handle_stall(
                            harness, task, task_id, policy, observation
                        )
                        if stall_result is not None:
                            return stall_result
                        detector.acknowledge()
            events = harness.poll_events()
            if events:
                self._record_events(task_id, events)
        return harness.result()

    # -- task execution --------------------------------------------------
    def _execute_claimed_guarded(
        self, task: Task, chain: tuple[ModelChoice, ...]
    ) -> str:
        try:
            return self._execute_claimed(task, chain)
        except ConfigError as exc:
            message = str(exc) or exc.__class__.__name__
            self._errors.append(message)
            self._ledger(
                "config_error",
                task_id=task.id,
                reason=redact_text(message, limit=400),
            )
            try:
                self._mark_blocked(
                    task.id, f"config_error:{redact_text(message, limit=200)}"
                )
            except Exception:
                pass
            try:
                self._save(status="error", current_task=None, running=False)
            except Exception:
                pass
            raise
        except Exception as exc:  # never crash the supervisor mid-task
            message = str(exc) or exc.__class__.__name__
            self._errors.append(message)
            self._ledger(
                "error", task_id=task.id, reason=redact_text(message, limit=200)
            )
            try:
                self._mark_blocked(
                    task.id,
                    f"unexpected_error:{redact_text(message, limit=200)}",
                )
            except Exception:
                pass
            try:
                self._save(status="running", current_task=None, running=False)
            except Exception:
                pass
            return "blocked"

    def _execute_claimed(
        self, task: Task, chain: tuple[ModelChoice, ...]
    ) -> str:
        workspace = Path(task.repo).expanduser() if task.repo else Path.cwd()
        if not workspace.is_dir():
            self._mark_blocked(task.id, f"repo_missing:{task.repo}")
            self._save(status="running", current_task=None, running=False)
            return "blocked"
        if not chain:
            reason = "no_model_configured"
            self._ledger(
                "failed",
                task_id=task.id,
                attempt=task.attempts,
                reason=reason,
                classification=FailureClass.FAIL_FAST.value,
            )
            self.queue.fail(task.id, reason, retry=False)
            self._save(status="running", current_task=None, running=False)
            return "failed"

        expected_branch: str | None = None
        git_workspace = is_git_workspace(workspace)
        if git_workspace:
            branch_result = ensure_task_branch(
                task, workspace, policy=self.policy
            )
            if not branch_result.ok:
                self._ledger(
                    "branch_refused",
                    task_id=task.id,
                    reason=branch_result.reason,
                    branch=branch_result.branch,
                )
                self._mark_blocked(
                    task.id, f"branch_refused:{branch_result.reason}"
                )
                self._save(status="running", current_task=None, running=False)
                return "blocked"
            expected_branch = branch_result.branch
            self._ledger(
                "branch_created" if branch_result.created else "branch_checked",
                task_id=task.id,
                branch=expected_branch,
            )
        pre_snapshot = pre_task_snapshot(workspace) if git_workspace else {}
        base_head = current_head(workspace)
        model_index = self._model_indices.get(task.id, 0)
        if model_index >= len(chain):
            model_index = 0
        while model_index < len(chain):
            choice = chain[model_index]
            self._task_models[task.id] = choice.model
            self._ledger(
                "start",
                task_id=task.id,
                attempt=task.attempts,
                model=choice.model,
                provider=choice.provider,
                profile=choice.profile,
                source=choice.source,
                repo=task.repo,
                branch=task.branch,
            )
            self._save(status="running", current_task=task.id, running=True)
            self._progress(
                task.id,
                "running",
                attempt=task.attempts,
                model=choice.model,
                harness=task.harness or "default",
            )
            harness: HarnessAdapter | None = None
            result: HarnessResult | None = None
            try:
                harness = self.harness_factory(task)
            except Exception as exc:  # factory errors stay task-local
                message = str(exc) or exc.__class__.__name__
                result = HarnessResult(
                    completed=False,
                    error=message,
                    error_kind=getattr(exc, "error_kind", None),
                )
                self._ledger(
                    "harness_error",
                    task_id=task.id,
                    attempt=task.attempts,
                    model=choice.model,
                    error=redact_text(message),
                )
                harness = None
            if harness is not None:
                self._configure_harness_env(harness)
                try:
                    harness_task = replace(task, model=choice.model)
                    harness.start(harness_task, workspace)
                    self._active_pgid = self._safe_pgid(harness)
                    if self._active_pgid is not None:
                        self._save(
                            status="running", current_task=task.id, running=True
                        )
                    result = self._drive_harness(
                        harness, task.id, task, workspace
                    )
                except ConfigError:
                    self._active_pgid = None
                    raise
                except Exception as exc:  # adapters must not crash the supervisor
                    try:
                        harness.cancel()
                    except Exception:
                        pass
                    message = str(exc) or exc.__class__.__name__
                    result = HarnessResult(
                        completed=False,
                        error=message,
                        error_kind=getattr(exc, "error_kind", None),
                    )
                    self._ledger(
                        "harness_error",
                        task_id=task.id,
                        attempt=task.attempts,
                        model=choice.model,
                        error=redact_text(message),
                    )
                finally:
                    self._active_pgid = None
            if result is None:
                if harness is not None:
                    try:
                        result = harness.result()
                    except Exception as exc:
                        result = HarnessResult(
                            completed=False,
                            error=str(exc) or exc.__class__.__name__,
                        )
                else:
                    result = HarnessResult(
                        completed=False, error="harness_unavailable"
                    )
            if not isinstance(result, HarnessResult):
                self._ledger(
                    "harness_error",
                    task_id=task.id,
                    attempt=task.attempts,
                    model=choice.model,
                    error="harness_invalid_result",
                )
                result = HarnessResult(
                    completed=False,
                    error="harness_invalid_result",
                )
            cost = result.cost_usd
            if cost is None and harness is not None:
                cost = self._safe_cost(harness)
            if cost is not None:
                if isinstance(cost, bool):
                    cost = None
                else:
                    try:
                        cost = float(cost)
                    except (TypeError, ValueError, OverflowError):
                        cost = None
                    else:
                        if not math.isfinite(cost) or cost < 0:
                            cost = None
            usage = (
                dict(result.usage)
                if isinstance(getattr(result, "usage", None), Mapping)
                else {}
            )
            cost_record = CostRecord(
                task_id=task.id,
                amount_usd=cost,
                kind="reported" if cost is not None else "unknown",
                provider=choice.provider,
                model=choice.model,
                input_tokens=_optional_int(usage.get("input_tokens")),
                output_tokens=_optional_int(usage.get("output_tokens")),
                total_tokens=_optional_int(usage.get("total_tokens")),
            )
            spent_before = self._task_spent_usd(task.id)
            self._ledger(
                "cost",
                task_id=task.id,
                attempt=task.attempts,
                model=choice.model,
                provider=choice.provider,
                amount_usd=cost,
                cost_kind="reported" if cost is not None else "unknown",
                input_tokens=cost_record.input_tokens,
                output_tokens=cost_record.output_tokens,
                total_tokens=cost_record.total_tokens,
                cost_record=cost_record.to_dict(),
            )
            if self.policy.max_task_cost_usd is not None and (
                cost is not None or self.policy.require_cost_estimate
            ):
                try:
                    self.policy.check_cost(task.id, cost, spent_usd=spent_before)
                except CostCapExceeded as exc:
                    self._ledger(
                        "cost_blocked",
                        task_id=task.id,
                        estimate_usd=cost,
                        spent_usd=spent_before,
                        reason=str(exc),
                    )
                    self._ledger("cost_stop", task_id=task.id, reason=str(exc))
                    self._mark_blocked(task.id, "cost_cap_exceeded")
                    self._stop_reason = f"cost_cap:{task.id}"
                    self._save(
                        status="cost_stopped",
                        current_task=None,
                        running=False,
                        stop_reason=self._stop_reason,
                    )
                    return "cost_stop"
            if not result.completed:
                message = (
                    result.error
                    or result.summary
                    or f"harness_exit_code:{result.exit_code}"
                )
                classification = classify_failure(
                    message, kind=result.error_kind
                )
                failure_fields = (
                    {"failure_kind": "timeout"}
                    if result.error_kind == "timeout"
                    else {}
                )
                self._ledger(
                    "harness_failed",
                    task_id=task.id,
                    attempt=task.attempts,
                    model=choice.model,
                    error=redact_text(message),
                    classification=classification.value,
                    **failure_fields,
                )
                self._progress(
                    task.id,
                    "failed",
                    stage="harness",
                    reason=redact_text(message, limit=200),
                )
                if (
                    classification is FailureClass.FALLBACK_ELIGIBLE
                    and model_index + 1 < len(chain)
                ):
                    next_choice = chain[model_index + 1]
                    self._ledger(
                        "model_fallback",
                        task_id=task.id,
                        from_model=choice.model,
                        to_model=next_choice.model,
                        reason=redact_text(message),
                        classification=classification.value,
                    )
                    model_index += 1
                    self._model_indices[task.id] = model_index
                    self._save(
                        status="running", current_task=task.id, running=True
                    )
                    continue
                self._ledger(
                    "failed",
                    task_id=task.id,
                    attempt=task.attempts,
                    model=choice.model,
                    reason=redact_text(message),
                    classification=classification.value,
                    **failure_fields,
                )
                retry = classification is not FailureClass.FAIL_FAST
                failed = self.queue.fail(
                    task.id,
                    f"harness_failed:{redact_text(message, limit=200)}",
                    retry=retry,
                )
                if failed.state is TaskState.READY:
                    self._ledger(
                        "retry",
                        task_id=task.id,
                        attempt=task.attempts + 1,
                        reason="harness_failed",
                    )
                    self._model_indices.pop(task.id, None)
                if result.error_kind == "stall":
                    self._ledger(
                        "stall_state_cleared",
                        task_id=task.id,
                        lease_cleared=True,
                        task_state=failed.state.value,
                        last_error=failed.last_error,
                    )
                self._save(status="running", current_task=None, running=False)
                if self._stall_end_run_task == task.id:
                    return "stalled"
                return "blocked" if failed.state is TaskState.BLOCKED else "failed"

            # Harness completed: verification is a separate gate.
            self.queue.begin_verification(task.id)
            self._save(status="running", current_task=task.id, running=True)
            self._progress(
                task.id,
                "verifying",
                attempt=task.attempts,
                model=choice.model,
            )
            needs_verify = (
                self.policy.require_verification and task.verify is not False
            )
            if needs_verify:
                # Verification has its own budget; the stall window is an
                # activity window for the harness and must not time it out.
                verify_timeout = _verify_budget_seconds(
                    task,
                    getattr(self.registry, "defaults", None),
                )
                verify_result = run_verify_commands(
                    task.verify_commands,
                    workspace,
                    timeout_s=verify_timeout,
                    env=minimal_env(),
                )
            else:
                verify_result = VerifyResult(
                    passed=True,
                    skipped=True,
                    reason="verification_disabled",
                )
            self._ledger(
                "verify_result",
                task_id=task.id,
                attempt=task.attempts,
                model=choice.model,
                **verify_result.to_dict(),
            )
            if not verify_result.passed:
                self._progress(
                    task.id,
                    "failed",
                    stage="verify",
                    reason=verify_result.reason,
                )
                self._ledger(
                    "verify_failed",
                    task_id=task.id,
                    attempt=task.attempts,
                    model=choice.model,
                    reason=verify_result.reason,
                    commands=[cmd.to_dict() for cmd in verify_result.commands],
                )
                retry_allowed = task.attempts <= task.retries
                failed = self.queue.fail(
                    task.id,
                    f"verify_failed:{verify_result.reason}",
                    retry=retry_allowed,
                )
                if failed.state is TaskState.READY:
                    self._ledger(
                        "retry",
                        task_id=task.id,
                        attempt=task.attempts + 1,
                        reason="verify_failed",
                    )
                    self._model_indices.pop(task.id, None)
                self._save(status="running", current_task=None, running=False)
                return "blocked" if failed.state is TaskState.BLOCKED else "failed"

            self.queue.mark_verified(task.id)
            self._progress(
                task.id,
                "committing",
                attempt=task.attempts,
                model=choice.model,
            )
            commit_result = commit_verified_work(
                task,
                workspace,
                base_head=base_head,
                policy=self.policy,
                pre_snapshot=pre_snapshot,
                state_dir=self.store.state_dir,
                expected_branch=expected_branch,
            )
            if commit_result.created:
                self._ledger(
                    "commit",
                    task_id=task.id,
                    sha=commit_result.sha,
                    message=commit_result.message,
                )
            else:
                self._ledger(
                    "commit_check", task_id=task.id, **commit_result.to_dict()
                )
            try:
                self.queue.complete(
                    task.id,
                    commit_present=(
                        commit_result.commit_present or not task.commit_required
                    ),
                )
            except MissingCommitError:
                # A missing required commit is a failed attempt, not a
                # terminal VERIFIED state. Route it through the normal
                # failure path so the retry budget applies: the task is
                # retried when attempts remain and blocked with
                # retries_exhausted when they do not. Leaving it VERIFIED
                # would make it invisible to queue-ready, to the retry
                # control, and to stale-lease recovery, so a restart would
                # never settle or retry it.
                failed = self.queue.fail(task.id, "missing_commit", retry=True)
                if failed.state is TaskState.READY:
                    # A budget-backed retry; keep the retry observable in the
                    # ledger the same way verification failures report it.
                    self._ledger(
                        "retry",
                        task_id=task.id,
                        attempt=failed.attempts + 1,
                        reason="missing_commit",
                    )
                self._progress(
                    task.id,
                    "failed",
                    stage="commit",
                    reason="missing_commit",
                )
                self._save(
                    status="running", current_task=None, running=False
                )
                return "missing_commit"
            self._ledger(
                "completed",
                task_id=task.id,
                attempt=task.attempts,
                model=choice.model,
                profile=choice.profile,
                provider=choice.provider,
                commit_sha=commit_result.sha,
                verified=not verify_result.skipped,
            )
            self._progress(
                task.id,
                "done",
                attempt=task.attempts,
                model=choice.model,
                commit_sha=commit_result.sha,
            )
            if commit_result.commit_present:
                push_result = push_if_allowed(
                    task,
                    workspace,
                    policy=self.policy,
                    expected_branch=expected_branch,
                )
                if push_result.attempted:
                    if push_result.pushed:
                        self._ledger(
                            "push",
                            task_id=task.id,
                            branch=expected_branch or task.branch,
                            ok=True,
                        )
                    else:
                        self._ledger(
                            "push_failed",
                            task_id=task.id,
                            branch=expected_branch or task.branch,
                            error=push_result.error,
                        )
                        self._errors.append(
                            f"push_failed:{task.id}:{push_result.error}"
                        )
                        self._model_indices.pop(task.id, None)
                        self._save(
                            status="running",
                            current_task=None,
                            running=False,
                        )
                        return "push_failed"
                elif push_result.denied_reason:
                    self._ledger(
                        "push_skipped",
                        task_id=task.id,
                        branch=expected_branch or task.branch,
                        reason=push_result.denied_reason,
                    )
            self._model_indices.pop(task.id, None)
            self._save(status="running", current_task=None, running=False)
            return "success"
        return "failed"

    # -- endless phase ---------------------------------------------------
    def _resume_endless_round(self) -> int:
        """Return the round number a restarted endless phase should continue with.

        Round IDs are derived from the round number, so a restarted phase must
        continue past completed rounds instead of resetting to 1 and redoing
        finished work (and appending duplicate memory/ledger entries). A round
        is complete once its last attempt has written an ``endless_memory``
        entry; the highest started round without one was still in flight when
        the previous leader exited and is re-run under the same ID.
        """
        starts: dict[int, int] = {}
        memories: dict[int, int] = {}
        sequence = 0
        for event in self.ledger.read_all():
            sequence += 1
            kind = event.get("kind")
            if kind not in {"endless_round_start", "endless_memory"}:
                continue
            try:
                round_number = int(event.get("round"))
            except (TypeError, ValueError):
                continue
            bucket = starts if kind == "endless_round_start" else memories
            bucket[round_number] = sequence
        if not starts:
            return 1
        last = max(starts)
        if last < 1:
            return 1
        # The last entry for the round decides its state: a memory write after
        # the latest start means that attempt settled. A start after the last
        # memory (round killed mid-attempt) is re-run; retries log a start and
        # a memory per attempt, so every settled attempt still ends in memory.
        if memories.get(last, -1) > starts.get(last, -1):
            return last + 1
        return last

    def _run_endless_phase(
        self, *, max_rounds_budget: int | None = None
    ) -> dict[str, Any]:
        endless = getattr(self.registry, "endless", None)
        if endless is None or not getattr(endless, "enabled", False):
            return {"ran": False}
        if not endless.repos:
            self._ledger(
                "endless_phase_start",
                model=endless.model,
                repos=0,
                max_consecutive_failures=endless.max_consecutive_failures,
            )
            self._ledger("endless_phase_end", reason="no_repos", rounds=0)
            self._endless_summary = {
                "ran": True,
                "end_reason": "no_repos",
                "rounds": 0,
                "failures": 0,
            }
            return dict(self._endless_summary)
        if max_rounds_budget is not None and int(max_rounds_budget) <= 0:
            self._ledger(
                "endless_phase_start",
                model=endless.model,
                repos=len(endless.repos),
                max_rounds=0,
            )
            self._ledger(
                "endless_max_rounds_reached",
                max_rounds=0,
                rounds=0,
            )
            self._ledger(
                "endless_phase_end",
                reason="max_rounds",
                rounds=0,
                failures=0,
            )
            self._endless_summary = {
                "ran": True,
                "end_reason": "max_rounds",
                "rounds": 0,
                "failures": 0,
            }
            return dict(self._endless_summary)
        if endless.snapshot_before_start:
            state_payload = self._state_payload(
                status=self._status,
                current_task=None,
                running=False,
                stop_reason=self._stop_reason,
            )
            try:
                snapshot_path = write_state_snapshot(
                    self.store.state_dir,
                    state_payload,
                    endless=endless,
                    queue_tasks=self.queue.snapshot(),
                )
                self._ledger(
                    "endless_snapshot",
                    path=str(snapshot_path),
                    snapshot_before_start=True,
                )
            except OSError as exc:
                self._ledger(
                    "endless_snapshot_error",
                    error=redact_text(str(exc)),
                )
        self._ledger(
            "endless_phase_start",
            model=endless.model,
            repos=len(endless.repos),
            max_consecutive_failures=endless.max_consecutive_failures,
            sleep_seconds=endless.sleep_seconds,
            max_rounds=endless.max_rounds,
            themes=len(endless.themes),
            snapshot_before_start=endless.snapshot_before_start,
            check_progress=endless.check_progress,
        )
        effective_max_rounds = int(endless.max_rounds or 0)
        if max_rounds_budget is not None:
            budget = max(0, int(max_rounds_budget))
            effective_max_rounds = (
                budget
                if effective_max_rounds <= 0
                else min(effective_max_rounds, budget)
            )
        defaults = getattr(self.registry, "defaults", None)
        consecutive_failures = 0
        total_failures = 0
        rounds = 0
        round_number = self._resume_endless_round()
        end_reason: str | None = None
        spec = None
        retry_task: Task | None = None
        while True:
            if self._stop_signal():
                self._ledger("endless_stop_requested", round=round_number)
                self._ledger(
                    "endless_phase_end",
                    reason="stop",
                    rounds=rounds,
                    failures=total_failures,
                )
                self._endless_summary = {
                    "ran": True,
                    "end_reason": "stop",
                    "rounds": rounds,
                    "failures": total_failures,
                    "stopped": True,
                }
                return dict(self._endless_summary)
            if effective_max_rounds and rounds >= effective_max_rounds:
                self._ledger(
                    "endless_max_rounds_reached",
                    max_rounds=effective_max_rounds,
                    rounds=rounds,
                )
                end_reason = "max_rounds"
                break
            is_retry = retry_task is not None
            if is_retry:
                task = retry_task
                retry_task = None
            else:
                spec = resolve_round_spec(
                    endless,
                    round_number=round_number,
                    state_dir=self.store.state_dir,
                    defaults=defaults,
                )
                task = spec.to_task()
                try:
                    self.queue.add_task(task)
                except PolicyError as exc:
                    self._errors.append(str(exc))
                    self._ledger("error", task_id=task.id, reason=str(exc))
                    end_reason = "error"
                    break
                self.queue.refresh_ready()
            workspace = Path(task.repo).expanduser() if task.repo else Path.cwd()
            # Autopilot's own ledger/state/memory must not count as task
            # progress when the state directory lives inside the workspace
            # (e.g. the documented AUTOPILOT_HOME="$PWD/.autopilot-state").
            state_exclude = [
                Path(self.store.state_dir).expanduser().resolve()
            ]
            if not is_retry:
                # Round-start boundary. Retries reuse it so the progress
                # check judges the whole round instead of only the retry
                # attempt's incremental diff.
                before_fingerprint = workspace_fingerprint(
                    workspace, exclude_paths=state_exclude
                )
                before_head = current_head(workspace)
            chain = self._model_chain(task)
            primary_model = chain[0].model if chain else None
            estimate = self._estimate_cost(task, primary_model)
            try:
                claimed = self.queue.claim(
                    task.id,
                    owner=self.owner,
                    policy=self.policy,
                    cost_estimate_usd=estimate,
                    spent_usd=self._task_spent_usd(task.id),
                )
            except CostCapExceeded as exc:
                self._ledger("cost_stop", task_id=task.id, reason=str(exc))
                self._ledger(
                    "endless_phase_end",
                    reason="cost_cap",
                    rounds=rounds,
                    round=round_number,
                )
                self._stop_reason = f"cost_cap:{task.id}"
                self._endless_summary = {
                    "ran": True,
                    "end_reason": "cost_cap",
                    "rounds": rounds,
                    "failures": total_failures,
                    "cost_stop": True,
                }
                self._save(
                    status="cost_stopped",
                    current_task=None,
                    running=False,
                    stop_reason=f"cost_cap:{task.id}",
                )
                return dict(self._endless_summary)
            except StopRequested as exc:
                self._ledger(
                    "endless_phase_end",
                    reason="stop",
                    rounds=rounds,
                    detail=str(exc),
                )
                self._endless_summary = {
                    "ran": True,
                    "end_reason": "stop",
                    "rounds": rounds,
                    "failures": total_failures,
                    "stopped": True,
                }
                return dict(self._endless_summary)
            except PolicyError as exc:
                self._errors.append(str(exc))
                self._ledger("error", task_id=task.id, reason=str(exc))
                end_reason = "error"
                break
            if not is_retry:
                rounds += 1
            now = self._now()
            lease = (
                task.lease_seconds
                if task.lease_seconds is not None
                else self.lease_ttl_s
            )
            claimed.leased_at = now
            claimed.lease_expires_at = now + lease
            self.queue.start(task.id)
            self._save(status="running", current_task=task.id, running=True)
            self._ledger(
                "endless_round_start",
                task_id=task.id,
                round=round_number,
                theme=spec.theme_slug,
                repo=task.repo,
                branch=task.branch,
                model=primary_model,
            )
            self._ledger(
                "endless_theme",
                task_id=task.id,
                round=round_number,
                theme=spec.theme_slug,
                model=primary_model,
            )
            result = self._execute_claimed_guarded(claimed, chain)
            workspace = Path(task.repo).expanduser() if task.repo else Path.cwd()
            after_fingerprint = workspace_fingerprint(
                workspace, exclude_paths=state_exclude
            )
            after_head = current_head(workspace)
            changed = (
                before_fingerprint != after_fingerprint
                or before_head != after_head
            )
            check_enabled = (
                self._check_progress_override
                if self._check_progress_override is not None
                else bool(endless.check_progress)
            )
            progress_ok, progress_details = evaluate_progress_hooks(
                self.progress_hooks,
                {
                    "round": round_number,
                    "task_id": task.id,
                    "task": task,
                    "repo": task.repo,
                    "workspace": workspace,
                    "result": result,
                    "changed": changed,
                    "before_head": before_head,
                    "after_head": after_head,
                    "before_fingerprint": before_fingerprint,
                    "after_fingerprint": after_fingerprint,
                    "consecutive_failures": consecutive_failures,
                },
                enabled=bool(check_enabled),
            )
            check_active = bool(check_enabled) or bool(self.progress_hooks)
            if check_active:
                self._ledger(
                    "endless_progress" if progress_ok else "endless_no_progress",
                    task_id=task.id,
                    round=round_number,
                    progress=progress_ok,
                    details=list(progress_details),
                    changed=changed,
                    head_before=before_head,
                    head_after=after_head,
                )
            if result == "success" and not progress_ok:
                round_failed = True
            else:
                round_failed = result in {
                    "failed",
                    "blocked",
                    "missing_commit",
                    "push_failed",
                    "stalled",
                }
            try:
                memory_path = append_endless_memory(
                    self.store.state_dir,
                    round_number=round_number,
                    task_id=task.id,
                    theme_slug=spec.theme_slug,
                    repo=task.repo or "",
                    branch=task.branch,
                    model=primary_model,
                    result=result,
                    progress=progress_ok if check_active else None,
                    head_before=before_head,
                    head_after=after_head,
                    detail=task.last_error or "",
                )
            except OSError as exc:
                memory_path = None
                self._ledger(
                    "endless_memory_error",
                    task_id=task.id,
                    round=round_number,
                    error=redact_text(str(exc)),
                )
            if memory_path is not None:
                self._ledger(
                    "endless_memory",
                    task_id=task.id,
                    round=round_number,
                    path=str(memory_path),
                    result=result,
                    theme=spec.theme_slug,
                    progress=progress_ok if check_active else None,
                )
            if result == "stalled" or self._stall_end_run_task == task.id:
                self._ledger(
                    "endless_phase_end",
                    reason="stalled",
                    rounds=rounds,
                    round=round_number,
                    task_id=task.id,
                )
                self._endless_summary = {
                    "ran": True,
                    "end_reason": "stalled",
                    "rounds": rounds,
                    "failures": total_failures + 1,
                    "stalled": True,
                    "stalled_task": task.id,
                }
                return dict(self._endless_summary)
            if result == "cost_stop":
                self._ledger(
                    "endless_phase_end",
                    reason="cost_cap",
                    rounds=rounds,
                    round=round_number,
                )
                self._endless_summary = {
                    "ran": True,
                    "end_reason": "cost_cap",
                    "rounds": rounds,
                    "failures": total_failures,
                    "cost_stop": True,
                }
                self._save(
                    status="cost_stopped",
                    current_task=None,
                    running=False,
                )
                return dict(self._endless_summary)
            if result == "stopped":
                self._ledger(
                    "endless_phase_end",
                    reason="stop",
                    rounds=rounds,
                    round=round_number,
                )
                self._endless_summary = {
                    "ran": True,
                    "end_reason": "stop",
                    "rounds": rounds,
                    "failures": total_failures,
                    "stopped": True,
                }
                return dict(self._endless_summary)
            if (
                round_failed
                and claimed.state is TaskState.READY
                and claimed.attempts <= task.retries
            ):
                # Per-round retry: re-run the same task (same theme) before
                # starting the next round instead of silently moving on and
                # leaving the failed round as a READY zombie in the queue.
                self._model_indices.pop(task.id, None)
                retry_task = claimed
                self._save(status="running", current_task=None, running=False)
                continue
            if round_failed:
                total_failures += 1
                consecutive_failures += 1
                self._ledger(
                    "endless_failure",
                    task_id=task.id,
                    round=round_number,
                    result=result,
                    consecutive=consecutive_failures,
                    max_consecutive_failures=endless.max_consecutive_failures,
                    progress=progress_ok,
                )
                if consecutive_failures >= endless.max_consecutive_failures:
                    self._ledger(
                        "endless_aborted",
                        task_id=task.id,
                        round=round_number,
                        max=endless.max_consecutive_failures,
                        consecutive=consecutive_failures,
                        result=result,
                    )
                    end_reason = "max_consecutive_failures"
                    break
            else:
                consecutive_failures = 0
            self._save(status="running", current_task=None, running=False)
            round_number += 1
            if endless.sleep_seconds > 0:
                if effective_max_rounds and rounds >= effective_max_rounds:
                    continue
                self.sleep_fn(endless.sleep_seconds)
        self._ledger(
            "endless_phase_end",
            reason=end_reason or "completed",
            rounds=rounds,
            failures=total_failures,
        )
        self._endless_summary = {
            "ran": True,
            "end_reason": end_reason or "completed",
            "rounds": rounds,
            "failures": total_failures,
        }
        self._save(status="running", current_task=None, running=False)
        return dict(self._endless_summary)

    # -- main loop -------------------------------------------------------
    def run(self) -> RunReport:
        """Acquire the leader lock + pid file, then run the supervisor loop."""
        self.store.ensure_dir()
        self._stall_end_run_task = None
        lock = LeaderLock(self.store.state_dir)
        if not lock.acquire():
            self._ledger("supervisor_duplicate_refused", pid=os.getpid())
            self._errors.append("leader_already_running")
            return RunReport(
                outcome=RunOutcome.ERROR,
                errors=("leader_already_running",),
                cost=cost_summary(self.ledger.read_all()),
            )
        pid_path = self.store.state_dir / PID_FILENAME
        entry: dict[str, Any] = {
            "pid": os.getpid(),
            "pgid": os.getpgrp(),
            "start_ticks": process_start_ticks(os.getpid()),
            "started_at": _utc_now(),
            "state_dir": str(self.store.state_dir),
        }
        entry.update(self.pid_metadata)
        try:
            write_pid_file(pid_path, entry)
            return self._run_inner()
        finally:
            clear_pid_file(pid_path, expected_pid=os.getpid())
            lock.release()

    def _requeue_orphaned_leases(self) -> list[str]:
        """Requeue active tasks left by a previous leader that has exited.

        ``run()`` holds the leader lock while calling this, so a valid,
        unexpired lease in restored state cannot belong to a live supervisor:
        the flock is exclusive and any previous holder is gone. Waiting out
        the lease TTL (default 3600s) after a crash/SIGKILL would stall the
        run with a partial-failure report and zero progress. Mirrors the
        watchdog's stale-lease recovery, which also treats the free flock as
        authoritative. A task that already spent its retry budget is blocked
        with ``retries_exhausted`` instead of being requeued: the crashed
        attempt counts, and no extra paid attempt may start. Returns the ids
        requeued to READY.
        """
        requeued: list[str] = []
        for task in self.queue.tasks():
            if task.state not in ACTIVE_STATES:
                continue
            old = task.state.value
            exhausted = task.attempts > task.retries
            task.state = TaskState.BLOCKED if exhausted else TaskState.READY
            task.lease_owner = None
            task.leased_at = None
            task.lease_expires_at = None
            task.last_error = (
                "retries_exhausted" if exhausted else "stale_lease_recovered"
            )
            if not exhausted:
                requeued.append(task.id)
            self._ledger(
                "stale_lease_recovered",
                task_id=task.id,
                old=old,
                new="blocked" if exhausted else "ready",
                reason="retries_exhausted" if exhausted else "supervisor_dead",
                source=self.owner,
            )
        return requeued

    def _run_inner(self) -> RunReport:
        self.store.ensure_dir()
        if self.restore:
            loaded = self.store.load(
                lease_ttl_s=self.lease_ttl_s, now=self._now()
            )
            if self.store.recovered_from is not None:
                self._ledger(
                    "state_recovered",
                    action="quarantined",
                    path=str(self.store.recovered_from),
                )
            sanitize_report = self.store.last_sanitize_report
            if sanitize_report is not None and sanitize_report.issues:
                self._ledger(
                    "state_sanitized",
                    issues=list(sanitize_report.issues),
                    stale_leases=list(sanitize_report.stale_leases),
                )
            if loaded:
                self._state_meta = loaded
                endless = getattr(self.registry, "endless", None)
                preserve = (
                    _preserved_endless_round_ids(loaded.get("tasks", []))
                    if endless is not None and getattr(endless, "enabled", False)
                    else set()
                )
                self.queue.restore_state(
                    loaded.get("tasks", []), preserve_ids=preserve
                )

        if self._stop_signal():
            return self._finish_stopped()

        # The leader lock is held for the whole run, so active leases in the
        # restored state belong to a leader that has exited; requeue them so
        # a crash does not stall until the lease TTL expires.
        requeued = self._requeue_orphaned_leases()
        self._save(
            status="ready" if requeued else "running",
            current_task=None,
            running=False,
        )
        started = 0
        had_failure = False
        boundary_reached = False
        while True:
            if self._stop_signal():
                return self._finish_stopped()
            self.queue.refresh_ready()
            if self.queue.boundary_reached():
                boundary_reached = True
                reason = f"stop_after:{self.queue.stop_after}"
                self._ledger(
                    "stop_after_reached",
                    task_id=self.queue.stop_after,
                    reason=reason,
                )
                self._ledger("stop", reason=reason, boundary=True)
                self._stop_reason = reason
                self._save(
                    status="stopped_after_boundary",
                    current_task=None,
                    running=False,
                    stop_reason=reason,
                )
                break
            if self.max_tasks is not None and started >= self.max_tasks:
                break
            ready = self.queue.ready_tasks()
            if not ready:
                break
            task = ready[0]
            chain = self._model_chain(task)
            primary_model = chain[0].model if chain else None
            estimate = self._estimate_cost(task, primary_model)
            try:
                claimed = self.queue.claim(
                    task.id,
                    owner=self.owner,
                    policy=self.policy,
                    cost_estimate_usd=estimate,
                    spent_usd=self._task_spent_usd(task.id),
                )
            except CostCapExceeded as exc:
                self._ledger(
                    "cost_stop", task_id=task.id, reason=str(exc)
                )
                self._stop_reason = f"cost_cap:{task.id}"
                self._save(
                    status="cost_stopped",
                    current_task=None,
                    running=False,
                    stop_reason=self._stop_reason,
                )
                return self._report(
                    RunOutcome.COST_STOPPED,
                    stop_reason=self._stop_reason,
                    boundary_reached=boundary_reached,
                )
            except StopRequested as exc:
                return self._finish_stopped(str(exc))
            except PolicyError as exc:
                self._errors.append(str(exc))
                self._ledger("error", task_id=task.id, reason=str(exc))
                return self._report(
                    RunOutcome.ERROR,
                    stop_reason=self._stop_reason,
                    boundary_reached=boundary_reached,
                )
            started += 1
            now = self._now()
            lease = (
                task.lease_seconds
                if task.lease_seconds is not None
                else self.lease_ttl_s
            )
            claimed.leased_at = now
            claimed.lease_expires_at = now + lease
            self.queue.start(task.id)
            self._save(
                status="running", current_task=task.id, running=True
            )
            result = self._execute_claimed_guarded(claimed, chain)
            if result == "cost_stop":
                return self._report(
                    RunOutcome.COST_STOPPED,
                    stop_reason=self._stop_reason,
                    boundary_reached=boundary_reached,
                )
            if result == "stopped":
                return self._finish_stopped()
            if result == "stalled":
                reason = f"stall:{task.id}"
                self._stop_reason = reason
                self._save(
                    status="stalled",
                    current_task=None,
                    running=False,
                    stop_reason=reason,
                )
                return self._report(
                    RunOutcome.STALLED,
                    stop_reason=reason,
                    boundary_reached=boundary_reached,
                )
            # Push failures happen after the commit and leave the task DONE, so
            # they must stay run-level failures. Task failures/retries are
            # judged from the persisted final states instead: a task that
            # failed an attempt and recovered within budget must not keep the
            # whole run partial.
            if result == "push_failed":
                had_failure = True
            self._save(status="running", current_task=None, running=False)

        if not boundary_reached and not self._stop_signal():
            endless_cfg = getattr(self.registry, "endless", None)
            if endless_cfg is not None and getattr(endless_cfg, "enabled", False):
                remaining = None
                if self.max_tasks is not None:
                    remaining = max(0, self.max_tasks - started)
                endless_summary = self._run_endless_phase(
                    max_rounds_budget=remaining
                )
                if endless_summary.get("stopped"):
                    return self._finish_stopped()
                if endless_summary.get("cost_stop"):
                    return self._report(
                        RunOutcome.COST_STOPPED,
                        stop_reason=self._stop_reason,
                        boundary_reached=boundary_reached,
                    )
                if endless_summary.get("stalled"):
                    reason = f"stall:{endless_summary.get('stalled_task')}"
                    self._stop_reason = reason
                    self._save(
                        status="stalled",
                        current_task=None,
                        running=False,
                        stop_reason=reason,
                    )
                    return self._report(
                        RunOutcome.STALLED,
                        stop_reason=reason,
                        boundary_reached=boundary_reached,
                    )
                if endless_summary.get("failures", 0) > 0:
                    had_failure = True
                if endless_summary.get("end_reason") == "error":
                    had_failure = True

        self.queue.refresh_ready()
        failed_states = {TaskState.FAILED, TaskState.BLOCKED, TaskState.VERIFIED}
        any_failure = had_failure or any(
            task.state in failed_states for task in self.queue.tasks()
        )
        all_done = all(
            task.state is TaskState.DONE for task in self.queue.tasks()
        )
        if all_done and not had_failure:
            # A task may have failed an attempt and recovered within its
            # retry budget: the persisted DONE state is the final outcome,
            # not the earlier failure (which made the run sticky partial).
            outcome = RunOutcome.COMPLETED
            final_status = (
                "stopped_after_boundary" if boundary_reached else "completed"
            )
        elif any_failure:
            outcome = RunOutcome.PARTIAL_FAILURE
            final_status = (
                "stopped_after_boundary" if boundary_reached else "partial_failure"
            )
        elif boundary_reached or not self.queue.tasks():
            outcome = RunOutcome.COMPLETED
            final_status = (
                "stopped_after_boundary" if boundary_reached else "completed"
            )
        else:
            outcome = RunOutcome.PARTIAL_FAILURE
            final_status = "partial_failure"
        self._save(
            status=final_status,
            current_task=None,
            running=False,
            stop_reason=self._stop_reason,
        )
        return self._report(
            outcome,
            stop_reason=self._stop_reason,
            boundary_reached=boundary_reached,
        )
