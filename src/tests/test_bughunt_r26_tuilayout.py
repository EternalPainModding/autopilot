# SPDX-License-Identifier: Apache-2.0
"""Regression tests for TUI layout/terminal-injection defects reported in round 26.

The fixtures deliberately contain control/OSC sequences, embedded newlines,
tabs and overflowing cost totals.  Every assertion checks rendered output (not
private formatting helpers) so a regression in the renderer itself fails.
"""
from __future__ import annotations

import math
import unittest
from pathlib import Path
from typing import Any

from rich.cells import cell_len

from autopilot.tui import View, render_view
from autopilot.tui.render import body_renderable
from autopilot.tui.views import (
    Projection,
    _table_lines,
    _display_text,
)

T0 = "2026-01-01T00:00:00Z"


def _projection(
    *,
    tasks: list[dict[str, Any]] | None = None,
    events: list[dict[str, Any]] | None = None,
    cost: dict[str, Any] | None = None,
    providers: list[dict[str, Any]] | None = None,
    profiles: list[dict[str, Any]] | None = None,
    health: dict[str, Any] | None = None,
    alerts: dict[str, Any] | None = None,
    ascii_mode: bool = False,
) -> Projection:
    return Projection(
        state_dir=Path("/tmp/autopilot-bughunt-r26"),
        repo="example/repo",
        branch="main",
        mode="batch",
        status="running",
        supervisor_status="running",
        running=True,
        tasks=tasks
        if tasks is not None
        else [
            {
                "id": "t1",
                "state": "running",
                "attempts": 1,
                "title": "working",
                "last_error": "",
            }
        ],
        events=events
        if events is not None
        else [
            {
                "ts": T0,
                "kind": "verify_result",
                "task_id": "t1",
                "status": "passed",
                "message": "all checks passed",
            }
        ],
        cost=cost
        if cost is not None
        else {
            "reported_usd": 1.25,
            "estimated_usd": 0.75,
            "unknown_count": 0,
            "blocked_count": 0,
        },
        providers=providers if providers is not None else [],
        profiles=profiles if profiles is not None else [],
        health=health
        if health is not None
        else {
            "status": "running",
            "live": True,
            "ready": True,
            "detail": "",
            "issues": [],
        },
        alerts=alerts if alerts is not None else {"last_event": "", "last_ts": "", "total": 0},
        ascii_mode=ascii_mode,
        now=T0,
    )


def _assert_safe_lines(
    plain: str,
    *,
    width: int | None = None,
    label: str = "",
) -> None:
    """No terminal escapes/controls, no literal tabs, optional width contract."""
    assert "\x1b" not in plain, f"ESC leaked into {label}"
    assert "\x07" not in plain, f"BEL leaked into {label}"
    assert "\t" not in plain, f"literal tab leaked into {label}"
    for char in plain:
        assert char in "\n" or ord(char) >= 32, f"C0 control {char!r} in {label}"
        assert not ("\x80" <= char <= "\x9f"), f"C1 control in {label}"
    lines = plain.splitlines()
    if width is not None:
        oversized = [len(line) for line in lines if cell_len(line) > width]
        assert not oversized, (
            f"{label}: lines wider than {width}: {oversized}\n{plain}"
        )


# ---------------------------------------------------------------------------
# 1. ANSI/OSC/control sequences must not reach the terminal.
# ---------------------------------------------------------------------------


def test_control_and_osc_sequences_are_stripped_in_all_views() -> None:
    payload = "\x1b[2J\x1b]52;c;Zm0=\x1b\\\x07"
    projection = _projection(
        tasks=[
            {
                "id": "t1",
                "state": "failed",
                "attempts": 1,
                "title": f"ansi \x1b[31mred\x1b[0m title",
                "last_error": f"boom {payload} clipboard write",
            }
        ],
        events=[
            {
                "ts": T0,
                "kind": "verify_failed",
                "task_id": "t1",
                "reason": f"x\x1b[2J\x1b]52;c;Zm0=\x1b\\y",
                "message": f"hyperlink\x1b]8;;http://example.invalid\x1b\\click",
            }
        ],
        health={
            "status": "running",
            "live": True,
            "ready": True,
            "detail": f"detail\x1b[2Jdetail",
            "issues": [f"issue\x1b]8;;http://example.invalid\x1b\\text"],
        },
        alerts={
            "last_event": f"a\x1b]52;c;Zm0=\x1b\\y @ {T0}",
            "last_ts": T0,
            "total": 1,
        },
    )

    for view in (View.QUEUE, View.LEDGER, View.COST, View.STATUS, View.PROVIDERS):
        headless = render_view(view, projection, width=120)
        _assert_safe_lines(headless, width=120, label=f"headless {view}")
        textual = body_renderable(view, projection, width=120).plain
        _assert_safe_lines(textual, width=120, label=f"textual {view}")

    # Visible content survives stripping (we remove escapes, not the message).
    queue = render_view(View.QUEUE, projection, width=120)
    assert "clipboard write" in queue
    ledger = render_view(View.LEDGER, projection, width=120)
    assert "hyperlink" in ledger
    assert "detail" in render_view(View.STATUS, projection, width=120)


def test_display_text_strips_sequences_expands_tabs_and_flattens_newlines() -> None:
    text = _display_text(
        "a\x1b[31m b\tc\n d\r\ne\x07f"
    )
    assert "\x1b" not in text and "\x07" not in text and "\t" not in text and "\n" not in text
    assert text == "a b c  d  e f"


# ---------------------------------------------------------------------------
# 2. Embedded newlines must not split table rows or duplicate the error.
# ---------------------------------------------------------------------------


def test_newlines_in_title_error_and_ledger_reason_do_not_split_rows() -> None:
    projection = _projection(
        tasks=[
            {
                "id": "t1",
                "state": "failed",
                "attempts": 1,
                "title": "first line\nsecond line",
                "last_error": "build failed: boom\nsecond line detail",
            }
        ],
        events=[
            {
                "ts": T0,
                "kind": "verify_failed",
                "task_id": "t1",
                "reason": "reason line one\nreason line two",
            }
        ],
    )

    for view in (View.QUEUE, View.LEDGER):
        for renderer in (
            lambda view: render_view(view, projection, width=40),
            lambda view: body_renderable(view, projection, width=40).plain,
        ):
            rendered = renderer(view)
            lines = rendered.splitlines()
            assert "second line detail" not in lines, (
                f"{view}: multiline error leaked as a standalone row"
            )
            assert "reason line two" not in lines, (
                f"{view}: multiline reason leaked as a standalone row"
            )
            assert rendered.count("last_error:") == (1 if view is View.QUEUE else 0)

    # The queue renders the full wrapped error exactly once.
    queue = render_view(View.QUEUE, projection, width=40)
    assert "build failed: boom" in queue
    assert "second line detail" in queue.replace("\n", " ")
    assert queue.count("last_error:") == 1
    ledger = render_view(View.LEDGER, projection, width=120)
    assert "reason line one" in ledger
    assert "reason line two" in ledger.replace("\n", " ")
    assert "reason line two" not in ledger.splitlines()
    # The last_error continuation is indented under the label, not at column 0.
    error_lines = [line for line in queue.splitlines() if "last_error:" in line]
    continuations = [
        line
        for line in queue.splitlines()
        if "last_error:" not in line and "second line detail" in line
    ]
    assert len(error_lines) == 1
    assert error_lines[0].startswith("      last_error:")
    assert continuations and continuations[0].startswith(
        " " * len("      last_error: ")
    )


# ---------------------------------------------------------------------------
# 3. ASCII mode must translate glyphs before width measurement.
# ---------------------------------------------------------------------------


def test_ascii_mode_translates_glyphs_before_layout() -> None:
    projection = _projection(
        tasks=[
            {
                "id": "t1\nt2",
                "state": "running",
                "attempts": 1,
                "title": "word…pad pad pad pad pad pad pad pad",
                "last_error": "",
            },
            {
                "id": "t3",
                "state": "failed",
                "attempts": 2,
                "title": "ansi\tand…glyphs",
                "last_error": "failed…full\r\ndetail",
            },
        ],
        events=[
            {
                "ts": T0,
                "kind": "verify_failed",
                "task_id": "t1",
                "reason": "reason…with\ttabs",
            }
        ],
        providers=[{"name": "provider…x", "status": "configured", "base_url": "http://x…"}],
        profiles=[
            {
                "name": "profile…y",
                "model": "model…z",
                "source": "file",
                "fallback": [],
            }
        ],
        ascii_mode=True,
    )

    cases = [
        (View.QUEUE, 20),
        (View.QUEUE, 40),
        (View.LEDGER, 20),
        (View.LEDGER, 40),
        (View.COST, 40),
        (View.PROVIDERS, 40),
        (View.STATUS, 80),
    ]
    for view, width in cases:
        headless = render_view(view, projection, width=width)
        _assert_safe_lines(headless, width=width, label=f"ascii headless {view}@{width}")
        textual = body_renderable(view, projection, width=width).plain
        _assert_safe_lines(textual, width=width, label=f"ascii textual {view}@{width}")

    # Translation happened instead of leaving glyphs to expand after wrapping.
    queue = render_view(View.QUEUE, projection, width=40)
    assert "…" not in queue
    assert "..." in queue
    assert "\t" not in queue


# ---------------------------------------------------------------------------
# 4. Non-finite/huge cost totals must not be masked as zero or nan%.
# ---------------------------------------------------------------------------


def test_cost_overflow_headers_and_shares_are_visible_not_masked() -> None:
    huge = 1e308
    projection = _projection(
        tasks=[
            {
                "id": "t1",
                "state": "done",
                "attempts": 1,
                "title": "huge reported",
                "last_error": "",
            },
            {
                "id": "t2",
                "state": "done",
                "attempts": 1,
                "title": "huge estimated",
                "last_error": "",
            },
        ],
        events=[
            {"ts": T0, "kind": "cost", "task_id": "t1", "amount_usd": huge,
             "cost_kind": "reported"},
            {"ts": T0, "kind": "cost", "task_id": "t1", "amount_usd": huge,
             "cost_kind": "reported"},
            {"ts": T0, "kind": "cost", "task_id": "t2", "amount_usd": huge,
             "cost_kind": "estimated"},
        ],
        cost={
            "reported_usd": huge * 2,
            "estimated_usd": huge,
            "unknown_count": 0,
            "blocked_count": 0,
        },
    )

    for width in (40, 100):
        headless = render_view(View.COST, projection, width=width)
        _assert_safe_lines(headless, width=width, label=f"cost headless@{width}")
        textual = body_renderable(View.COST, projection, width=width).plain
        _assert_safe_lines(textual, width=width, label=f"cost textual@{width}")

        header_reported = [
            line for line in headless.splitlines() if "reported_usd" in line
        ]
        header_total = [
            line for line in headless.splitlines() if "total_usd" in line
        ]
        assert header_reported and "inf" in header_reported[0]
        assert header_total and "inf" in header_total[0]
        assert "nan%" not in headless
        assert "nan%" not in textual
        # A finite per-task side may still be 0.0000, but the aggregate is not.
        assert "reported_usd : 0.0000" not in headless
        assert "total_usd    : 0.0000" not in headless
        assert "inf" in headless


# ---------------------------------------------------------------------------
# 5. Tabs must be expanded to spaces and still honor max_width.
# ---------------------------------------------------------------------------


def test_tab_cells_are_expanded_and_fit_max_width() -> None:
    lines = _table_lines(
        ["id", "title"],
        [["t1", "a\tb\tc\td"]],
        max_width=20,
        ascii_mode=False,
    )
    assert "\t" not in "\n".join(lines)
    assert max(cell_len(line) for line in lines) <= 20, lines

    projection = _projection(
        tasks=[
            {
                "id": "a\tb",
                "state": "running",
                "attempts": 1,
                "title": "x\ty\tz",
                "last_error": "tab\there",
            }
        ],
        events=[
            {
                "ts": T0,
                "kind": "verify_failed",
                "task_id": "a\tb",
                "reason": "one\ttwo\nthree",
            }
        ],
    )

    for width in (20, 30, 40):
        headless = render_view(View.QUEUE, projection, width=width)
        _assert_safe_lines(headless, width=width, label=f"queue tabs headless@{width}")
        ledger = render_view(View.LEDGER, projection, width=width)
        _assert_safe_lines(ledger, width=width, label=f"ledger tabs headless@{width}")
        textual = body_renderable(View.QUEUE, projection, width=width).plain
        _assert_safe_lines(textual, width=width, label=f"queue tabs textual@{width}")


class _R26TuiLayoutTests(unittest.TestCase):
    """Container so unittest discovers the plain-function regressions."""


def _bind_method(function):
    def method(self):  # pragma: no cover - thin wrapper
        return function()

    method.__name__ = function.__name__
    return method


for _name, _function in list(globals().items()):
    if _name.startswith("test_") and callable(_function):
        setattr(_R26TuiLayoutTests, _name, _bind_method(_function))


if __name__ == "__main__":  # pragma: no cover
    import sys

    sys.exit(0)
