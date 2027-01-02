# SPDX-License-Identifier: Apache-2.0
"""R14 UX polish tests: terminal responsiveness and accessibility."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_SRC = str(Path(__file__).resolve().parents[1])
if not sys.path or sys.path[0] != _SRC:
    sys.path.insert(0, _SRC)

from autopilot.core.state import StateStore
from autopilot.tui import (
    ASCII_BANNER,
    ASCII_BANNER_MARKUP,
    BANNER,
    BANNER_MARKUP,
    HIGH_CONTRAST_PALETTE,
    KEYMAP,
    MONOCHROME_PALETTE,
    PALETTE,
    VIEW_LABELS,
    VIEW_ORDER,
    View,
    build_autopilot_theme,
    contrast_ratio,
    footer_hints,
    load_projection,
    palette_for,
    render_header,
    render_screen,
    render_view,
    style_for_mode,
)

HAS_TEXTUAL = importlib.util.find_spec("textual") is not None


def _write_events(state_dir: Path, events: list[dict]) -> None:
    (state_dir / "ledger.jsonl").write_text(
        "".join(json.dumps(event) + "\n" for event in events),
        encoding="utf-8",
    )


def _seed_dense(state_dir: Path) -> None:
    StateStore(state_dir).save(
        {
            "repo": "<your-repo>",
            "branch": "experimental",
            "mode": "batch",
            "status": "running",
            "running": True,
            "current_task": "t2",
            "tasks": [
                {
                    "id": "t1",
                    "state": "done",
                    "attempts": 1,
                    "title": "First task with a deliberately long title",
                    "model_used": "provider-a/model-a",
                    "verify": True,
                },
                {
                    "id": "t2",
                    "state": "running",
                    "attempts": 1,
                    "title": "Second task",
                    "model_used": "provider-b/model-b",
                    "last_error": "verify_failed:exit code 1",
                },
                {
                    "id": "t3",
                    "state": "pending",
                    "attempts": 0,
                    "title": "Third task",
                },
            ],
            "providers": [
                {
                    "name": "provider-a",
                    "status": "configured",
                    "base_url": "http://127.0.0.1:9000/v1",
                    "api_key_env": "PROVIDER_A_KEY",
                }
            ],
            "profiles": [
                {
                    "name": "profile-a",
                    "model": "provider-a/model-a",
                    "source": "vendor documentation",
                }
            ],
        }
    )
    _write_events(
        state_dir,
        [
            {
                "ts": "2027-01-01T12:00:00+00:00",
                "kind": "start",
                "task_id": "t1",
                "model": "provider-a/model-a",
            },
            {
                "ts": "2027-01-01T12:00:03+00:00",
                "kind": "cost",
                "task_id": "t1",
                "amount_usd": 0.25,
                "cost_kind": "reported",
            },
            {
                "ts": "2027-01-01T12:00:05+00:00",
                "kind": "verify_result",
                "task_id": "t1",
                "passed": True,
            },
            {
                "ts": "2027-01-01T12:00:06+00:00",
                "kind": "progress",
                "task_id": "t2",
                "status": "running",
            },
        ],
    )


class TuiUxR14ResponsivePlainTests(unittest.TestCase):
    def test_all_views_fit_common_and_extreme_terminal_sizes(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_dense(state_dir)
            projection = load_projection(state_dir, env={})
            for width, height in (
                (200, 50),
                (120, 30),
                (80, 24),
                (60, 20),
                (50, 15),
                (40, 12),
            ):
                for view in VIEW_ORDER:
                    with self.subTest(size=(width, height), view=view):
                        text = render_screen(
                            view,
                            projection,
                            selection=1,
                            width=width,
                            height=height,
                        )
                        lines = text.splitlines()
                        self.assertLessEqual(len(lines), height)
                        for line in lines:
                            self.assertLessEqual(len(line), width, line)
                        self.assertIn(VIEW_LABELS[view], text)

    def test_narrow_layouts_drop_low_priority_columns_without_overflow(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_dense(state_dir)
            projection = load_projection(state_dir, env={})
            wide = render_view(View.QUEUE, projection, width=120)
            medium = render_view(View.QUEUE, projection, width=80)
            narrow = render_view(View.QUEUE, projection, width=50)
            self.assertIn("attempts", wide)
            self.assertNotIn("attempts", medium)
            self.assertIn("model", medium)
            self.assertNotIn("attempts", narrow)
            self.assertNotIn("model", narrow)
            self.assertIn("t1", narrow)
            self.assertIn("title", narrow)
            ledger_wide = render_view(View.LEDGER, projection, width=120)
            ledger_narrow = render_view(View.LEDGER, projection, width=50)
            self.assertIn("summary", ledger_wide)
            self.assertIn("kind", ledger_narrow)
            header_line = next(
                line
                for line in ledger_narrow.splitlines()
                if "kind" in line and "summary" in line
            )
            self.assertNotIn("ts", header_line)
            for text, width in ((medium, 80), (narrow, 50), (ledger_narrow, 50)):
                for line in text.splitlines():
                    self.assertLessEqual(len(line), width, line)

    def test_footer_progressive_disclosure_keeps_essential_keys_and_help(self):
        available = {"move_down", "move_up", "drilldown", "stop", "cost_brake"}
        full = footer_hints(View.QUEUE, available=available)
        for expected in ("1:*Batch/Queue", "Provider Status", "j/down:down", "s:STOP"):
            self.assertIn(expected, full)
        for width in (120, 80, 60, 50, 40, 30):
            with self.subTest(width=width):
                narrow = footer_hints(
                    View.QUEUE, available=available, width=width
                )
                self.assertLessEqual(len(narrow), width)
                self.assertIn("?:help", narrow)
                if width >= 60:
                    self.assertIn("s:STOP", narrow)
                    self.assertIn("j/k:move", narrow)
                if width >= 80:
                    self.assertIn("*Batch/Queue", narrow)
                if width >= 100:
                    self.assertNotIn("Provider Status", narrow)
        # When no action is available, STOP is not advertised.
        idle = footer_hints(View.QUEUE, available=set(), width=60)
        self.assertNotIn("s:STOP", idle)
        self.assertIn("?:help", idle)

    def test_short_terminals_hide_banner_and_clip_gracefully(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_dense(state_dir)
            projection = load_projection(
                state_dir, banner=True, env={}
            )
            tall = render_header(projection, width=80, height=30)
            short = render_header(projection, width=60, height=20)
            self.assertIn(BANNER, tall)
            self.assertNotIn(BANNER, short)
            self.assertTrue(short.startswith("AUTOPILOT"))
            for line in short.splitlines():
                self.assertLessEqual(len(line), 60, line)
            for width, height in ((30, 10), (20, 8)):
                text = render_screen(
                    View.QUEUE,
                    projection,
                    width=width,
                    height=height,
                )
                lines = text.splitlines()
                self.assertLessEqual(len(lines), height)
                self.assertTrue(all(len(line) <= width for line in lines))

    def test_help_and_detail_are_width_wrapped(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_dense(state_dir)
            projection = load_projection(state_dir, env={})
            for width in (80, 60, 40):
                help_text = render_screen(
                    View.QUEUE,
                    projection,
                    help_open=True,
                    width=width,
                    height=40,
                )
                detail_text = render_screen(
                    View.QUEUE,
                    projection,
                    detail_open=True,
                    width=width,
                    height=40,
                )
                for text in (help_text, detail_text):
                    for line in text.splitlines():
                        self.assertLessEqual(len(line), width, line)


class TuiUxR14AccessibilityTests(unittest.TestCase):
    def test_default_and_high_contrast_palettes_meet_wcag_ratios(self):
        foregrounds = (
            "text",
            "text_dim",
            "text_soft",
            "accent",
            "info",
            "success",
            "warning",
            "error",
        )
        for background in ("background", "surface"):
            for key in foregrounds:
                with self.subTest(palette="default", bg=background, fg=key):
                    self.assertGreaterEqual(
                        contrast_ratio(PALETTE[key], PALETTE[background]),
                        4.5,
                    )
        for background in ("background", "surface"):
            for key in (*foregrounds, "accent_deep"):
                with self.subTest(palette="high", bg=background, fg=key):
                    self.assertGreaterEqual(
                        contrast_ratio(
                            HIGH_CONTRAST_PALETTE[key],
                            HIGH_CONTRAST_PALETTE[background],
                        ),
                        7.0,
                    )
        self.assertEqual(
            palette_for(high_contrast=True), HIGH_CONTRAST_PALETTE
        )
        self.assertEqual(palette_for(monochrome=True), MONOCHROME_PALETTE)

    def test_no_color_produces_readable_monochrome_styles(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_dense(state_dir)
            projection = load_projection(
                state_dir, banner=True, env={"NO_COLOR": "1"}
            )
            self.assertTrue(projection.monochrome)
            self.assertFalse(projection.high_contrast)
            screen = render_screen(View.QUEUE, projection, width=80, height=24)
            for expected in ("Batch/Queue", "t1", "running", "STOP"):
                self.assertIn(expected, screen)
            if HAS_TEXTUAL:
                from autopilot.tui.render import (
                    body_renderable,
                    footer_renderable,
                    header_renderable,
                    status_renderable,
                )

                contents = (
                    header_renderable(projection),
                    body_renderable(View.QUEUE, projection),
                    footer_renderable(View.QUEUE, projection),
                    status_renderable("ready", projection),
                )
                for content in contents:
                    for span in content.spans:
                        self.assertNotIn("#", span.style)
                        self.assertNotIn(" on ", span.style)
                    self.assertTrue(content.plain.strip())
                body = body_renderable(View.QUEUE, projection)
                self.assertTrue(
                    any("reverse" in span.style for span in body.spans)
                )

    def test_high_contrast_mode_env_and_config_and_style_remap(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_dense(state_dir)
            env_projection = load_projection(
                state_dir,
                env={"AUTOPILOT_TUI_HIGH_CONTRAST": "1"},
            )
            self.assertTrue(env_projection.high_contrast)
            (state_dir / "supervision.json").write_text(
                json.dumps({"tui": {"high_contrast": True}}),
                encoding="utf-8",
            )
            config_projection = load_projection(state_dir, env={})
            self.assertTrue(config_projection.high_contrast)
            override = load_projection(
                state_dir,
                env={"AUTOPILOT_TUI_HIGH_CONTRAST": "0"},
            )
            self.assertFalse(override.high_contrast)
            self.assertEqual(
                style_for_mode(
                    "bold #d6a055", high_contrast=True
                ),
                "bold #ffcc66",
            )
            if HAS_TEXTUAL:
                from autopilot.tui.render import header_renderable

                theme = build_autopilot_theme(high_contrast=True)
                self.assertEqual(theme.variables["autopilot-bg"], "#000000")
                self.assertEqual(theme.variables["autopilot-accent"], "#ffcc66")
                header = header_renderable(env_projection)
                styles = {span.style for span in header.spans}
                self.assertTrue(any("#ffcc66" in style for style in styles))
                self.assertFalse(any("#d6a055" in style for style in styles))

    def test_monochrome_and_high_contrast_textual_app_boot(self):
        if not HAS_TEXTUAL:
            self.skipTest("textual is not installed")
        from autopilot.tui import build_app

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_dense(state_dir)
            for env, expected_bg in (
                ({"NO_COLOR": "1"}, "#000000"),
                ({"AUTOPILOT_TUI_HIGH_CONTRAST": "1"}, "#000000"),
            ):
                with self.subTest(env=env):
                    with mock.patch.dict(os.environ, env, clear=False):
                        app = build_app(state_dir, refresh_s=0)

                        async def scenario():
                            async with app.run_test(size=(80, 24)) as pilot:
                                await pilot.pause()
                                self.assertEqual(
                                    app.get_css_variables().get("autopilot-bg"),
                                    expected_bg,
                                )
                                self.assertIn("Batch/Queue", app.plain_body_text())

                        asyncio.run(scenario())


class TuiUxR14FontCompatibilityTests(unittest.TestCase):
    def test_ascii_fallback_banner_and_views_are_pure_ascii(self):
        self.assertTrue(any(ord(char) >= 128 for char in BANNER))
        self.assertTrue(all(ord(char) < 128 for char in ASCII_BANNER))
        if HAS_TEXTUAL:
            from textual.content import Content

            markup_plain = Content.from_markup(ASCII_BANNER_MARKUP).plain
            self.assertTrue(all(ord(char) < 128 for char in markup_plain))
            self.assertIn("AUTOPILOT", markup_plain)
            self.assertNotIn("[bold", markup_plain)
            default_plain = Content.from_markup(BANNER_MARKUP).plain
            self.assertIn("AUTOPILOT", default_plain)
            self.assertIn("✦", default_plain)

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_dense(state_dir)
            projection = load_projection(
                state_dir,
                banner=True,
                env={"AUTOPILOT_TUI_ASCII": "1"},
            )
            self.assertTrue(projection.ascii_mode)
            for view in VIEW_ORDER:
                text = render_screen(
                    view, projection, width=80, height=30
                )
                self.assertTrue(
                    all(ord(char) < 128 for char in text),
                    f"non-ASCII glyph in {view.value}",
                )
            queue = render_view(View.QUEUE, projection, width=60)
            self.assertNotIn("─", queue)
            self.assertIn("AUTOPILOT", render_header(projection))

    def test_ascii_mode_env_and_config_switch(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_dense(state_dir)
            (state_dir / "supervision.json").write_text(
                json.dumps({"tui": {"ascii": True}}),
                encoding="utf-8",
            )
            self.assertTrue(load_projection(state_dir, env={}).ascii_mode)
            self.assertFalse(
                load_projection(
                    state_dir, env={"AUTOPILOT_TUI_ASCII": "0"}
                ).ascii_mode
            )

    def test_ascii_translation_remaps_style_spans_for_expanded_glyphs(self):
        if not HAS_TEXTUAL:
            self.skipTest("textual is not installed")
        from textual.content import Content

        from autopilot.tui.render import _translate_ascii

        # "…" expands to "...", so the red span over "a…" covers the
        # expanded 0-4 range and the green span over "bc" starts at 4.
        content = Content("a…bc").stylize("red", 0, 2).stylize("green", 2, 4)
        rebuilt = _translate_ascii(content)
        self.assertEqual(rebuilt.plain, "a...bc")
        styles = {str(span.style): (span.start, span.end) for span in rebuilt.spans}
        self.assertEqual(styles["red"], (0, 4))
        self.assertEqual(styles["green"], (4, 6))

    def test_ascii_mode_table_rules_and_content_spans(self):
        if not HAS_TEXTUAL:
            self.skipTest("textual is not installed")
        from autopilot.tui.render import body_renderable

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_dense(state_dir)
            projection = load_projection(
                state_dir, env={"AUTOPILOT_TUI_ASCII": "1"}
            )
            body = body_renderable(View.QUEUE, projection, width=60)
            self.assertTrue(all(ord(char) < 128 for char in body.plain))
            self.assertIn("---", body.plain)
            self.assertNotIn("─", body.plain)


class TuiUxR14KeyboardAndPerformanceTests(unittest.TestCase):
    def test_keyboard_only_actions_have_bindings_and_no_mouse_only_paths(self):
        if not HAS_TEXTUAL:
            self.skipTest("textual is not installed")
        from autopilot.tui import build_app

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_dense(state_dir)
            app = build_app(state_dir, refresh_s=0)
            bound_actions = {binding.action for binding in app.BINDINGS}
            for expected in (
                "show_view('queue')",
                "cycle_view",
                "cycle_view_reverse",
                "move_down",
                "move_up",
                "drilldown",
                "toggle_help",
                "back",
                "stop",
                "cost_brake",
                "restart_stalled",
                "quit",
            ):
                self.assertIn(expected, bound_actions)
            # Every keymap action resolves through the pure keymap as well.
            for key, action in (
                ("1", "show_view"),
                ("tab", "cycle"),
                ("shift+tab", "cycle"),
                ("j", "move_down"),
                ("k", "move_up"),
                ("enter", "drilldown"),
                ("?", "help"),
                ("escape", "back"),
                ("s", "stop"),
                ("b", "cost_brake"),
                ("r", "restart_stalled"),
                ("q", "quit"),
            ):
                self.assertEqual(KEYMAP.resolve(key, View.QUEUE)[0], action)
            for binding in app.BINDINGS:
                self.assertTrue(str(binding.key).strip())

    def test_ledger_with_over_1000_events_stays_windowed_and_fast(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_dense(state_dir)
            _write_events(
                state_dir,
                [
                    {
                        "ts": f"2027-01-01T12:{index // 60 % 60:02d}:{index % 60:02d}+00:00",
                        "kind": "progress",
                        "task_id": f"t{index % 5}",
                        "status": "running",
                    }
                    for index in range(1200)
                ],
            )
            started = time.perf_counter()
            projection = load_projection(state_dir, env={})
            ledger = render_view(View.LEDGER, projection, width=80)
            queue = render_view(View.QUEUE, projection, width=80)
            screen = render_screen(
                View.LEDGER, projection, width=60, height=20
            )
            elapsed = time.perf_counter() - started
            self.assertEqual(len(projection.events), 1200)
            self.assertIn("showing events 1151-1200 of 1200", ledger)
            self.assertIn("1150 older hidden", ledger)
            self.assertNotIn("row 51/50", ledger)
            # Only the 50-row window is rendered, not all 1200 events.
            self.assertLess(len(ledger.splitlines()), 70)
            self.assertTrue(queue.strip())
            self.assertLessEqual(len(screen.splitlines()), 20)
            self.assertLess(elapsed, 3.0)

    def test_fifty_plus_tasks_scroll_smoothly_in_app(self):
        if not HAS_TEXTUAL:
            self.skipTest("textual is not installed")
        from autopilot.tui import build_app
        from textual.widgets import Static

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save(
                {
                    "repo": "<your-repo>",
                    "branch": "experimental",
                    "mode": "batch",
                    "status": "running",
                    "running": True,
                    "tasks": [
                        {
                            "id": f"t{index:02d}",
                            "state": "pending",
                            "attempts": 0,
                            "title": f"Task {index}",
                        }
                        for index in range(60)
                    ],
                }
            )

            async def scenario():
                app = build_app(state_dir, refresh_s=0)
                async with app.run_test(size=(80, 24)) as pilot:
                    await pilot.pause()
                    started = time.perf_counter()
                    for _ in range(59):
                        app.action_move_down()
                    app._refresh_widgets()
                    await pilot.pause()
                    elapsed = time.perf_counter() - started
                    self.assertEqual(app.selection, 59)
                    self.assertIn("t59", app.plain_body_text())
                    body = app.query_one("#body", Static)
                    self.assertGreater(body.scroll_offset.y, 0)
                    self.assertTrue(body.is_scrollable)
                    self.assertLess(elapsed, 3.0)

            asyncio.run(scenario())

    def test_textual_app_responsive_sizes_no_overlap_or_errors(self):
        if not HAS_TEXTUAL:
            self.skipTest("textual is not installed")
        from autopilot.tui import build_app
        from textual.widgets import Static

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_dense(state_dir)

            async def scenario():
                for width, height in (
                    (200, 50),
                    (120, 30),
                    (80, 24),
                    (60, 20),
                ):
                    with self.subTest(size=(width, height)):
                        app = build_app(state_dir, refresh_s=0)
                        async with app.run_test(size=(width, height)) as pilot:
                            await pilot.pause()
                            self.assertEqual(
                                app._compact, width < 100 or height < 24
                            )
                            self.assertEqual(app._short, height < 24)
                            header = app.query_one("#header", Static)
                            body = app.query_one("#body", Static)
                            status = app.query_one("#status", Static)
                            footer = app.query_one("#footer", Static)
                            self.assertGreater(header.region.height, 0)
                            self.assertGreaterEqual(body.region.height, 3)
                            self.assertGreater(status.region.height, 0)
                            self.assertGreater(footer.region.height, 0)
                            self.assertLessEqual(
                                header.region.bottom, body.region.y
                            )
                            self.assertLessEqual(
                                body.region.bottom, status.region.y
                            )
                            self.assertLessEqual(
                                status.region.bottom, footer.region.y
                            )
                            footer_text = str(footer.content)
                            for line in footer_text.splitlines():
                                self.assertLessEqual(len(line), width, line)
                            for key in "12345":
                                await pilot.press(key)
                                await pilot.pause()
                                self.assertLessEqual(
                                    len(app.plain_footer_text()), width
                                )
                            self.assertLessEqual(
                                len(app.plain_header_text().splitlines()[0]),
                                width,
                            )
                            for line in app.plain_header_text().splitlines():
                                self.assertLessEqual(len(line), width, line)

            asyncio.run(scenario())

    def test_textual_footer_markup_fits_narrow_widths(self):
        if not HAS_TEXTUAL:
            self.skipTest("textual is not installed")
        from textual.content import Content

        available = {"move_down", "move_up", "drilldown", "stop", "cost_brake"}
        for width in (120, 80, 60, 50, 40, 30, 20):
            with self.subTest(width=width):
                markup = KEYMAP.footer_hints_markup(
                    View.QUEUE, available=available, width=width
                )
                plain = Content.from_markup(markup).plain
                for line in plain.splitlines():
                    self.assertLessEqual(len(line), width, line)
                self.assertIn("help", plain)
                self.assertNotIn("[", plain)


if __name__ == "__main__":
    unittest.main()
