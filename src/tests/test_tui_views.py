# SPDX-License-Identifier: Apache-2.0
"""TUI projection, keymap, snapshot, banner, and live-refresh tests.

Plan section: 4 (Terminal UI operator view) and section 11 (snapshot tests,
keymap/binding tests, banner-off-by-default test).
"""

from __future__ import annotations

import asyncio
import importlib.util
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

_SRC = str(Path(__file__).resolve().parents[1])
if not sys.path or sys.path[0] != _SRC:
    sys.path.insert(0, _SRC)

from autopilot.cli.main import ExitCode, main
from autopilot.core.ledger import REDACTED, Ledger
from autopilot.core.state import StateStore
from autopilot.tui import (
    AUTOPILOT_THEME_NAME,
    AUTOPILOT_VARIABLES,
    BANNER,
    BANNER_MARKUP,
    KEYMAP,
    PALETTE,
    STATE_COLORS,
    VIEW_LABELS,
    VIEW_ORDER,
    StatusLine,
    View,
    export_snapshots,
    footer_hints,
    load_projection,
    render_detail,
    render_screen,
    render_view,
    state_color,
    state_signature,
    status_color,
)

HAS_TEXTUAL = importlib.util.find_spec("textual") is not None


def _seed_state(state_dir: Path) -> None:
    store = StateStore(state_dir)
    store.save(
        {
            "repo": "<your-repo>",
            "branch": "experimental",
            "mode": "batch",
            "status": "running",
            "running": True,
            "current_task": "t1",
            "stop_after": "t2",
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
                    "fallback": ["provider-a/model-b"],
                }
            ],
            "tasks": [
                {
                    "id": "t1",
                    "state": "running",
                    "attempts": 1,
                    "title": "First task",
                    "model_used": "provider-a/model-a",
                },
                {
                    "id": "t2",
                    "state": "pending",
                    "attempts": 0,
                    "title": "Second task",
                },
            ],
        }
    )
    ledger = Ledger(store.ledger_path)
    ledger.append(
        "start",
        task_id="t1",
        attempt=1,
        model="provider-a/model-a",
        provider="provider-a",
        profile="profile-a",
        source="vendor documentation",
    )
    ledger.append(
        "cost",
        task_id="t1",
        amount_usd=0.25,
        cost_kind="reported",
        provider="provider-a",
        model="provider-a/model-a",
    )
    ledger.append(
        "harness_event",
        task_id="t1",
        event="output",
        message="token=sk-1234567890secret",
    )


class TuiSnapshotTests(unittest.TestCase):
    def test_autopilot_palette_is_authoritative_and_semantic(self):
        self.assertEqual(PALETTE["background"], "#202326")
        self.assertEqual(PALETTE["surface"], "#303438")
        self.assertEqual(PALETTE["border"], "#3b4044")
        self.assertEqual(PALETTE["text"], "#e9e7de")
        self.assertEqual(PALETTE["text_dim"], "#a3a49b")
        self.assertEqual(PALETTE["text_soft"], "#bdbcb2")
        self.assertEqual(PALETTE["accent"], "#d6a055")
        self.assertEqual(PALETTE["accent_deep"], "#c58a3a")
        self.assertEqual(PALETTE["info"], "#8ab8b8")
        self.assertEqual(PALETTE["info_deep"], "#174b50")
        self.assertEqual(PALETTE["success"], "#a9b287")
        self.assertEqual(PALETTE["warning"], "#d6a055")
        self.assertEqual(PALETTE["error"], "#d29a86")
        self.assertEqual(state_color("done"), "#a9b287")
        self.assertEqual(state_color("running"), "#8ab8b8")
        self.assertEqual(state_color("failed"), "#d29a86")
        self.assertEqual(state_color("stalled"), "#d6a055")
        self.assertEqual(status_color("stopped"), "#d29a86")
        self.assertEqual(AUTOPILOT_THEME_NAME, "autopilot")
        for key in (
            "autopilot-bg",
            "autopilot-surface",
            "autopilot-border",
            "autopilot-text",
            "autopilot-accent",
            "autopilot-info",
            "autopilot-success",
            "autopilot-warning",
            "autopilot-error",
        ):
            self.assertIn(key, AUTOPILOT_VARIABLES)
        self.assertEqual(STATE_COLORS["failed"], "#d29a86")

    def test_banner_is_dezent_art_with_accent_markup(self):
        self.assertGreaterEqual(len(BANNER.splitlines()), 4)
        self.assertIn("AUTOPILOT", BANNER)
        self.assertNotIn("ANOMALY", BANNER.upper())  # legacy brand guard
        self.assertNotIn("STUDIO", BANNER.upper())  # legacy brand guard
        self.assertIn("✦", BANNER)
        self.assertIn("╭", BANNER)
        self.assertIn("▄▀█", BANNER)
        self.assertNotIn("+---+", BANNER)
        for color in ("#d6a055", "#c58a3a"):
            self.assertIn(color, BANNER_MARKUP)

    def test_footer_markup_highlights_active_view(self):
        markup = KEYMAP.footer_hints_markup(View.COST)
        self.assertIn(f"bold {PALETTE['background']} on {PALETTE['accent']}", markup)
        self.assertIn("3 Run & Cost", markup)
        self.assertIn("j/k", markup)
        self.assertIn("s", markup)
        self.assertIn("STOP", markup)

    def test_each_view_snapshot_from_real_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_state(state_dir)
            projection = load_projection(state_dir)
            snapshots = {
                View.QUEUE: render_screen(View.QUEUE, projection),
                View.LEDGER: render_screen(View.LEDGER, projection),
                View.COST: render_screen(View.COST, projection),
                View.PROVIDERS: render_screen(View.PROVIDERS, projection),
                View.STATUS: render_screen(View.STATUS, projection),
            }
            self.assertIn("repo=<your-repo>", snapshots[View.QUEUE])
            self.assertIn("branch=experimental", snapshots[View.QUEUE])
            self.assertIn("mode=batch", snapshots[View.QUEUE])
            self.assertIn("[1] Batch/Queue", snapshots[View.QUEUE])
            self.assertIn("> t1", snapshots[View.QUEUE])
            self.assertIn("stop_after=t2", snapshots[View.QUEUE])

            self.assertIn("[2] Live Ledger", snapshots[View.LEDGER])
            self.assertIn("start", snapshots[View.LEDGER])
            self.assertIn("cost", snapshots[View.LEDGER])
            self.assertNotIn("sk-1234567890secret", snapshots[View.LEDGER])
            self.assertIn(REDACTED, snapshots[View.LEDGER])

            self.assertIn("[3] Run & Cost", snapshots[View.COST])
            self.assertIn("reported_usd : 0.2500", snapshots[View.COST])
            self.assertIn("per-task cost", snapshots[View.COST])
            self.assertIn("t1", snapshots[View.COST])

            self.assertIn("[4] Provider Status", snapshots[View.PROVIDERS])
            self.assertIn("provider-a", snapshots[View.PROVIDERS])
            self.assertIn("configured", snapshots[View.PROVIDERS])
            self.assertIn("key_env=PROVIDER_A_KEY", snapshots[View.PROVIDERS])
            self.assertIn("profile-a", snapshots[View.PROVIDERS])
            self.assertIn("vendor documentation", snapshots[View.PROVIDERS])

            self.assertIn("[5] Status", snapshots[View.STATUS])
            self.assertIn("supervisor_status : running", snapshots[View.STATUS])
            self.assertIn("stop_reason       : -", snapshots[View.STATUS])
            self.assertIn("stall_detected    : False", snapshots[View.STATUS])
            for view, text in snapshots.items():
                self.assertIn(f"5:*Status" if view is View.STATUS else "5:Status", text)
                if view is not View.STATUS:
                    self.assertIn("j/down:down", text)
                self.assertIn("s:STOP", text)

    def test_banner_off_by_default_and_opt_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_state(state_dir)
            default_projection = load_projection(state_dir)
            self.assertFalse(default_projection.banner_enabled)
            self.assertNotIn(BANNER, render_screen(View.QUEUE, default_projection))
            banner_projection = load_projection(state_dir, banner=True)
            self.assertTrue(banner_projection.banner_enabled)
            self.assertIn(BANNER, render_screen(View.QUEUE, banner_projection))

    def test_export_snapshot_cli_defaults_banner_off_and_env_opts_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_state(state_dir)
            env = {
                "AUTOPILOT_HOME": str(state_dir),
                "PATH": os.environ.get("PATH", ""),
                "HOME": os.environ.get("HOME", ""),
            }
            out = io.StringIO()
            err = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True):
                with redirect_stdout(out), redirect_stderr(err):
                    code = main(["tui", "--state-dir", str(state_dir), "--export-snapshot"])
            self.assertEqual(code, int(ExitCode.OK), err.getvalue())
            text = out.getvalue()
            for marker in (
                "[1] Batch/Queue",
                "[2] Live Ledger",
                "[3] Run & Cost",
                "[4] Provider Status",
                "[5] Status",
            ):
                self.assertIn(marker, text)
            self.assertNotIn(BANNER, text)

            out = io.StringIO()
            with mock.patch.dict(
                os.environ, {**env, "AUTOPILOT_TUI_BANNER": "1"}, clear=True
            ):
                with redirect_stdout(out), redirect_stderr(io.StringIO()):
                    code = main(
                        [
                            "tui",
                            "--state-dir",
                            str(state_dir),
                            "--export-snapshot",
                            "--view",
                            "queue",
                        ]
                    )
            self.assertEqual(code, int(ExitCode.OK))
            self.assertIn(BANNER, out.getvalue())
            self.assertIn("[1] Batch/Queue", out.getvalue())
            self.assertNotIn("[2] Live Ledger", out.getvalue())

    def test_selection_and_drilldown_rendering(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_state(state_dir)
            projection = load_projection(state_dir)
            queue_second = render_view(View.QUEUE, projection, selection=1)
            self.assertIn("> t2", queue_second)
            self.assertNotIn("> t1", queue_second)
            detail = render_detail(View.QUEUE, projection, selection=0)
            self.assertIn("[detail] Batch/Queue", detail)
            self.assertIn('"id": "t1"', detail)
            self.assertIn("Esc:back", detail)
            screen = render_screen(
                View.LEDGER, projection, selection=1, detail_open=True
            )
            self.assertIn("[detail] Live Ledger", screen)
            self.assertIn("-- ready --", screen)

    def test_help_overlay_and_context_footer(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_state(state_dir)
            projection = load_projection(state_dir)
            screen = render_screen(View.STATUS, projection, help_open=True)
            self.assertIn("Key bindings", screen)
            self.assertIn("Controls (policy engine; no TUI shortcuts)", screen)
            queue_hints = footer_hints(View.QUEUE)
            cost_hints = footer_hints(View.COST)
            self.assertIn("1:*Batch/Queue", queue_hints)
            self.assertIn("3:*Run & Cost", cost_hints)
            self.assertNotEqual(queue_hints, cost_hints)
            self.assertIn("s:STOP", cost_hints)
            self.assertIn("b:cost brake", cost_hints)
            self.assertIn("r:restart stalled", cost_hints)

    def test_keymap_navigation_and_control_bindings(self):
        self.assertEqual(KEYMAP.resolve("j", View.QUEUE), ("move_down", View.QUEUE))
        self.assertEqual(KEYMAP.resolve("down", View.QUEUE), ("move_down", View.QUEUE))
        self.assertEqual(KEYMAP.resolve("k", View.QUEUE), ("move_up", View.QUEUE))
        self.assertEqual(KEYMAP.resolve("up", View.QUEUE), ("move_up", View.QUEUE))
        self.assertEqual(KEYMAP.resolve("enter", View.QUEUE), ("drilldown", View.QUEUE))
        self.assertEqual(KEYMAP.resolve("s", View.STATUS), ("stop", View.STATUS))
        self.assertEqual(
            KEYMAP.resolve("b", View.COST), ("cost_brake", View.COST)
        )
        self.assertEqual(
            KEYMAP.resolve("r", View.STATUS), ("restart_stalled", View.STATUS)
        )
        for index, view in enumerate(VIEW_ORDER, start=1):
            self.assertEqual(KEYMAP.resolve(str(index), View.QUEUE), ("show_view", view))

    def test_status_line_auto_fades(self):
        now = [100.0]
        line = StatusLine("ready", ttl_s=2.0, clock=lambda: now[0])
        self.assertEqual(line.current(), "ready")
        line.set("STOP requested")
        self.assertEqual(line.current(), "STOP requested")
        now[0] = 101.5
        self.assertEqual(line.current(), "STOP requested")
        now[0] = 102.1
        self.assertEqual(line.current(), "ready")
        self.assertFalse(line.active)

    def test_stall_projection_and_status_view(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            store = StateStore(state_dir)
            store.save(
                {
                    "repo": "<your-repo>",
                    "branch": "experimental",
                    "mode": "batch",
                    "status": "stalled",
                    "stop_reason": "stall:t1",
                    "running": False,
                    "tasks": [
                        {
                            "id": "t1",
                            "state": "failed",
                            "attempts": 1,
                            "title": "Stalled",
                            "last_error": "harness_failed:stall: no activity",
                        }
                    ],
                }
            )
            ledger = Ledger(store.ledger_path)
            ledger.append(
                "stall_detected",
                task_id="t1",
                policy="end_run",
                window_s=30,
                empty_windows=2,
                pgid=4242,
                last_activity_reason="output",
            )
            ledger.append("stall_end_run", task_id="t1", reason="stall:t1")
            projection = load_projection(state_dir)
            self.assertEqual(projection.status, "stalled")
            self.assertTrue(projection.stall["detected"])
            self.assertEqual(projection.stall["task_id"], "t1")
            self.assertEqual(projection.stall["policy"], "end_run")
            self.assertEqual(projection.stall["pgid"], 4242)
            body = render_view(View.STATUS, projection)
            self.assertIn("stall_detected    : True", body)
            self.assertIn("stall_task        : t1", body)
            self.assertIn("stop_reason       : stall:t1", body)

    def test_status_failures_only_list_failure_states(self):
        # A task may legitimately carry a last_error without being failed
        # (e.g. the transient "stale_lease_recovered" stamp on a recovered
        # ready task, or a stop stamp). The Status view failures section must
        # list only tasks whose state is actually failed/blocked/stalled.
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            store = StateStore(state_dir)
            store.save(
                {
                    "status": "running",
                    "running": True,
                    "tasks": [
                        {
                            "id": "recovered",
                            "state": "ready",
                            "attempts": 1,
                            "last_error": "stale_lease_recovered",
                        },
                        {
                            "id": "done-task",
                            "state": "done",
                            "attempts": 1,
                            "last_error": "leftover record",
                        },
                        {
                            "id": "really-failed",
                            "state": "failed",
                            "attempts": 1,
                            "last_error": "harness_failed:boom",
                        },
                        {
                            "id": "blocked-task",
                            "state": "blocked",
                            "attempts": 1,
                            "last_error": "retries_exhausted",
                        },
                    ],
                }
            )
            projection = load_projection(state_dir)
            body = render_view(View.STATUS, projection)
            self.assertNotIn("failure_recovered", body)
            self.assertNotIn("failure_done-task", body)
            self.assertIn("failure_really-failed", body)
            self.assertIn("failure_blocked-task", body)

    def test_signature_and_live_projection_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_state(state_dir)
            first = state_signature(state_dir)
            projection = load_projection(state_dir)
            self.assertEqual(len(projection.events), 3)
            Ledger(StateStore(state_dir).ledger_path).append(
                "progress", task_id="t1", status="verifying"
            )
            second = state_signature(state_dir)
            self.assertNotEqual(first, second)
            refreshed = load_projection(state_dir)
            self.assertEqual(len(refreshed.events), 4)
            self.assertEqual(refreshed.events[-1]["kind"], "progress")

    def test_tui_read_only_does_not_change_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_state(state_dir)
            before = {
                name: (state_dir / name).read_bytes()
                for name in ("state.json", "ledger.jsonl")
            }
            projection = load_projection(state_dir)
            for view in VIEW_ORDER:
                render_screen(view, projection)
            after = {
                name: (state_dir / name).read_bytes()
                for name in ("state.json", "ledger.jsonl")
            }
            self.assertEqual(before, after)

    def test_provider_secret_fields_are_redacted(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save(
                {
                    "providers": [
                        {
                            "name": "provider-a",
                            "status": "configured",
                            "api_key": "sk-should-not-render",
                            "token": "also-secret",
                        }
                    ],
                    "profiles": [
                        {
                            "name": "profile-a",
                            "model": "provider-a/model-a",
                            "source": "vendor documentation",
                            "secret": "hidden-value",
                        }
                    ],
                    "tasks": [],
                }
            )
            projection = load_projection(state_dir)
            screen = render_screen(View.PROVIDERS, projection)
            self.assertIn("provider-a", screen)
            self.assertNotIn("sk-should-not-render", screen)
            self.assertNotIn("also-secret", screen)
            self.assertNotIn("hidden-value", screen)


@unittest.skipUnless(HAS_TEXTUAL, "textual is not installed")
class TextualHeadlessTests(unittest.TestCase):
    def test_app_registers_autopilot_theme_and_css_variables(self):
        from autopilot.tui import build_app

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_state(state_dir)
            clean_env = {
                "NO_COLOR": "",
                "AUTOPILOT_TUI_MONOCHROME": "",
                "AUTOPILOT_TUI_HIGH_CONTRAST": "",
            }
            with mock.patch.dict(os.environ, clean_env, clear=False):
                app = build_app(state_dir, refresh_s=0)
                self.assertEqual(app.theme, AUTOPILOT_THEME_NAME)
                for variable in (
                    "$autopilot-bg",
                    "$autopilot-surface",
                    "$autopilot-border",
                    "$autopilot-accent",
                    "$autopilot-info",
                ):
                    self.assertIn(variable, app.CSS)

                async def scenario():
                    async with app.run_test(size=(120, 40)) as pilot:
                        await pilot.pause()
                        self.assertEqual(app.theme, AUTOPILOT_THEME_NAME)
                        self.assertEqual(
                            app.get_css_variables().get("autopilot-bg"),
                            "#202326",
                        )
                        self.assertEqual(
                            app.get_css_variables().get("autopilot-accent"),
                            "#d6a055",
                        )

                asyncio.run(scenario())

    def test_app_snapshots_all_views_and_keypress_switching(self):
        from autopilot.tui import build_app
        from textual.widgets import Static

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_state(state_dir)
            projection = load_projection(state_dir)

            async def scenario():
                app = build_app(state_dir, refresh_s=0)
                async with app.run_test(size=(120, 40)) as pilot:
                    await pilot.pause()
                    for key, view in zip("12345", VIEW_ORDER):
                        await pilot.press(key)
                        await pilot.pause()
                        self.assertEqual(app.current_view, view)
                        body = str(app.query_one("#body", Static).content)
                        self.assertEqual(
                            app.plain_body_text(),
                            render_view(view, projection, selection=0),
                        )
                        self.assertIn(f"[{key}]", body)
                        header = str(app.query_one("#header", Static).content)
                        self.assertIn("repo=<your-repo>", header)
                        self.assertIn("AUTOPILOT", header)
                        self.assertNotIn("ANOMALY", header.upper())  # legacy brand guard
                        self.assertNotIn("STUDIO", header.upper())  # legacy brand guard
                        footer = str(app.query_one("#footer", Static).content)
                        self.assertIn(VIEW_LABELS[view], footer)
                        self.assertTrue(app.plain_footer_text().strip())
                        self.assertIn(
                            "s:STOP",
                            app.plain_footer_text(),
                        )
                    await pilot.press("?")
                    await pilot.pause()
                    self.assertTrue(app.help_open)
                    self.assertIn(
                        "Key bindings",
                        str(app.query_one("#body", Static).content),
                    )
                    await pilot.press("escape")
                    await pilot.pause()
                    self.assertFalse(app.help_open)
                    await pilot.press("1")
                    await pilot.press("j")
                    await pilot.pause()
                    self.assertEqual(app.selection, 1)
                    await pilot.press("enter")
                    await pilot.pause()
                    self.assertTrue(app.detail_open)
                    self.assertIn(
                        '"id": "t2"',
                        str(app.query_one("#body", Static).content),
                    )
                    await pilot.press("escape")
                    await pilot.press("q")
                    await pilot.pause()

            asyncio.run(scenario())

    def test_app_refresh_keeps_view_and_selection_until_user_action(self):
        from autopilot.tui import build_app
        from textual.widgets import Static

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_state(state_dir)

            async def scenario():
                app = build_app(state_dir, refresh_s=0)
                async with app.run_test(size=(120, 40)) as pilot:
                    await pilot.pause()
                    await pilot.press("3")
                    await pilot.press("j")
                    await pilot.pause()
                    self.assertEqual(app.current_view, View.COST)
                    self.assertEqual(app.selection, 0)
                    Ledger(StateStore(state_dir).ledger_path).append(
                        "cost",
                        task_id="t2",
                        amount_usd=0.5,
                        cost_kind="reported",
                    )
                    app.tick()
                    await pilot.pause()
                    self.assertEqual(app.current_view, View.COST)
                    self.assertEqual(app.selection, 0)
                    body = str(app.query_one("#body", Static).content)
                    self.assertIn("t2", body)
                    self.assertIn("0.5000", body)

            asyncio.run(scenario())

    def test_app_status_message_auto_fades(self):
        from autopilot.tui import build_app
        from textual.widgets import Static

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_state(state_dir)

            async def scenario():
                app = build_app(state_dir, refresh_s=0)
                async with app.run_test(size=(120, 40)) as pilot:
                    await pilot.pause()
                    app._set_status("temporary", ttl_s=0.01)
                    self.assertIn(
                        "temporary",
                        str(app.query_one("#status", Static).content),
                    )
                    await asyncio.sleep(0.02)
                    app.tick()
                    await pilot.pause()
                    self.assertIn(
                        "-- ready --",
                        str(app.query_one("#status", Static).content),
                    )

            asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
