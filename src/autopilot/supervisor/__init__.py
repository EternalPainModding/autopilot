# SPDX-License-Identifier: Apache-2.0
"""Supervisor package: headless execution loop, verify/commit, fallback rules.

Plan section: 5 (supervisor sits between queue core and harness/provider
layers) and section 4 (batch execution, verify gates, STOP, cost, fallback).
Boundary: may import stdlib, core queue/state/ledger/policy/models/errors,
provider registry/profiles, and harness adapter contract; never TUI or legacy
modules, and never bypasses queue/policy.
"""

from __future__ import annotations

from autopilot.harness.factory import task_harness_factory
from .endless import EndlessRoundSpec, memory_path_for, snapshot_path_for
from .fallback import FailureClass, classify_failure, is_fallback_eligible
from .runner import RunOutcome, RunReport, Supervisor
from .stall import (
    StallDetector,
    StallObservation,
    StallPolicy,
    parse_stall_policy,
)
from .verify import CommandResult, VerifyResult, run_verify_commands

__all__ = [
    "CommandResult",
    "EndlessRoundSpec",
    "FailureClass",
    "RunOutcome",
    "RunReport",
    "StallDetector",
    "StallObservation",
    "StallPolicy",
    "Supervisor",
    "VerifyResult",
    "classify_failure",
    "is_fallback_eligible",
    "memory_path_for",
    "parse_stall_policy",
    "run_verify_commands",
    "snapshot_path_for",
    "task_harness_factory",
]
