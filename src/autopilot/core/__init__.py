# SPDX-License-Identifier: Apache-2.0
"""Core domain layer: queue, state, ledger, policy, and typed models.

Plan section: 5 (Architecture & Modularity) and section 4 (Capability Spec).
Boundary: imports standard library and sibling ``autopilot.core`` modules only.
Never imports provider SDKs, harness adapters, Textual, YAML, or legacy code.
"""
