# SPDX-License-Identifier: Apache-2.0
"""R12 UX polish tests: navigation, information density, consistency, scroll."""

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
    VIEW_LABELS,
    VIEW_ORDER,
    View,
    load_projection,
    render_detail,
    render_view,
)

HAS_TEXTUAL = importlib.util.find_spec("textual") is not None


def _write_events(state_dir: Path, events: list[dict]) -> None:
    path = state_dir / "ledger.jsonl"
    path.write_text(
        "".join(json.dumps(event) + "\n" for event in events),
        encoding="utf-8",
    )


def _seed_dense_state(state_dir: Path) -> None:
    StateStore(state_dir).save(
        {
            "repo": "<your-repo>",
            "branch": "experimental",
            "mode": "batch",
            "status": "running",
            "running": True,
            "current_task": "t1",
            "stop_after": "t2",
            "tasks": [
                {
                    "id": "t1",
                    "state": "running",
                    "attempts": 1,
                    "title": "First task",
                    "model_used": "provider-a/model-a",
                    "verify": True,
                },
                {
                    "id": "t2",
                    "state": "blocked",
                    "attempts": 2,
                    "title": "Second task",
                    "model": "provider-b/model-b",
                    "verify": True,
                    "last_error": "verify_failed",
                },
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
                "ts": "2027-01-01T12:00:02+00:00",
                "kind": "verify_result",
                "task_id": "t1",
                "passed": True,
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
                "kind": "completed",
                "task_id": "t1",
            },
            {
                "ts": "2027-01-01T12:00:06+00:00",
                "kind": "start",
                "task_id": "t2",
                "model": "provider-b/model-b",
            },
            {
                "ts": "2027-01-01T12:00:07+00:00",
                "kind": "cost",
                "task_id": "t2",
                "amount_usd": 0.50,
                "cost_kind": "estimated",
            },
            {
                "ts": "2027-01-01T12:00:08+00:00",
                "kind": "verify_result",
                "task_id": "t2",
                "passed": False,
            },
            {
                "ts": "2027-01-01T12:00:10+00:00",
                "kind": "task_transition",
                "task_id": "t2",
                "old": "verifying",
                "new": "blocked",
            },
        ],
    )


class TuiUxR12PlainTests(unittest.TestCase):
    def test_queue_shows_verify_cost_runtime_and_title_columns(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_dense_state(state_dir)
            projection = load_projection(state_dir)
            queue = render_view(View.QUEUE, projection)
            for header in ("verify", "cost", "runtime", "title"):
                self.assertIn(header, queue)
            self.assertIn("ok", queue)
            self.assertIn("fail", queue)
            self.assertIn("$0.2500", queue)
            self.assertIn("$0.5000", queue)
            self.assertIn("5.0s", queue)
            self.assertIn("4.0s", queue)
            self.assertIn("tasks=2", queue)
            self.assertIn("> t1", queue)

    def test_ledger_uses_compact_time_and_scroll_indicator(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save({"repo": "<your-repo>", "tasks": []})
            _write_events(
                state_dir,
                [
                    {
                        "ts": f"2027-01-01T12:{index // 60:02d}:{index % 60:02d}"
                        "+00:00",
                        "kind": "progress",
                        "task_id": "t1",
                        "status": "running",
                    }
                    for index in range(120)
                ],
            )
            projection = load_projection(state_dir)
            ledger = render_view(View.LEDGER, projection)
            self.assertIn("showing events 71-120 of 120", ledger)
            self.assertIn("70 older hidden", ledger)
            self.assertIn("row 1/50", ledger)
            self.assertIn("12:01:59", ledger)
            self.assertNotIn("2027-01-01T", ledger)

            older = render_view(View.LEDGER, projection, ledger_scroll=70)
            self.assertIn("showing events 1-50 of 120", older)
            self.assertIn("70 newer hidden", older)
            self.assertIn("12:00:00", older)

            detail = render_detail(View.LEDGER, projection, ledger_scroll=70)
            self.assertIn("2027-01-01T12:00:00+00:00", detail)

    def test_cost_view_has_total_share_and_task_breakdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_dense_state(state_dir)
            projection = load_projection(state_dir)
            cost = render_view(View.COST, projection)
            self.assertIn("reported_usd : 0.2500", cost)
            self.assertIn("estimated_usd: 0.5000", cost)
            self.assertIn("total_usd    : 0.7500", cost)
            self.assertIn("share", cost)
            self.assertIn("33%", cost)
            self.assertIn("67%", cost)

            detail = render_detail(View.COST, projection, selection=0)
            self.assertIn('"task": "t1"', detail)
            self.assertIn('"total_usd": 0.25', detail)
            self.assertIn('"events"', detail)
            self.assertIn('"amount_usd": 0.25', detail)

    def test_status_puts_health_running_and_stop_reason_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_dense_state(state_dir)
            projection = load_projection(state_dir)
            status = render_view(View.STATUS, projection)
            order = [
                status.index("health_status"),
                status.index("running"),
                status.index("stop_reason"),
                status.index("health_endpoint"),
                status.index("stall_detected"),
            ]
            self.assertEqual(order, sorted(order))
            self.assertIn("health_live", status)
            self.assertIn("health_ready", status)

    def test_empty_states_are_friendly_in_all_views(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save({"repo": "<your-repo>", "tasks": []})
            projection = load_projection(state_dir)
            expected = {
                View.QUEUE: "No tasks yet.",
                View.LEDGER: "No ledger events yet.",
                View.COST: "No cost events yet.",
                View.PROVIDERS: "No providers or profiles configured.",
            }
            for view, phrase in expected.items():
                with self.subTest(view=view):
                    body = render_view(view, projection)
                    self.assertIn(phrase, body)
                    self.assertNotIn("(no ", body.lower())
                    self.assertGreaterEqual(len(body.splitlines()), 4)
            status = render_view(View.STATUS, projection)
            self.assertIn("health_status", status)
            self.assertIn("stop_reason", status)

    def test_titles_and_selection_markers_are_consistent(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_dense_state(state_dir)
            projection = load_projection(state_dir)
            for view in VIEW_ORDER:
                with self.subTest(view=view):
                    body = render_view(view, projection, selection=0)
                    self.assertTrue(body.splitlines()[0].startswith("◆ ["))
                    self.assertIn(VIEW_LABELS[view], body.splitlines()[0])
            for view in (View.QUEUE, View.LEDGER, View.COST):
                body = render_view(view, projection, selection=0)
                self.assertTrue(
                    any(
                        line.lstrip().startswith("> ")
                        for line in body.splitlines()
                    ),
                    view,
                )
                detail = render_detail(view, projection, selection=0)
                self.assertTrue(detail.splitlines()[0].startswith("◆ [detail]"))


@unittest.skipUnless(HAS_TEXTUAL, "textual is not installed")
class TuiUxR12TextualTests(unittest.TestCase):
    def test_navigation_detail_esc_history_and_tab_cycle(self):
        from autopilot.tui import build_app

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_dense_state(state_dir)

            async def scenario():
                app = build_app(state_dir, refresh_s=0)
                async with app.run_test(size=(120, 40)) as pilot:
                    await pilot.pause()
                    await pilot.press("j")
                    await pilot.pause()
                    self.assertEqual(app.selection, 1)
                    await pilot.press("k")
                    await pilot.pause()
                    self.assertEqual(app.selection, 0)

                    await pilot.press("enter")
                    await pilot.pause()
                    self.assertTrue(app.detail_open)
                    self.assertIn('"id": "t1"', app.plain_body_text())
                    await pilot.press("j")
                    await pilot.pause()
                    self.assertEqual(app.selection, 1)
                    self.assertIn('"id": "t2"', app.plain_body_text())
                    await pilot.press("escape")
                    await pilot.pause()
                    self.assertFalse(app.detail_open)

                    await pilot.press("tab")
                    await pilot.pause()
                    self.assertIs(app.current_view, View.LEDGER)
                    await pilot.press("shift+tab")
                    await pilot.pause()
                    self.assertIs(app.current_view, View.QUEUE)

                    await pilot.press("2")
                    await pilot.pause()
                    self.assertIs(app.current_view, View.LEDGER)
                    await pilot.press("escape")
                    await pilot.pause()
                    self.assertIs(app.current_view, View.QUEUE)

                    for key, view in (("3", View.COST), ("4", View.PROVIDERS),
                                      ("5", View.STATUS)):
                        await pilot.press(key)
                        await pilot.pause()
                        await pilot.press("enter")
                        await pilot.pause()
                        self.assertTrue(app.detail_open)
                        self.assertIn(
                            f"[detail] {VIEW_LABELS[view]}",
                            app.plain_body_text(),
                        )
                        await pilot.press("escape")
                        await pilot.pause()

            asyncio.run(scenario())

    def test_ledger_scrolls_older_events_and_keeps_selection_visible(self):
        from autopilot.tui import build_app

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save(
                {
                    "repo": "<your-repo>",
                    "tasks": [{"id": "t1", "state": "running", "title": "One"}],
                }
            )
            _write_events(
                state_dir,
                [
                    {
                        "ts": f"2027-01-01T12:00:{index % 60:02d}+00:00",
                        "kind": "progress",
                        "task_id": "t1",
                        "status": "running",
                    }
                    for index in range(60)
                ],
            )

            async def scenario():
                app = build_app(state_dir, refresh_s=0)
                async with app.run_test(size=(120, 40)) as pilot:
                    await pilot.pause()
                    await pilot.press("2")
                    await pilot.pause()
                    self.assertEqual(app._ledger_scroll, 0)
                    self.assertIn(
                        "showing events 11-60 of 60",
                        app.plain_body_text(),
                    )
                    await pilot.press("k")
                    await pilot.pause()
                    self.assertEqual(app._ledger_scroll, 1)
                    self.assertIn(
                        "showing events 10-59 of 60",
                        app.plain_body_text(),
                    )
                    app.selection = 49
                    app._refresh_widgets()
                    await pilot.press("j")
                    await pilot.pause()
                    self.assertEqual(app._ledger_scroll, 0)
                    self.assertIn(
                        "showing events 11-60 of 60",
                        app.plain_body_text(),
                    )

            asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
