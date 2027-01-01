# SPDX-License-Identifier: Apache-2.0
"""Terminal-first TUI operator view (Textual).

Plan section: 4 (Terminal UI operator view) and section 5 (TUI is a read-only
projection of state/ledger).
Boundary: imports stdlib, ``textual`` (lazily in ``app``), sibling ``tui``
modules, and ``autopilot.core.state`` / ``autopilot.core.ledger`` readers only.
"""

from __future__ import annotations

from .app import build_app, export_snapshots, run_tui
from .keymap import KEYMAP, VIEW_LABELS, VIEW_ORDER, Keymap, View, footer_hints
from .status import StatusLine
from .theme import (
    AUTOPILOT_THEME_NAME,
    AUTOPILOT_VARIABLES,
    HIGH_CONTRAST_PALETTE,
    MONOCHROME_PALETTE,
    PALETTE,
    STATE_COLORS,
    ascii_enabled,
    build_autopilot_theme,
    contrast_ratio,
    event_color,
    high_contrast_enabled,
    monochrome_enabled,
    palette_for,
    state_color,
    status_color,
    style_for_mode,
)
from .views import (
    ASCII_BANNER,
    ASCII_BANNER_MARKUP,
    BANNER,
    BANNER_MARKUP,
    Projection,
    active_task_id,
    activity_text,
    control_availability,
    empty_state,
    event_flash,
    failure_summary,
    item_count,
    load_projection,
    render_detail,
    render_header,
    render_screen,
    render_view,
    state_signature,
    status_explanation,
    task_progress,
)

__all__ = [
    "ASCII_BANNER",
    "ASCII_BANNER_MARKUP",
    "AUTOPILOT_THEME_NAME",
    "AUTOPILOT_VARIABLES",
    "BANNER",
    "BANNER_MARKUP",
    "HIGH_CONTRAST_PALETTE",
    "MONOCHROME_PALETTE",
    "KEYMAP",
    "PALETTE",
    "Projection",
    "STATE_COLORS",
    "StatusLine",
    "VIEW_LABELS",
    "VIEW_ORDER",
    "Keymap",
    "View",
    "active_task_id",
    "activity_text",
    "ascii_enabled",
    "build_app",
    "contrast_ratio",
    "control_availability",
    "empty_state",
    "event_color",
    "event_flash",
    "failure_summary",
    "build_autopilot_theme",
    "export_snapshots",
    "footer_hints",
    "high_contrast_enabled",
    "item_count",
    "load_projection",
    "monochrome_enabled",
    "palette_for",
    "render_detail",
    "render_header",
    "render_screen",
    "render_view",
    "run_tui",
    "state_color",
    "state_signature",
    "status_color",
    "status_explanation",
    "style_for_mode",
    "task_progress",
]
