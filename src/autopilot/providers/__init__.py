# SPDX-License-Identifier: Apache-2.0
"""Provider layer: registry and model profiles with environment-only secrets.

Plan section: 6 (BYOK & Provider Ecosystem) and section 5 (boundaries).
Boundary: may import stdlib, ``autopilot.core.models``/``errors``, and sibling
provider modules only; never queue internals, harness, TUI, or legacy code.
"""
