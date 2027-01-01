# SPDX-License-Identifier: Apache-2.0
"""Command-line entry points for the new Autopilot program.

Plan section: 10 (Operations: CLI reference) and section 5 (stable CLI surface).
Boundary: orchestrates core and TUI; imports stdlib, YAML config parsing,
core modules, and the TUI entry point only. Never imports legacy modules.
"""
