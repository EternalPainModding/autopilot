# SPDX-License-Identifier: Apache-2.0
"""Documented harness adapter interface (plan section 5, WS-10).

Plan section: 4 (Harness abstraction) and section 5 (extension points).
Boundary: stdlib plus ``autopilot.core.models``/``errors`` only; the adapter
reports events, status, cost, result, and diff without touching queue internals
or verification/commit/push policy.

Adapter contract
----------------
Every harness (OpenCode, a test stub, or an extension adapter) implements
``HarnessAdapter``:

* ``start(task, workspace)`` — start the agent for ``task`` inside
  ``workspace``. Implementations may launch a subprocess in its own process
  group (so cancellation is a group kill) or complete synchronously. They must
  not perform verification, commit, or push work.
* ``poll_events()`` — drain progress/error/output events since the last call.
  Event messages must already be redacted and bounded; the supervisor also
  applies ledger redaction before persisting.
* ``status()`` — return ``HarnessStatus`` (idle, running, completed, failed,
  cancelled). Calling it must be cheap and may finalize a finished subprocess.
* ``cost()`` — reported cost in USD, or ``None`` when the harness does not
  expose cost. Cost capture is optional and must never fail a task.
* ``diff()`` — changed workspace paths as a tuple, without bypassing policy.
* ``result()`` — terminal ``HarnessResult`` (or an in-progress placeholder
  with ``completed=False``). ``usage`` carries optional token counts.
* ``cancel()`` — request cancellation. For process-based adapters this stops
  the whole process group. It never bypasses STOP or repository policy.
* ``estimate_cost(task, model)`` — optional pre-claim estimate; ``None`` means
  unknown (conservative cost cap behavior applies).

Optional capability hooks used by supervision and stall detection:

* ``process_group_id()`` — process-group id of the running agent, if any.
* ``activity_snapshot()`` — JSON-friendly activity counters (output lines,
  bytes, reported cost) for stall detection. Stall detection also samples CPU
  time of the process group and workspace changes; no wall-clock task limit is
  implied.
* ``request_checkpoint()`` — best-effort checkpoint request for the
  ``checkpoint_request`` stall policy; returns whether it was delivered.

Configuration placeholders of the form ``{env:VAR}`` are resolved by adapters
from the runner process environment at invocation time (never persisted).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from autopilot.core.models import Task


class HarnessStatus(str, Enum):
    IDLE = "idle"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class HarnessEvent:
    """A progress/error event emitted by a harness adapter."""

    kind: str
    message: str = ""
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class HarnessResult:
    """Terminal outcome exposed to the supervisor (not a success verdict)."""

    completed: bool
    exit_code: int | None = None
    summary: str = ""
    cost_usd: float | None = None
    changed_files: tuple[str, ...] = ()
    error: str | None = None
    error_kind: str | None = None
    usage: dict[str, int] = field(default_factory=dict)


class HarnessAdapter(ABC):
    """Contract for any coding-agent harness (OpenCode, stub, or an extension)."""

    name: str = "unnamed"

    @abstractmethod
    def start(self, task: Task, workspace: Path) -> None:
        """Start the agent for ``task`` inside ``workspace``."""

    @abstractmethod
    def poll_events(self) -> list[HarnessEvent]:
        """Drain progress/error events since the last call."""

    @abstractmethod
    def status(self) -> HarnessStatus:
        """Return current adapter status."""

    @abstractmethod
    def cost(self) -> float | None:
        """Return reported cost in USD, or ``None`` when unknown."""

    @abstractmethod
    def diff(self) -> tuple[str, ...]:
        """Expose changed workspace paths without bypassing policy."""

    @abstractmethod
    def result(self) -> HarnessResult:
        """Return the terminal result (or in-progress placeholder)."""

    @abstractmethod
    def cancel(self) -> None:
        """Request cancellation; never bypasses STOP or policy."""

    def estimate_cost(self, task: Task, model: str | None = None) -> float | None:
        """Optional pre-claim cost estimate in USD; ``None`` means unknown."""
        return None

    def process_group_id(self) -> int | None:
        """Optional process-group id for CPU/stall sampling."""
        return None

    def activity_snapshot(self) -> dict[str, Any]:
        """Optional activity counters for stall detection."""
        return {}

    def request_checkpoint(self) -> bool:
        """Optional checkpoint request hook; returns delivery success."""
        return False
