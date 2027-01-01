# SPDX-License-Identifier: Apache-2.0
"""R13 UX polish tests: live feedback, state transparency, help, footer."""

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

from autopilot.core.ledger import Ledger
from autopilot.core.state import StateStore
from autopilot.tui import (
    KEYMAP,
    View,
    control_availability,
    event_flash,
    failure_summary,
    footer_hints,
    load_projection,
    render_header,
    render_screen,
    render_view,
    status_explanation,
    task_progress,
)
from autopilot.tui.keymap import View as KeyView

HAS_TEXTUAL = importlib.util.find_spec("textual") is not None


def _write_events(state_dir: Path, events: list[dict]) -> None:
    (state_dir / "ledger.jsonl").write_text(
        "".join(json.dumps(event) + "\n" for event in events),
        encoding="utf-8",
    )


def _seed_running(state_dir: Path) -> None:
    StateStore(state_dir).save(
        {
            "repo": "<your-repo>",
            "branch": "experimental",
            "mode": "batch",
            "status": "running",
            "running": True,
            "current_task": "t2",
            "tasks": [
                {"id": "t1", "state": "done", "attempts": 1, "title": "One"},
                {
                    "id": "t2",
                    "state": "running",
                    "attempts": 1,
                    "title": "Two",
                    "model_used": "provider-a/model-a",
                },
                {"id": "t3", "state": "pending", "attempts": 0, "title": "Three"},
            ],
        }
    )
    _write_events(
        state_dir,
        [
            {
                "ts": "2027-01-01T12:00:00+00:00",
                "kind": "start",
                "task_id": "t2",
            },
            {
                "ts": "2027-01-01T12:00:05+00:00",
                "kind": "progress",
                "task_id": "t2",
                "status": "running",
            },
        ],
    )


class TuiUxR13PlainTests(unittest.TestCase):
    def test_header_shows_mode_current_task_progress_and_live_elapsed(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_running(state_dir)
            projection = load_projection(
                state_dir, now="2027-01-01T12:02:34+00:00"
            )
            self.assertEqual(task_progress(projection), (1, 3))
            header = render_header(projection)
            self.assertIn("mode=batch", header)
            self.assertIn("progress=1/3 tasks done", header)
            self.assertIn("current=t2 running… 2m 34s", header)
            queue = render_view(View.QUEUE, projection)
            self.assertIn("progress=1/3 done", queue)
            self.assertIn("current=t2 running… 2m 34s", queue)
            self.assertIn("2m 34s", queue)

    def test_verifying_indicator_in_header_and_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save(
                {
                    "repo": "<your-repo>",
                    "mode": "batch",
                    "status": "running",
                    "running": True,
                    "current_task": "t1",
                    "tasks": [
                        {"id": "t1", "state": "verifying", "title": "Verify me"}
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
                        "ts": "2027-01-01T12:00:04+00:00",
                        "kind": "progress",
                        "task_id": "t1",
                        "status": "verifying",
                    },
                ],
            )
            projection = load_projection(
                state_dir, now="2027-01-01T12:00:09+00:00"
            )
            self.assertIn("verifying…", render_header(projection))
            self.assertIn("verifying…", render_view(View.QUEUE, projection))
            self.assertIn("verifying… 9.0s", render_view(View.QUEUE, projection))

    def test_commit_push_verify_flash_messages(self):
        self.assertEqual(
            event_flash({"kind": "verify_result", "passed": True}),
            "verify: ok",
        )
        self.assertEqual(
            event_flash({"kind": "verify_result", "passed": False}),
            "verify: failed",
        )
        self.assertEqual(
            event_flash({"kind": "verify_result", "skipped": True}),
            "verify: skipped",
        )
        self.assertEqual(
            event_flash({"kind": "commit", "sha": "abcdef123456"}),
            "commit: abcdef1",
        )
        self.assertEqual(
            event_flash({"kind": "push", "branch": "feat/x"}),
            "push: ok feat/x",
        )
        self.assertEqual(
            event_flash({"kind": "push_failed"}), "push: failed"
        )
        self.assertIsNone(event_flash({"kind": "progress", "status": "running"}))

    def test_status_explains_stopped_after_boundary_vs_stop_vs_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save(
                {
                    "repo": "<your-repo>",
                    "mode": "batch",
                    "status": "stopped_after_boundary",
                    "stop_after": "t3",
                    "stop_reason": "stop_after:t3",
                    "tasks": [
                        {"id": "t1", "state": "done"},
                        {"id": "t2", "state": "blocked", "last_error": "verify_failed:exit 1"},
                    ],
                }
            )
            projection = load_projection(state_dir)
            note = status_explanation(projection)
            self.assertIn("stop_after boundary", note)
            self.assertIn("t3", note)
            self.assertIn("not an error or manual STOP", note)
            status = render_view(View.STATUS, projection)
            self.assertIn("status_note", status)
            self.assertIn("── failures", status)
            self.assertIn("verify failed", status)
            self.assertIn("blocked=1, done=1", status)

            stopped = load_projection(state_dir)
            stopped.status = "stopped"
            stopped.stop_reason = "operator stop"
            self.assertIn("manual STOP", status_explanation(stopped))
            self.assertNotIn("boundary", status_explanation(stopped))

            brake = load_projection(state_dir)
            brake.status = "cost_stopped"
            brake.stop_reason = "cost_brake:cap"
            self.assertIn("cost brake", status_explanation(brake))

    def test_failure_summaries_cover_verify_harness_timeout(self):
        self.assertTrue(
            failure_summary({"last_error": "verify_failed:exit 2"}).startswith(
                "verify failed"
            )
        )
        self.assertIn(
            "harness crash",
            failure_summary({"last_error": "harness_failed:exit code 1"}),
        )
        self.assertIn(
            "timeout",
            failure_summary(
                {"last_error": "harness_failed:operation timed out"}
            ),
        )
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save(
                {
                    "repo": "<your-repo>",
                    "tasks": [
                        {
                            "id": "t1",
                            "state": "blocked",
                            "last_error": "verify_failed:exit 1",
                        }
                    ],
                }
            )
            projection = load_projection(state_dir)
            queue = render_view(View.QUEUE, projection, selection=0)
            self.assertIn("last_error: verify_failed:exit 1", queue)
            self.assertIn("[verify failed", queue)

    def test_help_overlay_is_context_sensitive_and_complete(self):
        lines = "\n".join(KEYMAP.help_lines(View.COST))
        self.assertIn("Key bindings", lines)
        self.assertIn("Current view: Run & Cost", lines)
        self.assertIn("Keys in this view (Run & Cost)", lines)
        self.assertIn("Controls (policy engine; no TUI shortcuts)", lines)
        for key in ("1", "2", "3", "4", "5", "tab", "shift+tab", "?",
                    "escape", "q", "j/down", "k/up", "enter", "s", "b", "r"):
            self.assertIn(key, lines)
        self.assertEqual(
            {binding.action for binding in KEYMAP.context_bindings(View.STATUS)},
            {"stop", "cost_brake", "restart_stalled"},
        )
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_running(state_dir)
            projection = load_projection(state_dir)
            screen = render_screen(View.QUEUE, projection, help_open=True)
            self.assertIn("Current view: Batch/Queue", screen)

    def test_footer_only_shows_available_keys_and_is_progressive(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save(
                {
                    "repo": "<your-repo>",
                    "status": "idle",
                    "tasks": [],
                }
            )
            idle = load_projection(state_dir)
            available = control_availability(View.QUEUE, idle)
            self.assertNotIn("stop", available)
            self.assertNotIn("move_down", available)
            hints = footer_hints(View.QUEUE, available=available)
            self.assertNotIn("s:STOP", hints)
            self.assertNotIn("b:cost brake", hints)
            self.assertNotIn("r:restart stalled", hints)

            _seed_running(state_dir)
            running = load_projection(state_dir)
            available = control_availability(View.QUEUE, running)
            self.assertIn("stop", available)
            self.assertIn("cost_brake", available)
            self.assertIn("move_down", available)
            self.assertNotIn("restart_stalled", available)
            hints = footer_hints(View.QUEUE, available=available)
            self.assertIn("s:STOP", hints)
            self.assertIn("b:cost brake", hints)
            self.assertNotIn("r:restart stalled", hints)

            stalled = load_projection(state_dir)
            stalled.stall = {"detected": True}
            self.assertIn(
                "restart_stalled",
                control_availability(View.QUEUE, stalled),
            )

            # STATUS has no selectable rows: navigation keys are not offered.
            self.assertNotIn(
                "move_down", control_availability(View.STATUS, running)
            )
            self.assertIn(
                "stop", control_availability(View.STATUS, running)
            )

            narrow = footer_hints(View.QUEUE, available=available, width=80)
            self.assertLess(len(narrow), 100)
            self.assertIn("*Batch/Queue", narrow)
            self.assertIn("j/k:move", narrow)
            self.assertIn("s:STOP", narrow)
            self.assertIn("?:help", narrow)
            self.assertNotIn("Provider Status", narrow)
            markup = KEYMAP.footer_hints_markup(
                View.QUEUE, available=available, width=80
            )
            self.assertIn("1 Batch/Queue", markup)
            self.assertIn("s", markup)
            self.assertIn("STOP", markup)

    def test_header_marks_cost_brake_active(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save(
                {
                    "repo": "<your-repo>",
                    "mode": "batch",
                    "status": "cost_stopped",
                    "stop_reason": "cost_brake:operator",
                    "tasks": [],
                }
            )
            projection = load_projection(state_dir)
            self.assertIn("BRAKE=active", render_header(projection))


@unittest.skipUnless(HAS_TEXTUAL, "textual is not installed")
class TuiUxR13TextualTests(unittest.TestCase):
    def test_live_flash_narrow_footer_and_context_help(self):
        from autopilot.tui import build_app
        from textual.widgets import Static

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_running(state_dir)

            async def scenario():
                app = build_app(state_dir, refresh_s=0)
                async with app.run_test(size=(80, 30)) as pilot:
                    await pilot.pause()
                    footer = str(app.query_one("#footer", Static).content)
                    self.assertIn("Batch/Queue", footer)
                    self.assertLess(len(app.plain_footer_text()), 100)
                    self.assertNotIn("Provider Status", footer)

                    await pilot.press("?")
                    await pilot.pause()
                    body = str(app.query_one("#body", Static).content)
                    self.assertIn("Current view: Batch/Queue", body)
                    await pilot.press("escape")
                    await pilot.pause()

                    ledger = Ledger(state_dir / "ledger.jsonl")
                    ledger.append(
                        "push", task_id="t2", branch="experimental", ok=True
                    )
                    app.refresh_projection()
                    await pilot.pause()
                    status = str(app.query_one("#status", Static).content)
                    self.assertIn("push: ok experimental", status)

                    ledger.append(
                        "commit", task_id="t2", sha="deadbeef1234"
                    )
                    app.refresh_projection()
                    await pilot.pause()
                    status = str(app.query_one("#status", Static).content)
                    self.assertIn("commit: deadbee", status)

                    before = app.projection.now
                    app.projection.now = "2000-01-01T00:00:00+00:00"
                    app.tick()
                    await pilot.pause()
                    self.assertNotEqual(
                        app.projection.now, "2000-01-01T00:00:00+00:00"
                    )
                    self.assertNotEqual(app.projection.now, before)

            asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
