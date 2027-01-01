# SPDX-License-Identifier: Apache-2.0
"""Supervision layer: health, alerting, watchdog hooks, process helpers.

Plan section: 7 (Autonomy & Supervision) and section 5 (supervision boundary).
Boundary: may import stdlib and core queue/state/policy helpers, never provider
implementations, harness adapters, TUI, or legacy code.
"""
