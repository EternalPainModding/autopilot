# SPDX-License-Identifier: Apache-2.0
"""R26 bughunt round: health projections for corrupt/terminal states.

Plan section: 7 (health and run status), 11 (dashboard parity tests).
Covers two consistency bugs found by the R26 bug hunt:

1. A corrupt (``state.json`` is not a JSON object) state directory made both
   the headless summary and the TUI projection report a healthy idle run:
   ``state_unreadable`` existed only in ``autopilot health``, and the TUI's
   ``state_error`` was dropped by ``Projection.to_summary()``. Read-only
   projections now degrade explicitly, matching ``health_payload``, and leave
   the corrupt file untouched (read-only, no quarantine).
2. A run explicitly ended by a stall or cost brake (``status`` ``stalled`` or
   ``cost_stopped`` with no active task) projected a healthy idle health.
   ``health_snapshot`` now treats those terminal run-end statuses as degraded
   (not ready) while an active task still wins (running), and STOP still wins
   (stopped).

The completed-run case stays idle/ready: the supervisor finished cleanly.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = str(Path(__file__).resolve().parents[1])
if not sys.path or sys.path[0] != _SRC:
    sys.path.insert(0, _SRC)

from autopilot.cli.headless_summary import summarize_state_dir
from autopilot.core.state import health_snapshot
from autopilot.supervision.health import health_payload
from autopilot.tui.views import load_projection


def _write_state(state_dir: Path, **overrides: object) -> None:
    state = {
        "repo": "/tmp/repo",
        "branch": "experimental",
        "mode": "batch",
        "status": "idle",
        "current_task": None,
        "running": False,
        "tasks": [],
        "updated_at": "2027-01-02T00:00:00Z",
    }
    state.update(overrides)
    (state_dir / "state.json").write_text(
        json.dumps(state), encoding="utf-8"
    )


class CorruptStateProjectionTests(unittest.TestCase):
    def test_corrupt_state_degrades_both_projections_and_health(self):
        bad = "{not json"
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            (state_dir / "state.json").write_text(bad, encoding="utf-8")

            summary = summarize_state_dir(state_dir)
            projection = load_projection(state_dir, env={}).to_summary()
            payload = health_payload(state_dir)

            self.assertEqual(summary["status"], "degraded")
            self.assertEqual(summary["health"]["status"], "degraded")
            self.assertFalse(summary["health"]["ready"])
            self.assertIn("state_unreadable", summary["health"]["issues"])
            self.assertIn("degraded", summary["health"]["issues"])
            # The TUI and the headless summary must not disagree.
            self.assertEqual(projection, summary)
            # The health endpoint agrees, including its liveness/ready flag.
            self.assertEqual(payload["status"], "degraded")
            self.assertFalse(payload["ready"])
            self.assertIn("state_unreadable", payload["issues"])

    def test_non_object_state_json_degrades_both_projections(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            (state_dir / "state.json").write_text("[1, 2]", encoding="utf-8")
            summary = summarize_state_dir(state_dir)
            projection = load_projection(state_dir, env={}).to_summary()
            self.assertEqual(summary["status"], "degraded")
            self.assertEqual(summary["health"]["status"], "degraded")
            self.assertFalse(summary["health"]["ready"])
            self.assertIn("state_unreadable", summary["health"]["issues"])
            self.assertEqual(projection, summary)

    def test_corrupt_state_is_left_untouched_and_read_only(self):
        corrupt = '{"status": "running", broken'
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            (state_dir / "state.json").write_text(corrupt, encoding="utf-8")
            # Snapshot before/after bytes: projections must not quarantine or
            # rewrite a state file they only read.
            before = (state_dir / "state.json").read_bytes()
            summary = summarize_state_dir(state_dir)
            projection = load_projection(state_dir, env={}).to_summary()
            after = (state_dir / "state.json").read_bytes()
            self.assertEqual(before, after)
            self.assertEqual(summary["status"], "degraded")
            self.assertEqual(projection, summary)

    def test_missing_state_still_projects_idle(self):
        with tempfile.TemporaryDirectory() as tmp:
            summary = summarize_state_dir(Path(tmp))
            projection = load_projection(Path(tmp), env={}).to_summary()
            self.assertEqual(summary["status"], "idle")
            self.assertEqual(projection, summary)


class TerminalRunStatusHealthTests(unittest.TestCase):
    def _projection(self, state_dir: Path):
        return load_projection(state_dir, env={}).to_summary()

    def test_cost_stopped_without_active_task_is_degraded(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _write_state(
                state_dir,
                status="cost_stopped",
                stop_reason="cost_cap:t1",
                tasks=[{"id": "t1", "state": "blocked", "attempts": 2}],
            )
            summary = summarize_state_dir(state_dir)
            projection = self._projection(state_dir)
            payload = health_payload(state_dir)

            self.assertEqual(summary["status"], "cost_stopped")
            self.assertEqual(projection["status"], "cost_stopped")
            self.assertEqual(summary["health"]["status"], "degraded")
            self.assertFalse(summary["health"]["ready"])
            self.assertIn("terminal_run_status", summary["health"]["issues"])
            self.assertEqual(projection, summary)
            self.assertEqual(payload["status"], "degraded")
            self.assertFalse(payload["ready"])
            self.assertIn("terminal_run_status", payload["issues"])

    def test_stalled_without_active_task_is_degraded(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _write_state(
                state_dir,
                status="stalled",
                stop_reason="stall:t1",
                tasks=[{"id": "t1", "state": "blocked", "attempts": 1}],
            )
            summary = summarize_state_dir(state_dir)
            self.assertEqual(summary["status"], "stalled")
            self.assertEqual(summary["health"]["status"], "degraded")
            self.assertFalse(summary["health"]["ready"])
            self.assertIn("terminal_run_status", summary["health"]["issues"])

    def test_active_task_wins_over_terminal_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _write_state(
                state_dir,
                status="cost_stopped",
                stop_reason="cost_cap:t1",
                current_task="t1",
                running=True,
                tasks=[{"id": "t1", "state": "running", "attempts": 1}],
            )
            _live_supervisor_pid(state_dir)
            summary = summarize_state_dir(state_dir)
            health = health_snapshot(_state_of(state_dir), [])
            self.assertEqual(health["status"], "running")
            self.assertNotIn("terminal_run_status", health["issues"])
            self.assertEqual(summary["health"]["status"], "running")
            self.assertTrue(summary["health"]["ready"])
            payload = health_payload(state_dir)
            self.assertEqual(payload["status"], "running")
            self.assertTrue(payload["ready"])
            self.assertNotIn("terminal_run_status", payload["issues"])

    def test_stop_wins_over_terminal_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _write_state(
                state_dir,
                status="cost_stopped",
                tasks=[{"id": "t1", "state": "blocked"}],
            )
            (state_dir / "STOP").write_text("operator stop\n", encoding="utf-8")
            summary = summarize_state_dir(state_dir)
            health = health_snapshot(
                _state_of(state_dir), [], stop_requested=True
            )
            self.assertEqual(summary["health"]["status"], "stopped")
            self.assertFalse(summary["health"]["ready"])
            self.assertIn("stop_active", health["issues"])

    def test_completed_run_stays_idle_and_ready(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _write_state(
                state_dir,
                status="completed",
                tasks=[{"id": "t1", "state": "done"}],
            )
            summary = summarize_state_dir(state_dir)
            self.assertEqual(summary["status"], "completed")
            self.assertEqual(summary["health"]["status"], "idle")
            self.assertTrue(summary["health"]["ready"])
            self.assertNotIn("terminal_run_status", summary["health"]["issues"])


def _state_of(state_dir: Path) -> dict:
    return json.loads((state_dir / "state.json").read_text(encoding="utf-8"))


def _live_supervisor_pid(state_dir: Path) -> None:
    """Pin a supervisor.pid to this test process so liveness checks pass."""
    from autopilot.core.process import PID_FILENAME, process_start_ticks, write_pid_file

    write_pid_file(
        state_dir / PID_FILENAME,
        {"pid": os.getpid(), "start_ticks": process_start_ticks(os.getpid())},
    )


if __name__ == "__main__":
    unittest.main()