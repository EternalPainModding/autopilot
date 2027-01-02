# SPDX-License-Identifier: Apache-2.0
"""R15 UX polish tests: final consistency, banner, empty/error states, help."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = str(Path(__file__).resolve().parents[1])
if not sys.path or sys.path[0] != _SRC:
    sys.path.insert(0, _SRC)

from autopilot.core.state import StateStore
from autopilot.tui import (
    ASCII_BANNER,
    ASCII_BANNER_MARKUP,
    BANNER,
    BANNER_MARKUP,
    KEYMAP,
    PALETTE,
    VIEW_LABELS,
    VIEW_ORDER,
    View,
    empty_state,
    event_color,
    failure_summary,
    footer_hints,
    load_projection,
    render_detail,
    render_header,
    render_screen,
    render_view,
    state_color,
    status_color,
    status_explanation,
)
from autopilot.tui import (
    ASCII_BANNER,
    ASCII_BANNER_MARKUP,
    BANNER,
    BANNER_MARKUP,
    KEYMAP,
    PALETTE,
    VIEW_LABELS,
    VIEW_ORDER,
    View,
    empty_state,
    event_color,
    failure_summary,
    footer_hints,
    load_projection,
    render_detail,
    render_header,
    render_screen,
    render_view,
    state_color,
    status_color,
    status_explanation,
)
from autopilot.tui.views import (
    EMPTY_DETAIL_TEXT,
    _display_width,
    _table_lines,
    _truncate,
    _wrap_line,
    _wrap_tokens,
    control_availability,
)


def _seed_dense_with_long_title(state_dir: Path) -> None:
    _seed_dense(state_dir)
    state_path = state_dir / "state.json"
    payload = json.loads(state_path.read_text(encoding="utf-8"))
    payload["tasks"][1]["title"] = "Long " + "work " * 24
    state_path.write_text(json.dumps(payload), encoding="utf-8")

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
                    "title": "First task",
                    "model_used": "provider-a/model-a",
                    "verify": True,
                },
                {
                    "id": "t2",
                    "state": "running",
                    "attempts": 1,
                    "title": "Second task",
                    "model_used": "provider-a/model-a",
                },
                {
                    "id": "t3",
                    "state": "blocked",
                    "attempts": 2,
                    "title": "Third task",
                    "last_error": "verify_failed:exit 1",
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
            },
            {
                "ts": "2027-01-01T12:00:01+00:00",
                "kind": "verify_result",
                "task_id": "t1",
                "passed": True,
            },
            {
                "ts": "2027-01-01T12:00:02+00:00",
                "kind": "cost",
                "task_id": "t1",
                "amount_usd": 0.25,
                "cost_kind": "reported",
            },
            {
                "ts": "2027-01-01T12:00:03+00:00",
                "kind": "completed",
                "task_id": "t1",
            },
            {
                "ts": "2027-01-01T12:00:04+00:00",
                "kind": "verify_failed",
                "task_id": "t3",
                "reason": "exit 1",
            },
        ],
    )


class TuiUxR15ConsistencyTests(unittest.TestCase):
    def test_all_views_share_title_spacing_header_and_footer(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_dense(state_dir)
            projection = load_projection(state_dir, env={})
            for index, view in enumerate(VIEW_ORDER, start=1):
                with self.subTest(view=view):
                    body = render_view(view, projection, width=120)
                    lines = body.splitlines()
                    self.assertEqual(lines[0], f"◆ [{index}] {VIEW_LABELS[view]}")
                    self.assertEqual(lines[1], "")
                    screen = render_screen(
                        view,
                        projection,
                        status_message="ready",
                        width=120,
                        height=40,
                    )
                    screen_lines = screen.splitlines()
                    self.assertEqual(screen_lines[0], "AUTOPILOT")
                    self.assertIn(f"◆ [{index}] {VIEW_LABELS[view]}", screen)
                    self.assertIn("-- ready --", screen)
                    footer = footer_hints(view)
                    for number, label in KEYMAP.numbered.items():
                        self.assertIn(str(number), footer)
                        self.assertIn(VIEW_LABELS[label], footer)
            cost = render_view(View.COST, projection, width=120)
            self.assertIn("per-task cost\n\n", cost)

    def test_render_screen_keeps_status_and_footer_on_short_terminal(self):
        # Regression: the final height clip tail-cut the composed lines, so a
        # 3-row terminal dropped the footer (and even the selected body row).
        # Header/status/footer chrome must survive; body rows are the flex.
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_dense(state_dir)
            projection = load_projection(state_dir, env={})
            footer = KEYMAP.footer_hints(
                View.QUEUE,
                available=control_availability(View.QUEUE, projection),
                width=100,
            )
            for height in range(1, 5):
                with self.subTest(height=height):
                    screen = render_screen(View.QUEUE, projection, width=100, height=height)
                    lines = screen.splitlines()
                    # The final clip must not tail-cut chrome away; body rows
                    # are the flexible part and disappear first.
                    self.assertEqual(len(lines), height)
                    self.assertIn("-- ready --", lines)
                    if height >= 2:
                        self.assertIn(footer, lines)
                    if height <= 3:
                        self.assertNotIn("> t1", screen)

    def test_semantic_colors_are_consistent(self):
        self.assertEqual(state_color("done"), PALETTE["success"])
        self.assertEqual(state_color("healthy"), PALETTE["success"])
        self.assertEqual(state_color("running"), PALETTE["info"])
        self.assertEqual(state_color("verifying"), PALETTE["info"])
        self.assertEqual(state_color("blocked"), PALETTE["warning"])
        self.assertEqual(state_color("stalled"), PALETTE["warning"])
        self.assertEqual(state_color("cost_stopped"), PALETTE["warning"])
        self.assertEqual(state_color("failed"), PALETTE["error"])
        self.assertEqual(state_color("stopped"), PALETTE["error"])
        self.assertEqual(status_color("stopped"), PALETTE["error"])
        self.assertEqual(status_color("running"), PALETTE["info"])
        self.assertEqual(status_color("stopped_after_boundary"), PALETTE["warning"])
        self.assertEqual(event_color("completed"), PALETTE["success"])
        self.assertEqual(event_color("commit"), PALETTE["success"])
        self.assertEqual(event_color("push"), PALETTE["success"])
        self.assertEqual(
            event_color("verify_result", {"passed": True}), PALETTE["success"]
        )
        self.assertEqual(
            event_color("verify_result", {"passed": False}), PALETTE["error"]
        )
        self.assertEqual(event_color("verify_failed"), PALETTE["error"])
        self.assertEqual(event_color("harness_failed"), PALETTE["error"])
        self.assertEqual(event_color("push_failed"), PALETTE["error"])
        self.assertEqual(event_color("stop"), PALETTE["error"])
        self.assertEqual(event_color("stall_detected"), PALETTE["warning"])
        self.assertEqual(event_color("cost_stop"), PALETTE["warning"])
        self.assertEqual(event_color("stop_after_reached"), PALETTE["warning"])
        self.assertEqual(event_color("cost_blocked"), PALETTE["warning"])
        self.assertEqual(event_color("cost"), PALETTE["accent"])
        self.assertEqual(event_color("progress", {"status": "done"}), PALETTE["success"])
        self.assertEqual(
            event_color("task_transition", {"new": "failed"}), PALETTE["error"]
        )
        self.assertEqual(event_color("start"), PALETTE["info"])

    @unittest.skipUnless(HAS_TEXTUAL, "textual is not installed")
    def test_textual_renderers_match_spacing_sections_and_styles(self):
        from autopilot.tui.render import (
            _help_renderable,
            _status_value_style,
            body_renderable,
            header_renderable,
            status_renderable,
        )

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_dense(state_dir)
            projection = load_projection(state_dir, env={})
            for index, view in enumerate(VIEW_ORDER, start=1):
                with self.subTest(view=view):
                    body = body_renderable(view, projection, width=120).plain
                    lines = body.splitlines()
                    self.assertEqual(lines[0], f"◆ [{index}] {VIEW_LABELS[view]}")
                    self.assertEqual(lines[1], "")
            cost = body_renderable(View.COST, projection, width=120).plain
            self.assertIn("per-task cost\n\n", cost)
            status = body_renderable(View.STATUS, projection, width=120).plain
            self.assertIn("── runtime", status)
            self.assertIn("── failures", status)
            self.assertNotIn("▸ runtime", status)
            self.assertRegex(status, r"health_status\s+:\s+running")
            self.assertIn(
                "reported_usd", body_renderable(View.COST, projection).plain
            )
            header = header_renderable(projection).plain
            self.assertTrue(header.startswith("AUTOPILOT"))
            ready = status_renderable("ready", projection)
            self.assertTrue(
                any(PALETTE["info"] in span.style for span in ready.spans)
            )
            stop = status_renderable("STOP requested", projection)
            self.assertTrue(
                any(PALETTE["error"] in span.style for span in stop.spans)
            )
            brake = status_renderable("cost brake engaged", projection)
            self.assertTrue(
                any(PALETTE["warning"] in span.style for span in brake.spans)
            )
            ok = status_renderable("verify: ok", projection)
            self.assertTrue(
                any(PALETTE["success"] in span.style for span in ok.spans)
            )
            self.assertIn(PALETTE["warning"], _status_value_style("stop_reason", "stop_after:t3"))
            self.assertIn(PALETTE["warning"], _status_value_style("stop_reason", "cost_brake:x"))
            self.assertIn(PALETTE["error"], _status_value_style("stop_reason", "operator stop"))
            self.assertIn(PALETTE["error"], _status_value_style("state_error", "corrupt"))
            self.assertIn(PALETTE["warning"], _status_value_style("failure_t1", "blocked — x"))
            self.assertIn(PALETTE["error"], _status_value_style("failure_t2", "failed — x"))
            help_text = _help_renderable(View.COST).plain
            self.assertIn("Key bindings", help_text)
            self.assertIn("Keys in this view (Run & Cost)", help_text)
            self.assertNotIn("· active", help_text)


class TuiUxR15BannerTests(unittest.TestCase):
    def test_banner_on_is_autopilot_only_with_amber_accent(self):
        for banner in (BANNER, BANNER_MARKUP, ASCII_BANNER, ASCII_BANNER_MARKUP):
            with self.subTest(banner=banner.splitlines()[0]):
                self.assertIn("AUTOPILOT", banner)
                upper = banner.upper()
                for forbidden in ("ANOMALY", "STUDIO", "HERMES", "NVIDIA", "OPENROUTER"):
                    self.assertNotIn(forbidden, upper)
        self.assertIn(PALETTE["accent"], BANNER_MARKUP)
        self.assertIn(PALETTE["accent_deep"], BANNER_MARKUP)
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_dense(state_dir)
            projection = load_projection(state_dir, banner=True, env={})
            header = render_header(projection, width=120, height=40)
            self.assertTrue(header.startswith(BANNER))
            self.assertIn("AUTOPILOT", header)
            if HAS_TEXTUAL:
                from autopilot.tui.render import header_renderable

                rendered = header_renderable(projection, width=120, height=40)
                self.assertIn(BANNER, rendered.plain)
                self.assertTrue(
                    any(PALETTE["accent"] in span.style for span in rendered.spans)
                )

    def test_banner_off_default_is_clean_wordmark_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_dense(state_dir)
            projection = load_projection(state_dir, env={})
            self.assertFalse(projection.banner_enabled)
            header = render_header(projection, width=120, height=40)
            self.assertTrue(header.startswith("AUTOPILOT\n"))
            self.assertNotIn(BANNER, header)
            screen = render_screen(View.QUEUE, projection, width=120, height=40)
            self.assertNotIn(BANNER, screen)
            if HAS_TEXTUAL:
                from autopilot.tui.render import header_renderable

                rendered = header_renderable(projection, width=120, height=40).plain
                self.assertTrue(rendered.startswith("AUTOPILOT\n"))
                self.assertNotIn(BANNER, rendered)

    def test_banner_scales_to_wordmark_on_small_terminals(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_dense(state_dir)
            projection = load_projection(state_dir, banner=True, env={})
            wide = render_header(projection, width=200, height=40)
            self.assertIn(BANNER, wide)
            for width, height in ((30, 40), (200, 10), (40, 12)):
                with self.subTest(size=(width, height)):
                    header = render_header(projection, width=width, height=height)
                    self.assertNotIn(BANNER, header)
                    self.assertTrue(header.startswith("AUTOPILOT"))
                    for line in header.splitlines():
                        self.assertLessEqual(len(line), width, line)
            screen = render_screen(
                View.QUEUE, projection, width=30, height=10
            )
            self.assertNotIn(BANNER, screen)
            self.assertLessEqual(len(screen.splitlines()), 10)
            self.assertTrue(all(len(line) <= 30 for line in screen.splitlines()))
            if HAS_TEXTUAL:
                from autopilot.tui.render import header_renderable

                short = header_renderable(projection, width=30, height=40).plain
                self.assertTrue(short.startswith("AUTOPILOT"))
                self.assertNotIn(BANNER, short)
                low = header_renderable(projection, width=200, height=10).plain
                self.assertTrue(low.startswith("AUTOPILOT"))
                self.assertNotIn(BANNER, low)


class TuiUxR15EmptyAndErrorTests(unittest.TestCase):
    def test_every_view_has_a_friendly_empty_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            projection = load_projection(state_dir, env={})
            for view in VIEW_ORDER:
                with self.subTest(view=view):
                    message, hint = empty_state(view)
                    self.assertTrue(message.strip())
                    self.assertTrue(hint.strip())
                    body = render_view(view, projection, width=100)
                    self.assertTrue(body.strip())
                    if view is not View.STATUS:
                        self.assertIn(message, body)
                        self.assertIn(hint, body)
                    else:
                        self.assertIn("idle — waiting for a run", body)
            for view in (View.QUEUE, View.LEDGER, View.COST, View.PROVIDERS):
                with self.subTest(detail=view):
                    detail = render_detail(view, projection)
                    self.assertIn(EMPTY_DETAIL_TEXT, detail)
            if HAS_TEXTUAL:
                from autopilot.tui.render import body_renderable

                for view in VIEW_ORDER:
                    with self.subTest(textual=view):
                        plain = body_renderable(view, projection, width=100).plain
                        self.assertTrue(plain.strip())
                        if view is not View.STATUS:
                            message, hint = empty_state(view)
                            self.assertIn(message, plain)
                            self.assertIn(hint, plain)
                        else:
                            self.assertIn("idle — waiting for a run", plain)

    def test_corrupt_state_is_an_actionable_read_only_error_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            path = state_dir / "state.json"
            path.write_text("{not valid json", encoding="utf-8")
            before = path.read_bytes()
            projection = load_projection(state_dir, env={})
            self.assertIn("corrupt", projection.state_error)
            self.assertIn("rebuild-state", projection.state_error)
            self.assertEqual(path.read_bytes(), before)
            self.assertIn("state=unreadable", render_header(projection))
            self.assertIn("rebuild-state", status_explanation(projection))
            status = render_view(View.STATUS, projection, width=120)
            self.assertIn("state_error", status)
            self.assertIn("rebuild-state", status)
            queue = render_view(View.QUEUE, projection, width=120)
            self.assertIn("state.json is corrupt", queue)
            self.assertIn("No tasks yet.", queue)
            if HAS_TEXTUAL:
                from autopilot.tui.render import body_renderable, header_renderable

                self.assertIn(
                    "state=unreadable", header_renderable(projection).plain
                )
                self.assertIn(
                    "rebuild-state",
                    body_renderable(View.STATUS, projection).plain,
                )
                self.assertIn(
                    "state.json is corrupt",
                    body_renderable(View.QUEUE, projection).plain,
                )
            path.write_text("[]\n", encoding="utf-8")
            not_object = load_projection(state_dir, env={})
            self.assertIn("not a JSON object", not_object.state_error)

    def test_failure_summaries_cover_retry_dependency_and_auth_errors(self):
        self.assertEqual(
            failure_summary({"last_error": "retries_exhausted"}),
            "retries exhausted",
        )
        self.assertIn(
            "missing dependency",
            failure_summary({"last_error": "missing_dependency:t1"}),
        )
        self.assertIn(
            "dependency failed",
            failure_summary({"last_error": "dependency_failed:t2"}),
        )
        self.assertIn(
            "auth/config error",
            failure_summary({"last_error": "unauthorized: 401"}),
        )


class TuiUxR15HelpTests(unittest.TestCase):
    def test_help_overlay_lists_all_keys_in_stable_sections(self):
        all_keys = {
            "1", "2", "3", "4", "5", "tab", "shift+tab", "?", "escape", "q",
            "j/down", "k/up", "enter", "s", "b", "r",
        }
        for view in VIEW_ORDER:
            with self.subTest(view=view):
                lines = KEYMAP.help_lines(view)
                text = "\n".join(lines)
                self.assertIn("Key bindings", text)
                self.assertIn(f"Current view: {VIEW_LABELS[view]}", text)
                for key in all_keys:
                    self.assertIn(key, text)
                titles = [title for title, _rows in KEYMAP.help_sections(view)]
                self.assertEqual(
                    titles,
                    [
                        f"Keys in this view ({VIEW_LABELS[view]})",
                        "Views",
                        "Navigation",
                        "Controls (policy engine; no TUI shortcuts)",
                        "Global",
                    ],
                )
                for number, label in KEYMAP.numbered.items():
                    row = next(
                        desc
                        for key, desc in KEYMAP.help_sections(view)[1][1]
                        if key == number
                    )
                    self.assertIn(VIEW_LABELS[label], row)
                    if label is view:
                        self.assertTrue(row.endswith("*"))
                    else:
                        self.assertFalse(row.endswith("*"))
        if HAS_TEXTUAL:
            from autopilot.tui.render import _help_renderable, body_renderable

            with tempfile.TemporaryDirectory() as tmp:
                state_dir = Path(tmp)
                _seed_dense(state_dir)
                projection = load_projection(state_dir, env={})
                for view in VIEW_ORDER:
                    with self.subTest(textual=view):
                        plain = _help_renderable(view).plain
                        self.assertIn("Key bindings", plain)
                        self.assertIn(
                            f"Current view: {VIEW_LABELS[view]}", plain
                        )
                        for key in all_keys:
                            self.assertIn(key, plain)
                        for title, rows in KEYMAP.help_sections(view):
                            self.assertIn(title, plain)
                            for key, description in rows:
                                self.assertIn(key, plain)
                                self.assertIn(description, plain)
                        body = body_renderable(
                            view, projection, help_open=True, width=100
                        ).plain
                        self.assertIn("Key bindings", body)
                        for key in all_keys:
                            self.assertIn(key, body)


@unittest.skipUnless(HAS_TEXTUAL, "textual is not installed")
class TuiUxR15TextualAppTests(unittest.TestCase):
    def test_app_surfaces_corrupt_state_and_control_errors(self):
        from autopilot.tui import build_app
        from textual.widgets import Static

        class FailingController:
            def stop(self, reason: str):
                raise RuntimeError("boom")

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            (state_dir / "state.json").write_text("{broken", encoding="utf-8")

            async def scenario():
                app = build_app(state_dir, refresh_s=0)
                async with app.run_test(size=(120, 40)) as pilot:
                    await pilot.pause()
                    header = str(app.query_one("#header", Static).content)
                    self.assertIn("state=unreadable", header)
                    await pilot.press("1")
                    await pilot.pause()
                    body = str(app.query_one("#body", Static).content)
                    self.assertIn("rebuild-state", body)
                    await pilot.press("5")
                    await pilot.pause()
                    status_body = str(app.query_one("#body", Static).content)
                    self.assertIn("state_error", status_body)
                    self.assertIn("rebuild-state", status_body)
                    await pilot.press("?")
                    await pilot.pause()
                    help_body = str(app.query_one("#body", Static).content)
                    self.assertIn("Key bindings", help_body)
                    for key in ("1", "2", "3", "4", "5", "tab", "?", "escape", "q"):
                        self.assertIn(key, help_body)

                failing = build_app(
                    state_dir, refresh_s=0, controller=FailingController()
                )
                async with failing.run_test(size=(120, 40)) as pilot:
                    await pilot.pause()
                    await pilot.press("s")
                    await pilot.pause()
                    status = str(failing.query_one("#status", Static).content)
                    self.assertIn("stop failed: boom", status)
                    self.assertIn("inspect Status view", status)

            asyncio.run(scenario())

    def test_app_snapshot_text_respects_small_terminal_banner_fallback(self):
        from autopilot.tui import build_app

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_dense(state_dir)

            async def scenario():
                app = build_app(state_dir, banner=True, refresh_s=0)
                async with app.run_test(size=(60, 20)) as pilot:
                    await pilot.pause()
                    snapshot = app.snapshot_text()
                    self.assertNotIn(BANNER, snapshot)
                    self.assertTrue(snapshot.startswith("AUTOPILOT"))

            asyncio.run(scenario())

    def test_snapshot_text_uses_body_and_footer_widths(self):
        # NOTES.md claims snapped text matches the responsive widget layout;
        # the live body/footer are narrower than the header, so a snapshot
        # built with only the header width must differ and the live-layout
        # snapshot must equal it.
        from autopilot.tui import build_app

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_dense_with_long_title(state_dir)

            async def scenario():
                app = build_app(state_dir, refresh_s=0)
                async with app.run_test(size=(100, 60)) as pilot:
                    await pilot.pause()
                    header_width = app._header_width()
                    body_width = app._body_width()
                    footer_width = app._footer_width()
                    self.assertEqual((header_width, body_width, footer_width), (92, 90, 92))
                    self.assertNotEqual(
                        render_view(
                            app.current_view,
                            app.projection,
                            selection=app.selection,
                            width=body_width,
                        ),
                        render_view(
                            app.current_view,
                            app.projection,
                            selection=app.selection,
                            width=header_width,
                        ),
                    )
                    snapshot = app.snapshot_text()
                    expected = render_screen(
                        app.current_view,
                        app.projection,
                        status_message=app.status.current(),
                        help_open=app.help_open,
                        selection=app.selection,
                        detail_open=app.detail_open,
                        ledger_scroll=app._ledger_scroll,
                        width=header_width,
                        body_width=body_width,
                        footer_width=footer_width,
                        height=app._terminal_height() or None,
                    )
                    self.assertEqual(snapshot, expected)

            asyncio.run(scenario())


class TestDisplayWidthRendering(unittest.TestCase):
    def test_display_width_counts_cells_for_wide_emoji_combining(self):
        cases = {
            "한": 2,
            "漢字": 4,
            "🚀🚀": 4,
            "👩🏽\u200d🚀": 2,
            "🇺🇸": 2,
            "1\ufe0f\u20e3": 2,
            "❤\ufe0f": 2,
            "❤": 1,
            "e\u0301": 1,
            "…": 1,
        }
        for text, expected in cases.items():
            self.assertEqual(_display_width(text), expected, repr(text))

    def test_truncate_and_wrap_never_exceed_display_width(self):
        samples = ["한두세한", "🚀🚀🚀", "abcdefgh", "a👩🏽\u200d🚀bc", "1\ufe0f\u20e3x"]
        for sample in samples:
            for width in range(1, 12):
                clipped = _truncate(sample, width)
                self.assertLessEqual(_display_width(clipped), width, repr(sample))
                allowed = width if width >= 2 else 2
                # A single glyph wider than one cell cannot fit in a 1-cell
                # line; every wider width must wrap exactly.
                for line in _wrap_line(sample, width):
                    self.assertLessEqual(_display_width(line), allowed, repr(sample))

        self.assertEqual(_truncate("🚀🚀🚀", 5), "🚀🚀…")
        self.assertEqual(_truncate("한두세한", 4), "한…")
        self.assertEqual(_wrap_tokens(["한한한"], 4), ["한한", "한"])
        self.assertEqual(_wrap_tokens(["a", "한", "bc"], 4), ["a", "한", "bc"])

    def test_table_columns_align_wide_cells(self):
        lines = _table_lines(
            ["a", "b"], [["한", "abc"], ["y", "漢字"]], max_width=40
        )
        # Widths are display cells: col0=2, col1=4.  The rule must use two
        # and four wide glyphs respectively (code-point math would use 1/2).
        self.assertEqual(lines[1], "  " + "─" * 2 + "  " + "─" * 4)
        self.assertEqual(lines[2], "  한  abc")
        self.assertEqual(lines[3], "  y   漢字")
        for line in lines:
            self.assertLessEqual(_display_width(line), 40)
        self.assertEqual(_display_width(lines[1]), 10)


if __name__ == "__main__":
    unittest.main()
