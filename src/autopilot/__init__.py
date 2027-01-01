# SPDX-License-Identifier: Apache-2.0
"""Autopilot clean-room package root.

Plan section: 5 (Architecture & Modularity) and section 15 (Definition of Done).
Boundary: this package is the new src-layout product tree; it must not import
legacy modules from the repository root. Subpackages follow inward-only
dependencies: core <- providers/harness, core <- supervision, and the TUI reads
state/ledger projections only.
"""

from __future__ import annotations

__version__ = "0.2.0"

__all__ = ["__version__"]
