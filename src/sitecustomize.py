# SPDX-License-Identifier: Apache-2.0
"""Ensure ``PYTHONPATH=src`` resolves ``autopilot`` to this clean-room tree.

Plan section: 5 (clean-room package boundary) and section 12 (clean-room
provenance). Boundary: this shim installs a narrow import hook for the
top-level ``autopilot`` name only when ``src`` is already on ``sys.path``; it
never imports or modifies anything outside this package tree.
"""

from __future__ import annotations

import importlib.machinery
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent
if (_SRC / "autopilot" / "__init__.py").is_file() and str(_SRC) in sys.path:

    class _CleanRoomAutopilotFinder:
        """Resolve the top-level ``autopilot`` package from ``src`` first."""

        @classmethod
        def find_spec(cls, fullname, path=None, target=None):
            if fullname != "autopilot":
                return None
            return importlib.machinery.PathFinder.find_spec(
                fullname, [str(_SRC)], target
            )

    if not any(
        getattr(finder, "__name__", "") == "_CleanRoomAutopilotFinder"
        for finder in sys.meta_path
    ):
        sys.meta_path.insert(0, _CleanRoomAutopilotFinder)
