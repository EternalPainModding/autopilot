# SPDX-License-Identifier: Apache-2.0
"""Queue core: deterministic ordering, dependencies, retries, claims, STOP.

Plan section: 4 (batch mode, task registry, STOP, recovery) and section 5
(the queue is the product heart and must not call model providers directly).
Boundary: stdlib and sibling core modules only; no provider/harness imports.
"""

from __future__ import annotations

from typing import Any, Iterable

from .errors import (
    CostCapExceeded,
    InvalidTransition,
    MissingCommitError,
    PolicyError,
    StopRequested,
)
from .ledger import Ledger
from .models import (
    ACTIVE_STATES,
    ALLOWED_TRANSITIONS,
    FAILED_DEP_STATES,
    TERMINAL_STATES,
    Task,
    TaskState,
)
from .policy import Policy
from .registry import (
    _parse_endless_verify_timeout,
    _parse_task_timeout_seconds,
    parse_registry_mapping,
)

# A task blocked for one of these reasons is blocked by a dependency only;
# refresh_ready() may re-evaluate it and promote it back to READY once the
# dependency heals. Any other block reason (branch_refused, verify_failed,
# retries_exhausted, ...) belongs to the task itself and stays until an
# explicit retry.
_DEPENDENCY_BLOCK_PREFIXES = ("dependency_failed:", "missing_dependency:")

_KNOWN_FIELDS = frozenset(
    {
        "id",
        "title",
        "repo",
        "branch",
        "prompt",
        "model",
        "fallback_model",
        "deps",
        "verify_commands",
        "retries",
        "verify",
        "commit_required",
        "harness",
        "stop_after",
        "stall_seconds",
        "stall_policy",
        "stall_windows",
        "verify_timeout_seconds",
        "task_timeout_seconds",
        "lease_seconds",
        "lease_ttl_seconds",
    }
)


def _coerce_task(entry: dict[str, Any], defaults: dict[str, Any]) -> Task:
    if not isinstance(entry, dict) or not entry.get("id"):
        raise PolicyError("task entry must be a mapping with a non-empty 'id'")
    merged = {k: v for k, v in defaults.items() if k in _KNOWN_FIELDS}
    merged.update({k: v for k, v in entry.items() if k != "state"})
    extra = {k: v for k, v in entry.items() if k not in _KNOWN_FIELDS and k != "state"}
    deps = merged.get("deps") or ()
    verify_commands = merged.get("verify_commands") or ()
    retries = int(merged.get("retries", 0))
    if retries < 0:
        raise PolicyError(f"task {merged['id']}: retries must be >= 0")
    lease_seconds = merged.get("lease_seconds", merged.get("lease_ttl_seconds"))
    return Task(
        id=str(merged["id"]),
        title=str(merged.get("title") or ""),
        repo=merged.get("repo"),
        branch=merged.get("branch"),
        prompt=str(merged.get("prompt") or ""),
        model=merged.get("model"),
        fallback_model=merged.get("fallback_model"),
        deps=tuple(str(d) for d in deps),
        verify_commands=tuple(str(c) for c in verify_commands),
        retries=retries,
        verify=merged.get("verify"),
        commit_required=bool(merged.get("commit_required", True)),
        harness=merged.get("harness"),
        stop_after=merged.get("stop_after"),
        stall_seconds=(
            float(merged["stall_seconds"])
            if merged.get("stall_seconds") is not None
            else None
        ),
        stall_policy=merged.get("stall_policy"),
        stall_windows=merged.get("stall_windows"),
        lease_seconds=(
            float(lease_seconds) if lease_seconds is not None else None
        ),
        task_timeout_seconds=(
            _parse_task_timeout_seconds(
                merged["task_timeout_seconds"], "task_timeout_seconds"
            )
            if merged.get("task_timeout_seconds") is not None
            else None
        ),
        verify_timeout_seconds=(
            _parse_endless_verify_timeout(
                merged["verify_timeout_seconds"], "verify_timeout_seconds"
            )
            if merged.get("verify_timeout_seconds") is not None
            else None
        ),
        extra=extra,
    )


class Queue:
    """State-machine queue; claims are idempotent via explicit transitions."""

    def __init__(
        self,
        tasks: Iterable[Task] | None = None,
        *,
        ledger: Ledger | None = None,
        stop_after: str | None = None,
    ) -> None:
        self._tasks: dict[str, Task] = {}
        self._order: list[str] = []
        self.ledger = ledger
        self.stop_after = stop_after
        self.stop_active = False
        for task in tasks or ():
            self.add_task(task)

    @classmethod
    def from_registry(cls, data: dict[str, Any], *, ledger: Ledger | None = None) -> "Queue":
        """Build a queue from a parsed ``tasks.yaml`` v2 mapping."""
        try:
            registry = parse_registry_mapping(data)
        except Exception as exc:
            # Preserve the queue-facing policy error contract for R1 callers.
            if isinstance(exc, PolicyError):
                raise
            raise PolicyError(str(exc)) from exc
        return cls(registry.tasks, ledger=ledger, stop_after=registry.stop_after)

    def restore_state(
        self,
        entries: Any,
        *,
        preserve_ids: Iterable[str] = (),
    ) -> None:
        """Apply sanitized persisted task states without replaying transitions.

        Entries whose IDs are not part of the static registry are normally
        ignored (they belong to another config or to an ephemeral endless
        round). Endless round IDs are owned by the endless phase and are
        passed in ``preserve_ids`` so completed rounds survive a supervisor
        restart instead of being silently dropped from the queue/state.
        """
        if isinstance(entries, dict):
            raw_entries = []
            for task_id, value in entries.items():
                if isinstance(value, dict):
                    entry = dict(value)
                    entry.setdefault("id", task_id)
                    raw_entries.append(entry)
        elif isinstance(entries, list):
            raw_entries = entries
        else:
            return
        preserve = set(preserve_ids)
        for entry in raw_entries:
            if not isinstance(entry, dict):
                continue
            task_id = str(entry.get("id") or "")
            task = self._tasks.get(task_id)
            if task is None:
                if task_id not in preserve:
                    # Unknown IDs from another registry/config are not tasks
                    # this process owns; dropping them keeps restore narrow.
                    continue
                # Endless rounds are dynamically created and absent from the
                # static registry; rebuild the owning Task so their history
                # (including completed rounds) is restored.
                task = _coerce_task(entry, {})
                self.add_task(task)
            raw_state = entry.get("state")
            if raw_state is None or raw_state == "":
                raw_state = entry.get("status")
            if raw_state is None:
                continue
            try:
                restored = TaskState(str(raw_state))
            except ValueError:
                continue
            resumed_from_stop = restored is TaskState.STOPPED
            if resumed_from_stop:
                # A cleared STOP lets a previously stopped task resume.
                restored = TaskState.READY
            task.state = restored
            try:
                task.attempts = max(0, int(entry.get("attempts", task.attempts)))
            except (TypeError, ValueError, OverflowError):
                pass
            if resumed_from_stop:
                # A pause is not an error of the task: the stop stamp written
                # when the task was marked stopped must not linger as a
                # failure signal on the resumed (ready) task.
                task.last_error = None
            else:
                last_error = entry.get("last_error", entry.get("reason"))
                if last_error is not None:
                    task.last_error = str(last_error)
            task.lease_owner = entry.get("lease_owner")
            try:
                task.leased_at = (
                    float(entry["leased_at"])
                    if entry.get("leased_at") is not None
                    else None
                )
                task.lease_expires_at = (
                    float(entry["lease_expires_at"])
                    if entry.get("lease_expires_at") is not None
                    else None
                )
            except (TypeError, ValueError, OverflowError):
                task.leased_at = None
                task.lease_expires_at = None
            if task.state not in ACTIVE_STATES:
                task.lease_owner = None
                task.leased_at = None
                task.lease_expires_at = None
        for task in self.tasks():
            if task.state is not TaskState.READY:
                continue
            for dep in task.deps:
                dep_task = self._tasks.get(dep)
                if dep_task is None:
                    task.state = TaskState.BLOCKED
                    task.last_error = f"missing_dependency:{dep}"
                    break
                if dep_task.state in FAILED_DEP_STATES:
                    task.state = TaskState.BLOCKED
                    task.last_error = f"dependency_failed:{dep}"
                    break
                if dep_task.state not in TERMINAL_STATES:
                    task.state = TaskState.PENDING
                    break
        self.refresh_ready()

    # -- registry access -------------------------------------------------
    def add_task(self, task: Task) -> None:
        if not task.id:
            raise PolicyError("task id must be non-empty")
        if task.id in self._tasks:
            raise PolicyError(f"duplicate task id: {task.id}")
        for dep in task.deps:
            if dep == task.id:
                raise PolicyError(f"task {task.id} cannot depend on itself")
        self._tasks[task.id] = task
        self._order.append(task.id)

    def get(self, task_id: str) -> Task:
        try:
            return self._tasks[task_id]
        except KeyError as exc:
            raise PolicyError(f"unknown task: {task_id}") from exc

    def task_ids(self) -> list[str]:
        return list(self._order)

    def tasks(self) -> list[Task]:
        return [self._tasks[task_id] for task_id in self._order]

    def snapshot(self) -> list[dict[str, Any]]:
        return [task.to_dict() for task in self.tasks()]

    # -- ledger events ---------------------------------------------------
    def _record(self, kind: str, task_id: str | None = None, **fields: Any) -> None:
        if self.ledger is not None:
            self.ledger.append(kind, task_id=task_id, **fields)

    # -- transitions -----------------------------------------------------
    def transition(
        self, task_id: str, new_state: TaskState, *, reason: str | None = None
    ) -> Task:
        task = self.get(task_id)
        old_state = task.state
        if new_state not in ALLOWED_TRANSITIONS[old_state]:
            raise InvalidTransition(
                f"task {task_id}: {old_state.value} -> {new_state.value} is not allowed"
            )
        task.state = new_state
        if new_state in {
            TaskState.READY,
            TaskState.DONE,
            TaskState.FAILED,
            TaskState.BLOCKED,
            TaskState.STOPPED,
        }:
            task.lease_owner = None
            task.leased_at = None
            task.lease_expires_at = None
        if new_state is TaskState.READY and reason in (None, "retry"):
            task.last_error = None
        if reason and new_state in {
            TaskState.FAILED,
            TaskState.BLOCKED,
            TaskState.STOPPED,
        }:
            task.last_error = reason
        self._record(
            "task_transition",
            task_id,
            old=old_state.value,
            new=new_state.value,
            reason=reason,
        )
        return task

    def refresh_ready(self) -> list[Task]:
        """Promote pending tasks whose deps are done; block failed deps.

        ``BLOCKED`` is not terminal either: when the dependency a task is
        blocked on reaches a good terminal state, the task becomes ready
        again. That is what lets a targeted retry of one task resume its
        dependency chain (e.g. ``autopilot retry --task t1`` then a rerun)
        without a full retry of everything, and it re-evaluates stale
        blocked states restored from disk. Tasks blocked by their own
        exhausted retry budget stay blocked: only an explicit retry
        (targeted or full) may requeue them past the retry policy.
        """
        promoted: list[Task] = []
        for task_id in self._order:
            task = self._tasks[task_id]
            if task.state is not TaskState.PENDING:
                continue
            blocked_reason: str | None = None
            unmet = False
            for dep in task.deps:
                dep_task = self._tasks.get(dep)
                if dep_task is None:
                    blocked_reason = f"missing_dependency:{dep}"
                    break
                if dep_task.state in FAILED_DEP_STATES:
                    blocked_reason = f"dependency_failed:{dep}"
                    break
                if dep_task.state not in TERMINAL_STATES:
                    unmet = True
            if blocked_reason is not None:
                self.transition(task_id, TaskState.BLOCKED, reason=blocked_reason)
            elif not unmet:
                promoted.append(self.transition(task_id, TaskState.READY))
        # Re-evaluate blocked tasks: only a task whose block reason is a
        # dependency condition can become READY again. A task blocked for its
        # own reason (branch_refused, verify_failed, retries_exhausted, ...)
        # must stay blocked until an explicit retry — otherwise a plain
        # refresh would resurrect it and loop the supervisor forever.
        for task_id in self._order:
            task = self._tasks[task_id]
            if task.state is not TaskState.BLOCKED:
                continue
            if not str(task.last_error or "").startswith(
                _DEPENDENCY_BLOCK_PREFIXES
            ):
                continue
            blocked_reason: str | None = None
            unmet = False
            for dep in task.deps:
                dep_task = self._tasks.get(dep)
                if dep_task is None:
                    blocked_reason = f"missing_dependency:{dep}"
                    break
                if dep_task.state in FAILED_DEP_STATES:
                    blocked_reason = f"dependency_failed:{dep}"
                    break
                if dep_task.state not in TERMINAL_STATES:
                    unmet = True
            if blocked_reason is None and not unmet:
                # Reason None clears last_error on READY (see transition):
                # resuming past a dependency is not an error of the task.
                self.transition(task_id, TaskState.READY)
        # Detect dependency cycles among still-pending tasks and fail closed
        # instead of leaving them pending forever.
        pending = {
            task_id: self._tasks[task_id]
            for task_id in self._order
            if self._tasks[task_id].state is TaskState.PENDING
        }
        remaining = set(pending)
        changed = True
        while changed:
            changed = False
            for task_id in list(remaining):
                task = pending[task_id]
                if all(dep not in remaining for dep in task.deps):
                    remaining.remove(task_id)
                    changed = True
        for task_id in self._order:
            if task_id in remaining:
                self.transition(
                    task_id, TaskState.BLOCKED, reason="dependency_cycle"
                )
        return promoted

    def ready_tasks(self) -> list[Task]:
        return [
            self._tasks[task_id]
            for task_id in self._order
            if self._tasks[task_id].state is TaskState.READY
        ]

    def boundary_reached(self) -> bool:
        if self.stop_after is None:
            return False
        boundary = self._tasks.get(self.stop_after)
        return boundary is not None and boundary.state in {
            TaskState.DONE,
            TaskState.FAILED,
            TaskState.BLOCKED,
            TaskState.STOPPED,
        }

    # -- claims and lifecycle -------------------------------------------
    def claim(
        self,
        task_id: str | None = None,
        *,
        owner: str = "supervisor",
        stop_requested: bool = False,
        policy: Policy | None = None,
        cost_estimate_usd: float | None = None,
        spent_usd: float = 0.0,
    ) -> Task:
        if (
            stop_requested
            or self.stop_active
            or (policy is not None and policy.stop_requested())
        ):
            raise StopRequested("STOP is active; refusing new claim")
        if self.boundary_reached():
            raise StopRequested(f"stop_after boundary reached at {self.stop_after}")
        self.refresh_ready()
        if task_id is None:
            ready = self.ready_tasks()
            if not ready:
                raise PolicyError("no ready tasks to claim")
            task = ready[0]
        else:
            task = self.get(task_id)
            if task.state is not TaskState.READY:
                raise PolicyError(f"task {task.id} is not ready (state={task.state.value})")
        if policy is not None:
            try:
                policy.check_cost(task.id, cost_estimate_usd, spent_usd)
            except CostCapExceeded as exc:
                self._record(
                    "cost_blocked",
                    task.id,
                    estimate_usd=cost_estimate_usd,
                    spent_usd=spent_usd,
                    reason=str(exc),
                )
                raise
        task.attempts += 1
        task.lease_owner = owner
        self.transition(task.id, TaskState.CLAIMED, reason=f"owner={owner}")
        return task

    def start(self, task_id: str) -> Task:
        return self.transition(task_id, TaskState.RUNNING)

    def begin_verification(self, task_id: str) -> Task:
        return self.transition(task_id, TaskState.VERIFYING)

    def mark_verified(self, task_id: str) -> Task:
        return self.transition(task_id, TaskState.VERIFIED)

    def complete(self, task_id: str, *, commit_present: bool = True) -> Task:
        task = self.get(task_id)
        if task.state is not TaskState.VERIFIED:
            raise InvalidTransition(
                f"task {task_id}: complete requires verified state, got {task.state.value}"
            )
        if task.commit_required and not commit_present:
            self._record("missing_commit", task_id)
            raise MissingCommitError(
                f"task {task_id}: verification passed but required commit is missing"
            )
        return self.transition(task_id, TaskState.DONE)

    def fail(self, task_id: str, reason: str, *, retry: bool = True) -> Task:
        task = self.get(task_id)
        if task.state not in {
            TaskState.CLAIMED,
            TaskState.RUNNING,
            TaskState.VERIFYING,
            TaskState.VERIFIED,
        }:
            raise InvalidTransition(
                f"task {task_id}: cannot fail from {task.state.value}"
            )
        self.transition(task_id, TaskState.FAILED, reason=reason)
        if not retry:
            return task
        if task.attempts <= task.retries:
            return self.transition(task_id, TaskState.READY, reason="retry")
        return self.transition(task_id, TaskState.BLOCKED, reason="retries_exhausted")

    def honor_stop(self, reason: str = "stop requested") -> int:
        """Graceful STOP: block new work, leave active tasks running.

        Only *queued* tasks (pending/ready) are marked stopped. Failed,
        blocked, and verified tasks keep their state and ``last_error``:
        a pause must not erase a terminal failure record, and the resume
        path (``restore_state``) turns every stopped task back into a
        ready one, so stopping a non-queued task here would silently
        resurrect it and bypass the retry policy (fail-fast tasks, exhausted
        retries) and the explicit ``autopilot retry`` control path.
        """
        self.stop_active = True
        stopped = 0
        for task_id in self._order:
            task = self._tasks[task_id]
            if task.state not in {TaskState.PENDING, TaskState.READY}:
                continue
            self.transition(task_id, TaskState.STOPPED, reason=reason)
            stopped += 1
        self._record("stop", reason=reason, stopped=stopped)
        return stopped
