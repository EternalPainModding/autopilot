# SPDX-License-Identifier: Apache-2.0
"""Core typed models and task-state transition contract.

Plan section: 4 (Capability Specification: batch mode, task registry) and
section 5 (Architecture & Modularity).
Boundary: stdlib and sibling core modules only; no provider or harness SDKs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class TaskState(str, Enum):
    """Lifecycle states for a queued task."""

    PENDING = "pending"
    READY = "ready"
    CLAIMED = "claimed"
    RUNNING = "running"
    VERIFYING = "verifying"
    VERIFIED = "verified"
    FAILED = "failed"
    BLOCKED = "blocked"
    STOPPED = "stopped"
    DONE = "done"


# Explicit state machine: every transition must be listed here.
ALLOWED_TRANSITIONS: dict[TaskState, frozenset[TaskState]] = {
    TaskState.PENDING: frozenset(
        {TaskState.READY, TaskState.BLOCKED, TaskState.STOPPED}
    ),
    TaskState.READY: frozenset(
        {TaskState.CLAIMED, TaskState.BLOCKED, TaskState.STOPPED}
    ),
    TaskState.CLAIMED: frozenset(
        {TaskState.RUNNING, TaskState.READY, TaskState.FAILED, TaskState.STOPPED}
    ),
    TaskState.RUNNING: frozenset(
        {TaskState.VERIFYING, TaskState.FAILED, TaskState.STOPPED}
    ),
    TaskState.VERIFYING: frozenset(
        {TaskState.VERIFIED, TaskState.FAILED, TaskState.STOPPED}
    ),
    TaskState.VERIFIED: frozenset(
        {TaskState.DONE, TaskState.FAILED, TaskState.STOPPED}
    ),
    TaskState.FAILED: frozenset(
        {TaskState.READY, TaskState.BLOCKED, TaskState.STOPPED}
    ),
    TaskState.BLOCKED: frozenset({TaskState.READY, TaskState.STOPPED}),
    TaskState.STOPPED: frozenset({TaskState.READY}),
    TaskState.DONE: frozenset(),
}

TERMINAL_STATES = frozenset({TaskState.DONE})
ACTIVE_STATES = frozenset(
    {TaskState.CLAIMED, TaskState.RUNNING, TaskState.VERIFYING}
)
FAILED_DEP_STATES = frozenset(
    {TaskState.FAILED, TaskState.BLOCKED, TaskState.STOPPED}
)


# Verification has its own budget and must not inherit the stall activity
# window: a small stall window would kill legitimate slow verifications, and
# 0 would leave verification unbounded. This is the per-command default.
DEFAULT_VERIFY_TIMEOUT_SECONDS: float = 3600.0


@dataclass
class Task:
    """A single task entry from ``tasks.yaml`` v2 (plan section 4)."""

    id: str
    title: str = ""
    repo: str | None = None
    branch: str | None = None
    prompt: str = ""
    model: str | None = None
    fallback_model: str | None = None
    deps: tuple[str, ...] = ()
    verify_commands: tuple[str, ...] = ()
    retries: int = 0
    verify: bool | str | None = None
    commit_required: bool = True
    harness: str | None = None
    stop_after: str | None = None
    stall_seconds: float | None = None
    stall_policy: str | None = None
    stall_windows: int | None = None
    task_timeout_seconds: float | None = None
    lease_seconds: float | None = None
    verify_timeout_seconds: float | None = None
    state: TaskState = TaskState.PENDING
    attempts: int = 0
    lease_owner: str | None = None
    leased_at: float | None = None
    lease_expires_at: float | None = None
    last_error: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def fallback_models(self) -> tuple[str, ...]:
        """Ordered fallback chain parsed from comma-separated ``fallback_model``."""
        raw = self.fallback_model or ""
        return tuple(part.strip() for part in raw.split(",") if part.strip())

    @property
    def model_chain(self) -> tuple[str, ...]:
        """Primary model followed by the configured fallback chain, deduplicated."""
        seen: list[str] = []
        for candidate in ((self.model or "").strip(),) + self.fallback_models:
            if candidate and candidate not in seen:
                seen.append(candidate)
        return tuple(seen)

    def to_dict(self) -> dict[str, Any]:
        """Serialize without embedding any secret or runtime object."""
        return {
            "id": self.id,
            "title": self.title,
            "repo": self.repo,
            "branch": self.branch,
            "prompt": self.prompt,
            "model": self.model,
            "fallback_model": self.fallback_model,
            "fallback_models": list(self.fallback_models),
            "deps": list(self.deps),
            "verify_commands": list(self.verify_commands),
            "retries": self.retries,
            "verify": self.verify,
            "commit_required": self.commit_required,
            "harness": self.harness,
            "stop_after": self.stop_after,
            "stall_seconds": self.stall_seconds,
            "stall_policy": self.stall_policy,
            "stall_windows": self.stall_windows,
            "task_timeout_seconds": self.task_timeout_seconds,
            "verify_timeout_seconds": self.verify_timeout_seconds,
            "lease_seconds": self.lease_seconds,
            "state": self.state.value,
            "attempts": self.attempts,
            "lease_owner": self.lease_owner,
            "leased_at": self.leased_at,
            "lease_expires_at": self.lease_expires_at,
            "last_error": self.last_error,
        }


@dataclass(frozen=True)
class CostRecord:
    """Cost evidence attached to a task/attempt (plan section 4 cost guard)."""

    task_id: str
    amount_usd: float | None
    kind: str = "unknown"  # "reported" | "estimate" | "unknown"
    provider: str | None = None
    model: str | None = None
    note: str = ""
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "amount_usd": self.amount_usd,
            "kind": self.kind,
            "provider": self.provider,
            "model": self.model,
            "note": self.note,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.total_tokens,
        }
