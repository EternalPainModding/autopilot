# SPDX-License-Identifier: Apache-2.0
"""TUI control tests: STOP, cost brake, restart via the shared policy path.

Plan section: 4 (controls go through the same policy engine as the CLI; no
TUI-side shortcuts) and section 11 (policy-control tests).
"""

from __future__ import annotations

import asyncio
import importlib.util
import io
import json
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

from autopilot.cli.controls import (
    OperatorControls,
    apply_cost_brake,
    apply_restart_stalled,
    apply_stop,
)
from autopilot.cli.main import ExitCode, main
from autopilot.core.ledger import Ledger
from autopilot.core.policy import Policy
from autopilot.core.state import StateStore
from autopilot.tui import load_projection

HAS_TEXTUAL = importlib.util.find_spec("textual") is not None


def _seed_running(state_dir: Path) -> None:
    StateStore(state_dir).save(
        {
            "repo": "<your-repo>",
            "branch": "experimental",
            "mode": "batch",
            "status": "running",
            "running": True,
            "current_task": "t1",
            "tasks": [
                {"id": "t1", "state": "running", "attempts": 1, "title": "One"},
                {"id": "t2", "state": "pending", "attempts": 0, "title": "Two"},
            ],
        }
    )
    Ledger(StateStore(state_dir).ledger_path).append(
        "start", task_id="t1", attempt=1, model="provider-a/model-a"
    )


def _seed_stalled(state_dir: Path) -> None:
    StateStore(state_dir).save(
        {
            "repo": "<your-repo>",
            "branch": "experimental",
            "mode": "batch",
            "status": "stalled",
            "stop_reason": "stall:t1",
            "running": False,
            "current_task": None,
            "tasks": [
                {
                    "id": "t1",
                    "state": "failed",
                    "attempts": 1,
                    "title": "Stalled task",
                    "last_error": "harness_failed:stall: no activity for 2 x 5s",
                    "lease_owner": "supervisor",
                    "leased_at": 10.0,
                    "lease_expires_at": 20.0,
                }
            ],
        }
    )
    ledger = Ledger(StateStore(state_dir).ledger_path)
    ledger.append(
        "stall_detected",
        task_id="t1",
        policy="end_run",
        window_s=5,
        empty_windows=2,
        pgid=4242,
        last_activity_reason="output",
    )
    ledger.append("stall_action", task_id="t1", policy="end_run")
    ledger.append(
        "stall_process_group_stopped",
        task_id="t1",
        pgid=4242,
        policy="end_run",
    )
    ledger.append("stall_end_run", task_id="t1", reason="stall:t1")
    ledger.append(
        "stall_state_cleared",
        task_id="t1",
        lease_cleared=True,
        task_state="failed",
        last_error="harness_failed:stall: no activity for 2 x 5s",
    )


def _normalize_events(path: Path) -> list[dict]:
    events = []
    for event in Ledger(path).read_all():
        copy = dict(event)
        copy.pop("ts", None)
        events.append(copy)
    return events


def _run_cli(argv: list[str], state_dir: Path) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    env = {
        "AUTOPILOT_HOME": str(state_dir),
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
    }
    with mock.patch.dict(os.environ, env, clear=True):
        with redirect_stdout(out), redirect_stderr(err):
            code = main(argv)
    return code, out.getvalue(), err.getvalue()


class TuiControlTests(unittest.TestCase):
    def test_tui_stop_matches_cli_stop_state_and_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            cli_dir = Path(tmp) / "cli"
            tui_dir = Path(tmp) / "tui"
            _seed_running(cli_dir)
            _seed_running(tui_dir)
            code, out, err = _run_cli(
                ["stop", "--state-dir", str(cli_dir), "--reason", "maintenance"],
                cli_dir,
            )
            self.assertEqual(code, int(ExitCode.OK), err)
            self.assertIn("STOP requested", out)
            result = OperatorControls(tui_dir).stop("maintenance")
            self.assertTrue(result.ok)
            cli_state = json.loads((cli_dir / "state.json").read_text(encoding="utf-8"))
            tui_state = json.loads((tui_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(cli_state, tui_state)
            self.assertEqual(cli_state["status"], "stopped")
            self.assertEqual(cli_state["stop_reason"], "maintenance")
            self.assertFalse(cli_state["running"])
            self.assertIsNone(cli_state["current_task"])
            self.assertTrue((cli_dir / "STOP").exists())
            self.assertTrue((tui_dir / "STOP").exists())
            self.assertEqual(
                _normalize_events(cli_dir / "ledger.jsonl"),
                _normalize_events(tui_dir / "ledger.jsonl"),
            )
            events = Ledger(tui_dir / "ledger.jsonl").read_all()
            stops = [e for e in events if e["kind"] == "stop"]
            self.assertEqual(stops[-1]["reason"], "maintenance")

    def test_cost_brake_cli_and_tui_parity(self):
        with tempfile.TemporaryDirectory() as tmp:
            cli_dir = Path(tmp) / "cli"
            tui_dir = Path(tmp) / "tui"
            _seed_running(cli_dir)
            _seed_running(tui_dir)
            code, out, err = _run_cli(
                ["cost-brake", "--state-dir", str(cli_dir), "--reason", "burn"],
                cli_dir,
            )
            self.assertEqual(code, int(ExitCode.OK), err)
            self.assertIn("cost brake engaged", out)
            result = OperatorControls(tui_dir).cost_brake("burn")
            self.assertTrue(result.ok)
            cli_state = json.loads((cli_dir / "state.json").read_text(encoding="utf-8"))
            tui_state = json.loads((tui_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(cli_state, tui_state)
            self.assertEqual(cli_state["status"], "cost_stopped")
            self.assertEqual(cli_state["stop_reason"], "cost_brake:burn")
            self.assertTrue((tui_dir / "STOP").exists())
            self.assertIn(
                "cost_brake:burn", (tui_dir / "STOP").read_text(encoding="utf-8")
            )
            kinds = [e["kind"] for e in Ledger(tui_dir / "ledger.jsonl").read_all()]
            self.assertIn("cost_stop", kinds)
            self.assertIn("stop", kinds)
            self.assertEqual(
                _normalize_events(cli_dir / "ledger.jsonl"),
                _normalize_events(tui_dir / "ledger.jsonl"),
            )
            projection = load_projection(tui_dir)
            self.assertEqual(projection.status, "stopped")
            self.assertTrue(projection.stop_requested)

    def test_restart_stalled_requeues_task_and_matches_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            cli_dir = Path(tmp) / "cli"
            tui_dir = Path(tmp) / "tui"
            _seed_stalled(cli_dir)
            _seed_stalled(tui_dir)
            code, out, err = _run_cli(
                [
                    "restart-stalled",
                    "--state-dir",
                    str(cli_dir),
                    "--reason",
                    "operator retry",
                ],
                cli_dir,
            )
            self.assertEqual(code, int(ExitCode.OK), err)
            self.assertIn("restarted stalled task t1", out)
            result = OperatorControls(tui_dir).restart_stalled("operator retry")
            self.assertTrue(result.ok, result.message)
            self.assertEqual(result.task_id, "t1")
            cli_state = json.loads((cli_dir / "state.json").read_text(encoding="utf-8"))
            tui_state = json.loads((tui_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(cli_state, tui_state)
            task = tui_state["tasks"][0]
            self.assertEqual(task["state"], "ready")
            self.assertIsNone(task["last_error"])
            self.assertIsNone(task["lease_owner"])
            self.assertEqual(tui_state["status"], "ready")
            self.assertIsNone(tui_state["stop_reason"])
            self.assertFalse(tui_state["running"])
            events = Ledger(tui_dir / "ledger.jsonl").read_all()
            kinds = [e["kind"] for e in events]
            self.assertIn("task_transition", kinds)
            self.assertIn("stall_restart", kinds)
            restart = [e for e in events if e["kind"] == "stall_restart"][-1]
            self.assertEqual(restart["old_state"], "failed")
            self.assertEqual(restart["new_state"], "ready")
            self.assertEqual(restart["pgid"], 4242)
            self.assertNotIn("commit", kinds)
            self.assertNotIn("verify_failed", kinds)
            self.assertEqual(
                _normalize_events(cli_dir / "ledger.jsonl"),
                _normalize_events(tui_dir / "ledger.jsonl"),
            )
            projection = load_projection(tui_dir)
            self.assertFalse(projection.stall["detected"])
            self.assertTrue(projection.stall["cleared"])
            self.assertEqual(projection.tasks[0]["state"], "ready")

    def test_restart_refused_when_stop_active(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_stalled(state_dir)
            StateStore(state_dir).request_stop("operator")
            before_state = (state_dir / "state.json").read_text(encoding="utf-8")
            before_ledger = (state_dir / "ledger.jsonl").read_text(encoding="utf-8")
            result = apply_restart_stalled(state_dir)
            self.assertFalse(result.ok)
            self.assertIn("stop_active", result.message)
            self.assertEqual(
                (state_dir / "state.json").read_text(encoding="utf-8"), before_state
            )
            self.assertEqual(
                (state_dir / "ledger.jsonl").read_text(encoding="utf-8"), before_ledger
            )

    def test_restart_refused_after_cost_brake_and_without_stall(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_stalled(state_dir)
            apply_cost_brake(state_dir, "burn")
            result = apply_restart_stalled(state_dir)
            self.assertFalse(result.ok)
            self.assertIn("refused", result.message)
            self.assertIn("stop_active", result.message)

            clean_dir = Path(tmp) / "clean"
            _seed_running(clean_dir)
            result = apply_restart_stalled(clean_dir)
            self.assertFalse(result.ok)
            self.assertIn("no_stalled_task", result.message)

    def test_policy_gate_fails_closed(self):
        policy = Policy()
        self.assertEqual(
            policy.restart_stalled_allowed({}, stop_requested=True, stalled=True),
            (False, "stop_active"),
        )
        self.assertEqual(
            policy.restart_stalled_allowed(
                {"status": "cost_stopped"}, stop_requested=False, stalled=True
            ),
            (False, "cost_brake_active"),
        )
        self.assertEqual(
            policy.restart_stalled_allowed({}, stop_requested=False, stalled=False),
            (False, "no_stalled_task"),
        )
        self.assertEqual(
            policy.restart_stalled_allowed({}, stop_requested=False, stalled=True),
            (True, ""),
        )

    def test_stop_control_does_not_clear_existing_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_running(state_dir)
            result = apply_stop(state_dir, "operator stop")
            self.assertTrue(result.ok)
            state = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(len(state["tasks"]), 2)
            self.assertEqual(state["tasks"][0]["id"], "t1")


@unittest.skipUnless(HAS_TEXTUAL, "textual is not installed")
class TextualControlKeyTests(unittest.TestCase):
    def test_keypress_stop_cost_brake_restart_call_policy_controls(self):
        from autopilot.tui import build_app
        from textual.widgets import Static

        with tempfile.TemporaryDirectory() as tmp:
            stop_dir = Path(tmp) / "stop"
            brake_dir = Path(tmp) / "brake"
            restart_dir = Path(tmp) / "restart"
            _seed_running(stop_dir)
            _seed_running(brake_dir)
            _seed_stalled(restart_dir)

            async def press_action(state_dir: Path, key: str):
                app = build_app(
                    state_dir,
                    refresh_s=0,
                    controller=OperatorControls(state_dir),
                )
                async with app.run_test(size=(120, 40)) as pilot:
                    await pilot.pause()
                    await pilot.press(key)
                    await pilot.pause()
                    return (
                        app,
                        str(app.query_one("#header", Static).content),
                        str(app.query_one("#status", Static).content),
                        str(app.query_one("#body", Static).content),
                    )

            async def scenario():
                _app, header, status, body = await press_action(stop_dir, "s")
                self.assertIn("STOP requested", status)
                self.assertTrue((stop_dir / "STOP").exists())
                state = json.loads((stop_dir / "state.json").read_text(encoding="utf-8"))
                self.assertEqual(state["status"], "stopped")
                self.assertIn("STOP=active", header)
                self.assertIn("[1] Batch/Queue", body)

                _app, _header, status, _body = await press_action(brake_dir, "b")
                self.assertIn("cost brake engaged", status)
                state = json.loads((brake_dir / "state.json").read_text(encoding="utf-8"))
                self.assertEqual(state["status"], "cost_stopped")
                self.assertTrue((brake_dir / "STOP").exists())

                _app, _header, status, _body = await press_action(restart_dir, "r")
                self.assertIn("restarted stalled task t1", status)
                state = json.loads(
                    (restart_dir / "state.json").read_text(encoding="utf-8")
                )
                self.assertEqual(state["tasks"][0]["state"], "ready")
                self.assertFalse(_app.projection.stall["detected"])

            asyncio.run(scenario())

    def test_controls_unavailable_without_injected_controller(self):
        from autopilot.tui import build_app
        from textual.widgets import Static

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _seed_running(state_dir)

            async def scenario():
                app = build_app(state_dir, refresh_s=0)
                async with app.run_test(size=(120, 40)) as pilot:
                    await pilot.pause()
                    await pilot.press("s")
                    await pilot.pause()
                    self.assertIn(
                        "controls unavailable",
                        str(app.query_one("#status", Static).content),
                    )
                    self.assertFalse((state_dir / "STOP").exists())

            asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
