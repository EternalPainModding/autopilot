# SPDX-License-Identifier: Apache-2.0
"""Core exception types shared by adapters and orchestration.

Plan section: 4 (cost guard, STOP, commit policy) and section 5 (interfaces).
Boundary: stdlib only; no provider or harness imports.
"""

from __future__ import annotations


class AutopilotError(Exception):
    """Base error for Autopilot domain failures."""


class ConfigError(AutopilotError):
    """Invalid or incomplete configuration; fail closed."""


class PolicyError(AutopilotError):
    """An action was refused by policy (commit, push, or stop rules)."""


class InvalidTransition(AutopilotError):
    """A queue state transition is not allowed by the state machine."""


class MissingCommitError(PolicyError):
    """Verification passed but a required commit was not present."""


class CostCapExceeded(PolicyError):
    """Estimated or known spend would cross the configured task cap."""

    def __init__(self, message: str, *, task_id: str | None = None) -> None:
        super().__init__(message)
        self.task_id = task_id


class StopRequested(PolicyError):
    """A STOP sentinel or explicit stop request blocks further claims."""
