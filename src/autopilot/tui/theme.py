# SPDX-License-Identifier: Apache-2.0
"""Autopilot visual palette for the terminal operator view.

Plan section: 4 (terminal-first operator view, restrained branding) and
section 12 (clean-room visual design language).
Boundary: stdlib only; this module is imported by headless snapshot code and
by the Textual app.  :func:`build_autopilot_theme` imports Textual lazily so
the package imports cleanly without optional UI dependencies.
"""

from __future__ import annotations

import os
from typing import Any, Mapping

AUTOPILOT_THEME_NAME = "autopilot"

# Authoritative Autopilot palette (warm zone / patina / amber glow).
PALETTE: dict[str, str] = {
    "background": "#202326",
    "surface": "#303438",
    "border": "#3b4044",
    "text": "#e9e7de",
    "text_dim": "#a3a49b",
    "text_soft": "#bdbcb2",
    "accent": "#d6a055",
    "accent_deep": "#c58a3a",
    "info": "#8ab8b8",
    "info_deep": "#174b50",
    "success": "#a9b287",
    "warning": "#d6a055",
    "error": "#d29a86",
}

# Opt-in high-contrast palette (WCAG AAA for all foreground text on both the
# background and the panel surface).  Enabled via ``AUTOPILOT_TUI_HIGH_CONTRAST``
# or the ``tui.high_contrast`` supervision config key.
HIGH_CONTRAST_PALETTE: dict[str, str] = {
    "background": "#000000",
    "surface": "#101214",
    "border": "#8a9096",
    "text": "#ffffff",
    "text_dim": "#d0d0c8",
    "text_soft": "#e6e6dd",
    "accent": "#ffcc66",
    "accent_deep": "#ffb84d",
    "info": "#9be7e7",
    "info_deep": "#0e3a3f",
    "success": "#b9e08a",
    "warning": "#ffcc66",
    "error": "#ff9e8a",
}

# Grayscale fallback used for NO_COLOR / monochrome terminals.  Renderers also
# strip colour tokens from Content spans and rely on bold/reverse attributes.
MONOCHROME_PALETTE: dict[str, str] = {
    "background": "#000000",
    "surface": "#1a1a1a",
    "border": "#9a9a9a",
    "text": "#ffffff",
    "text_dim": "#cccccc",
    "text_soft": "#e0e0e0",
    "accent": "#ffffff",
    "accent_deep": "#dddddd",
    "info": "#ffffff",
    "info_deep": "#555555",
    "success": "#ffffff",
    "warning": "#ffffff",
    "error": "#ffffff",
}

# Convenient module-level aliases for renderers and tests.
BACKGROUND = PALETTE["background"]
SURFACE = PALETTE["surface"]
BORDER = PALETTE["border"]
TEXT = PALETTE["text"]
TEXT_DIM = PALETTE["text_dim"]
TEXT_SOFT = PALETTE["text_soft"]
ACCENT = PALETTE["accent"]
ACCENT_DEEP = PALETTE["accent_deep"]
INFO = PALETTE["info"]
INFO_DEEP = PALETTE["info_deep"]
SUCCESS = PALETTE["success"]
WARNING = PALETTE["warning"]
ERROR = PALETTE["error"]

# Semantic state mapping.  Warm, low-saturation hues only; errors are
# terracotta rather than an aggressive pure red.
STATE_COLORS: dict[str, str] = {
    "done": SUCCESS,
    "completed": SUCCESS,
    "healthy": SUCCESS,
    "ok": SUCCESS,
    "running": INFO,
    "active": INFO,
    "verifying": INFO,
    "ready": INFO,
    "claimed": INFO,
    "pending": TEXT_DIM,
    "queued": TEXT_DIM,
    "idle": TEXT_DIM,
    "configured": TEXT_SOFT,
    "observed": TEXT_SOFT,
    "warning": WARNING,
    "warn": WARNING,
    "stalled": WARNING,
    "blocked": WARNING,
    "cost_stopped": WARNING,
    "degraded": WARNING,
    "failed": ERROR,
    "error": ERROR,
    "stopped": ERROR,
    "partial_failure": ERROR,
    "stopped_after_boundary": WARNING,
}

# Textual theme variables exposed to TCSS as ``$autopilot-*``.
AUTOPILOT_VARIABLES: dict[str, str] = {
    "autopilot-bg": BACKGROUND,
    "autopilot-surface": SURFACE,
    "autopilot-border": BORDER,
    "autopilot-text": TEXT,
    "autopilot-text-dim": TEXT_DIM,
    "autopilot-text-soft": TEXT_SOFT,
    "autopilot-accent": ACCENT,
    "autopilot-accent-deep": ACCENT_DEEP,
    "autopilot-info": INFO,
    "autopilot-info-deep": INFO_DEEP,
    "autopilot-success": SUCCESS,
    "autopilot-warning": WARNING,
    "autopilot-error": ERROR,
}

_TRUTHY = frozenset({"1", "true", "yes", "on", "y"})
_ATTR_TOKENS = frozenset(
    {
        "bold",
        "b",
        "dim",
        "d",
        "italic",
        "i",
        "underline",
        "u",
        "reverse",
        "r",
        "blink",
        "strike",
        "s",
    }
)
_COLOR_NAMES = frozenset(
    {
        "black",
        "red",
        "green",
        "yellow",
        "blue",
        "magenta",
        "cyan",
        "white",
        "gray",
        "grey",
        "bright_black",
        "bright_red",
        "bright_green",
        "bright_yellow",
        "bright_blue",
        "bright_magenta",
        "bright_cyan",
        "bright_white",
    }
)
_DEFAULT_TO_HIGH_CONTRAST = {
    PALETTE[key]: HIGH_CONTRAST_PALETTE[key]
    for key in PALETTE
    if key in HIGH_CONTRAST_PALETTE
}
_DEFAULT_TO_MONO = {
    PALETTE[key]: MONOCHROME_PALETTE[key]
    for key in PALETTE
    if key in MONOCHROME_PALETTE
}


def _env_source(env: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if env is None else env


def env_flag(
    name: str,
    env: Mapping[str, str] | None = None,
    *,
    default: bool = False,
) -> bool:
    """Read a boolean environment flag; empty means "unset"."""
    raw = str(_env_source(env).get(name, "") or "").strip().lower()
    if not raw:
        return bool(default)
    if raw in {"0", "false", "no", "off", "n"}:
        return False
    return raw in _TRUTHY


def monochrome_enabled(env: Mapping[str, str] | None = None) -> bool:
    """True when NO_COLOR (any non-empty value) or the TUI mono flag is set."""
    source = _env_source(env)
    if str(source.get("NO_COLOR", "") or "").strip():
        return True
    return env_flag("AUTOPILOT_TUI_MONOCHROME", source)


def high_contrast_enabled(
    env: Mapping[str, str] | None = None,
    *,
    configured: bool = False,
) -> bool:
    """High-contrast display mode via env override or config default."""
    source = _env_source(env)
    raw = str(source.get("AUTOPILOT_TUI_HIGH_CONTRAST", "") or "").strip()
    if raw:
        return env_flag("AUTOPILOT_TUI_HIGH_CONTRAST", source)
    return bool(configured)


def ascii_enabled(
    env: Mapping[str, str] | None = None,
    *,
    configured: bool = False,
) -> bool:
    """ASCII-only glyph mode via env override or config default."""
    source = _env_source(env)
    raw = str(source.get("AUTOPILOT_TUI_ASCII", "") or "").strip()
    if raw:
        return env_flag("AUTOPILOT_TUI_ASCII", source)
    return bool(configured)


def palette_for(
    *,
    high_contrast: bool = False,
    monochrome: bool = False,
) -> dict[str, str]:
    """Return the active palette for the requested display mode."""
    if monochrome:
        return dict(MONOCHROME_PALETTE)
    if high_contrast:
        return dict(HIGH_CONTRAST_PALETTE)
    return dict(PALETTE)


def _variables_for(palette: Mapping[str, str]) -> dict[str, str]:
    return {
        "autopilot-bg": palette["background"],
        "autopilot-surface": palette["surface"],
        "autopilot-border": palette["border"],
        "autopilot-text": palette["text"],
        "autopilot-text-dim": palette["text_dim"],
        "autopilot-text-soft": palette["text_soft"],
        "autopilot-accent": palette["accent"],
        "autopilot-accent-deep": palette["accent_deep"],
        "autopilot-info": palette["info"],
        "autopilot-info-deep": palette["info_deep"],
        "autopilot-success": palette["success"],
        "autopilot-warning": palette["warning"],
        "autopilot-error": palette["error"],
    }


def relative_luminance(color: str) -> float:
    """WCAG relative luminance for a ``#rrggbb`` colour."""
    raw = str(color or "").strip().lstrip("#")
    if len(raw) != 6:
        raise ValueError(f"expected #rrggbb colour, got {color!r}")
    channels = [int(raw[index : index + 2], 16) / 255.0 for index in (0, 2, 4)]

    def linear(value: float) -> float:
        if value <= 0.03928:
            return value / 12.92
        return ((value + 0.055) / 1.055) ** 2.4

    red, green, blue = (linear(channel) for channel in channels)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast_ratio(foreground: str, background: str) -> float:
    """WCAG contrast ratio between two ``#rrggbb`` colours."""
    first = relative_luminance(foreground)
    second = relative_luminance(background)
    lighter, darker = max(first, second), min(first, second)
    return (lighter + 0.05) / (darker + 0.05)


def style_for_mode(
    style: str,
    *,
    high_contrast: bool = False,
    monochrome: bool = False,
) -> str:
    """Adapt a Rich/Textual style string for accessibility display modes."""
    text = str(style or "").strip()
    if not text or (not high_contrast and not monochrome):
        return text
    tokens = text.split()
    attrs: list[str] = []
    foreground: str | None = None
    background: str | None = None
    index = 0
    while index < len(tokens):
        token = tokens[index]
        low = token.lower()
        if low == "on" and index + 1 < len(tokens):
            background = tokens[index + 1]
            index += 2
            continue
        if token.startswith("#"):
            if foreground is None:
                foreground = token
            index += 1
            continue
        if low in _COLOR_NAMES:
            index += 1
            continue
        if low in _ATTR_TOKENS:
            attrs.append(token)
        index += 1
    if monochrome:
        result = list(attrs)
        if background is not None and "reverse" not in [a.lower() for a in result]:
            result.append("reverse")
        return " ".join(dict.fromkeys(result))
    mapped_fg = _DEFAULT_TO_HIGH_CONTRAST.get(
        (foreground or "").lower(), foreground
    )
    mapped_bg = _DEFAULT_TO_HIGH_CONTRAST.get(
        (background or "").lower(), background
    )
    parts = list(attrs)
    if mapped_fg:
        parts.append(mapped_fg)
    if mapped_bg:
        parts.extend(["on", mapped_bg])
    return " ".join(parts)


def state_color(state: Any) -> str:
    """Return the semantic palette color for a task/health state."""
    key = str(state or "").strip().lower()
    return STATE_COLORS.get(key, TEXT_SOFT)


def status_color(status: Any) -> str:
    """Return the semantic palette color for a run/supervisor status."""
    key = str(status or "").strip().lower()
    return STATE_COLORS.get(key, TEXT_SOFT)


def event_color(kind: Any, event: Mapping[str, Any] | None = None) -> str:
    """Return the semantic palette color for a ledger event kind.

    Sage = success, amber = warning/expected pause, terracotta = error,
    teal = informational; cost events use the amber brand accent.
    """
    key = str(kind or "").strip().lower()
    data = event or {}
    if key == "verify_result":
        return SUCCESS if data.get("passed") is True else ERROR
    if key == "progress":
        return state_color(data.get("status")) if data.get("status") else INFO
    if key == "task_transition":
        return state_color(data.get("new")) if data.get("new") else INFO
    if key == "cost":
        return ACCENT
    if key in {
        "cost_blocked",
        "cost_stop",
        "stall_detected",
        "stall_action",
        "stall_process_group_stopped",
        "stall_end_run",
        "stall_state_cleared",
        "stall_restart",
        "stop_after_reached",
    }:
        return WARNING
    if key in {
        "verify_failed",
        "harness_failed",
        "push_failed",
        "stop",
        "cost_cap",
    }:
        return ERROR
    if key in {"completed", "commit", "push"}:
        return SUCCESS
    return INFO


def build_autopilot_theme(
    *,
    high_contrast: bool = False,
    monochrome: bool = False,
):
    """Build the Textual ``Theme`` for Autopilot (lazy Textual import)."""
    from textual.theme import Theme

    palette = palette_for(high_contrast=high_contrast, monochrome=monochrome)
    return Theme(
        name=AUTOPILOT_THEME_NAME,
        primary=palette["accent"],
        secondary=palette["info"],
        accent=palette["accent"],
        foreground=palette["text"],
        background=palette["background"],
        surface=palette["surface"],
        panel=palette["surface"],
        success=palette["success"],
        warning=palette["warning"],
        error=palette["error"],
        dark=True,
        variables=_variables_for(palette),
    )


__all__ = [
    "ACCENT",
    "ACCENT_DEEP",
    "BACKGROUND",
    "BORDER",
    "ERROR",
    "HIGH_CONTRAST_PALETTE",
    "INFO",
    "INFO_DEEP",
    "MONOCHROME_PALETTE",
    "PALETTE",
    "STATE_COLORS",
    "AUTOPILOT_THEME_NAME",
    "AUTOPILOT_VARIABLES",
    "SUCCESS",
    "SURFACE",
    "TEXT",
    "TEXT_DIM",
    "TEXT_SOFT",
    "WARNING",
    "ascii_enabled",
    "build_autopilot_theme",
    "contrast_ratio",
    "env_flag",
    "event_color",
    "high_contrast_enabled",
    "monochrome_enabled",
    "palette_for",
    "relative_luminance",
    "state_color",
    "status_color",
    "style_for_mode",
]
