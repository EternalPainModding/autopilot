# SPDX-License-Identifier: Apache-2.0
"""Harness layer: adapter contract, real OpenCode adapter, and test stub.

Plan section: 4 (Harness abstraction) and section 5 (extension points).
Boundary: may import stdlib, ``autopilot.core.models``/``errors``, and sibling
harness modules only; never queue internals, providers, TUI, or legacy code.
"""

from __future__ import annotations

from .adapter import (
    HarnessAdapter,
    HarnessEvent,
    HarnessResult,
    HarnessStatus,
)
from .factory import create_harness, task_harness_factory
from .opencode import (
    OpenCodeHarness,
    OpenCodeProcessHarness,
    OpenCodeSubprocessHarness,
    RealOpenCodeHarness,
)

__all__ = [
    "HarnessAdapter",
    "HarnessEvent",
    "HarnessResult",
    "HarnessStatus",
    "OpenCodeHarness",
    "OpenCodeProcessHarness",
    "OpenCodeSubprocessHarness",
    "RealOpenCodeHarness",
    "create_harness",
    "task_harness_factory",
]
