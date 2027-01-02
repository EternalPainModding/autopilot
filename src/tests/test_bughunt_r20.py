# SPDX-License-Identifier: Apache-2.0
"""R20 bughunt round: live-run status reporting between tasks.

Plan section: 4 (endless mode / batch loop), 7 (health and run status),
11 (endless transition tests). Covers the findings:

1. The supervisor writes ``status="running"`` with ``current_task=None`` and
   ``running=False`` while idle between batch tasks and between endless
   rounds (the loop is still live). The TUI projection and the headless
   summary treated that as ``idle``: the Status panel showed ``idle``, and
   with no pending rows the STOP/cost-brake controls were hidden even though
   the supervisor is alive and resposible for new work. Fix: one shared
   ``resolved_status`` helper (plus the matching ``health_snapshot`` rule)
   treats the explicit live ``status="running"`` as running, and both
   projections use it so they cannot disagree.

2. ``current_task_id`` documented that an active STOP sentinel wins over a
   stale ``current_task`` but prioritized the explicit value first. Read-only
   projections now return ``None`` for the current task while STOP is active,
   matching the documented semantics and the canonical STOP rewrite.

The first test builds a real state dir with the exact inter-round payload the
supervisor writes; the rest exercise the helper directly.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = str(Path(__file__).resolve().parents[1])
if not sys.path or sys.path[0] != _SRC:
    sys.path.insert(0, _SRC)

from autopilot.cli.headless_summary import summarize_state_dir
from autopilot.core.state import (
    current_task_id,
    health_snapshot,
    resolved_status,
)
from autopilot.tui.views import (
    View,
    control_availability,
    load_projection,
)


def _inter_round_state() -> dict[str, object]:
    """The payload the supervisor writes between endless rounds."""
    return {
        "repo": "/tmp/repo",
        "branch": "experimental",
        "mode": "endless",
        "status": "running",
        "stop_reason": "",
        "current_task": None,
        "running": False,
        "active_pgid": None,
        "tasks": [{"id": "t1", "state": "done", "attempts": 1}],
        "updated_at": "2027-01-02T00:00:00Z",
    }


class ResolvedStatusTests(unittest.TestCase):
    def test_live_running_between_tasks_is_not_idle(self):
        state = _inter_round_state()
        self.assertEqual(resolved_status(state), "running")

    def test_terminal_statuses_still_win_over_idle(self):
        for status in (
            "completed",
            "partial_failure",
            "stopped_after_boundary",
            "stopped",
            "stalled",
            "cost_stopped",
        ):
            with self.subTest(status=status):
                self.assertEqual(
                    resolved_status({"status": status, "tasks": []}),
                    status,
                )

    def test_active_task_wins_over_a_non_terminal_status(self):
        state = {
            "status": "idle",
            "running": False,
            "tasks": [{"id": "t1", "state": "verifying"}],
        }
        self.assertEqual(resolved_status(state), "running")

    def test_stop_sentinel_wins_over_live_status(self):
        state = _inter_round_state()
        self.assertEqual(resolved_status(state, stop_requested=True), "stopped")

    def test_non_mapping_is_idle(self):
        self.assertEqual(resolved_status(None), "idle")
        self.assertEqual(resolved_status([]), "idle")

    def test_missing_tolerated(self):
        self.assertEqual(resolved_status({}), "idle")


class ProjectionStatusTests(unittest.TestCase):
    def test_endless_inter_round_projects_running_and_offers_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            (state_dir / "state.json").write_text(
                json.dumps(_inter_round_state()), encoding="utf-8"
            )
            projection = load_projection(state_dir, env={})
            summary = summarize_state_dir(state_dir)

            self.assertEqual(projection.status, "running")
            self.assertEqual(summary["status"], "running")
            self.assertEqual(summary["health"]["status"], "running")
            self.assertEqual(
                summary["health"]["detail"],
                "run active between tasks or endless rounds",
            )
            self.assertIn(
                "stop", control_availability(View.STATUS, projection)
            )
            self.assertIn(
                "cost_brake",
                control_availability(View.STATUS, projection),
            )

    def test_terminal_state_still_projects_its_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            (state_dir / "state.json").write_text(
                json.dumps(
                    {
                        "repo": "/tmp/repo",
                        "branch": "experimental",
                        "mode": "batch",
                        "status": "completed",
                        "current_task": None,
                        "running": False,
                        "tasks": [{"id": "t1", "state": "done"}],
                    }
                ),
                encoding="utf-8",
            )
            projection = load_projection(state_dir, env={})
            summary = summarize_state_dir(state_dir)
            self.assertEqual(projection.status, "completed")
            self.assertEqual(summary["status"], "completed")
            self.assertNotIn(
                "stop", control_availability(View.STATUS, projection)
            )


class CurrentTaskStopTests(unittest.TestCase):
    def test_stop_sentinel_overrides_stale_current_task(self):
        state = {
            "status": "running",
            "running": True,
            "current_task": "t1",
            "tasks": [{"id": "t1", "state": "running"}],
        }
        self.assertEqual(current_task_id(state, stop_requested=False), "t1")
        self.assertIsNone(current_task_id(state, stop_requested=True))
        health = health_snapshot(state, [], stop_requested=True)
        self.assertIsNone(health["current_task"])
        self.assertIsNone(health["supervisor"]["current_task"])
        # Without the sentinel the authoritative explicit value is used.
        self.assertEqual(
            health_snapshot(state, [])["current_task"], "t1"
        )

    def test_projection_is_null_during_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            (state_dir / "state.json").write_text(
                json.dumps(
                    {
                        "status": "running",
                        "running": True,
                        "current_task": "t1",
                        "tasks": [{"id": "t1", "state": "running"}],
                    }
                ),
                encoding="utf-8",
            )
            (state_dir / "STOP").write_text("operator stop\n", encoding="utf-8")
            projection = load_projection(state_dir, env={})
            summary = summarize_state_dir(state_dir)
            self.assertEqual(projection.status, "stopped")
            self.assertIsNone(projection.current_task)
            self.assertEqual(summary["status"], "stopped")
            self.assertIsNone(summary["current_task"])
            self.assertEqual(summary["health"]["status"], "stopped")