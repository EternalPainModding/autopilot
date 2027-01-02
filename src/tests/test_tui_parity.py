# SPDX-License-Identifier: Apache-2.0
"""TUI projection parity with the headless summary and real state files.

Plan section: 5 (TUI projection parity is a tested property) and section 11
(dashboard parity tests compare output against state/ledger projections).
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

from autopilot.cli.controls import apply_cost_brake, apply_restart_stalled, apply_stop
from autopilot.cli.headless_summary import summarize_state_dir
from autopilot.cli.main import ExitCode, main
from autopilot.core.ledger import Ledger
from autopilot.core.process import (
    PID_FILENAME,
    process_start_ticks,
    write_pid_file,
)
from autopilot.core.state import StateStore
from autopilot.supervision.health import health_payload
from autopilot.tui import (
    VIEW_ORDER,
    View,
    load_projection,
    render_screen,
    render_view,
)

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sample-tasks.yaml"
HAS_TEXTUAL = importlib.util.find_spec("textual") is not None


def _run_cli(argv: list[str], state_dir: Path, extra_env: dict[str, str] | None = None):
    out = io.StringIO()
    err = io.StringIO()
    env = {
        "AUTOPILOT_HOME": str(state_dir),
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
    }
    if extra_env:
        env.update(extra_env)
    with mock.patch.dict(os.environ, env, clear=True):
        with redirect_stdout(out), redirect_stderr(err):
            code = main(argv)
    return code, out.getvalue(), err.getvalue()


class TuiParityTests(unittest.TestCase):
    def test_projection_matches_headless_summary_after_sample_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            code, out, err = _run_cli(
                [
                    "run",
                    "--tasks",
                    str(FIXTURE),
                    "--state-dir",
                    str(state_dir),
                ],
                state_dir,
            )
            self.assertEqual(code, int(ExitCode.PARTIAL_FAILURE), err)
            projection = load_projection(state_dir)
            headless = summarize_state_dir(state_dir)
            self.assertEqual(projection.to_summary(), headless)
            self.assertEqual(headless["status"], "stopped_after_boundary")
            self.assertEqual(
                [(t["id"], t["state"]) for t in headless["tasks"]],
                [("t1", "done"), ("t2", "done"), ("t3", "failed")],
            )
            self.assertEqual(headless["stop_reason"], "stop_after:t3")
            self.assertEqual(headless["cost"]["unknown_count"], 3)
            # CLI output lines agree with the projection summary.
            self.assertIn("t1: done", out)
            self.assertIn("t2: done", out)
            self.assertIn("t3: failed", out)
            self.assertIn("reported_usd:0.0000", out)
            self.assertIn("unknown:3", out)
            self.assertIn("stop_reason=stop_after:t3", out)
            for view in VIEW_ORDER:
                text = render_screen(view, projection)
                self.assertTrue(text.strip())

    def test_projection_matches_headless_with_providers_and_profiles(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            providers = Path(tmp) / "providers.json"
            providers.write_text(
                json.dumps(
                    {
                        "providers": [
                            {
                                "name": "provider-a",
                                "base_url": "http://{env:PROVIDER_HOST}:9000/v1",
                                "api_key_env": "PROVIDER_A_KEY",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            profiles = Path(tmp) / "model_profiles.json"
            profiles.write_text(
                json.dumps(
                    {
                        "profiles": {
                            "profile-a": {
                                "model": "provider-a/model-a",
                                "provider": "provider-a",
                                "source": "vendor documentation",
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            tasks = Path(tmp) / "tasks.yaml"
            tasks.write_text(
                "version: 2\n"
                "defaults:\n"
                "  repo: src/tests/fixtures/demo-repo\n"
                "  branch: experimental\n"
                "  model: profile-a\n"
                "  harness: stub\n"
                "  commit_required: false\n"
                "  verify: false\n"
                "tasks:\n"
                "  - id: t1\n"
                "    title: Profile task\n"
                "    prompt: do\n",
                encoding="utf-8",
            )
            code, _out, err = _run_cli(
                [
                    "run",
                    "--tasks",
                    str(tasks),
                    "--state-dir",
                    str(state_dir),
                    "--providers-config",
                    str(providers),
                    "--model-profiles",
                    str(profiles),
                ],
                state_dir,
                extra_env={
                    "PROVIDER_HOST": "127.0.0.1",
                    "PROVIDER_A_KEY": "secret-value",
                },
            )
            self.assertEqual(code, int(ExitCode.OK), err)
            projection = load_projection(state_dir)
            self.assertEqual(projection.to_summary(), summarize_state_dir(state_dir))
            self.assertEqual(projection.providers[0]["name"], "provider-a")
            self.assertEqual(projection.providers[0]["status"], "configured")
            self.assertEqual(projection.profiles[0]["name"], "profile-a")
            self.assertEqual(projection.profiles[0]["source"], "vendor documentation")
            rendered = render_screen(VIEW_ORDER[3], projection)
            self.assertIn("provider-a", rendered)
            self.assertIn("profile-a", rendered)
            self.assertNotIn("secret-value", rendered)

    def test_mid_state_parity_including_stall_and_stop_controls(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save(
                {
                    "repo": "<your-repo>",
                    "branch": "experimental",
                    "mode": "endless",
                    "status": "running",
                    "running": True,
                    "current_task": "t1",
                    "stop_after": "t2",
                    "tasks": [
                        {
                            "id": "t1",
                            "state": "running",
                            "attempts": 1,
                            "title": "Active",
                            "model_used": "provider-a/model-a",
                        },
                        {
                            "id": "t2",
                            "state": "pending",
                            "attempts": 0,
                            "title": "Next",
                        },
                    ],
                }
            )
            ledger = Ledger(StateStore(state_dir).ledger_path)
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
            projection = load_projection(state_dir)
            self.assertEqual(projection.to_summary(), summarize_state_dir(state_dir))
            self.assertEqual(projection.status, "running")
            self.assertEqual(projection.current_task, "t1")
            self.assertEqual(projection.mode, "endless")
            self.assertEqual(projection.stop_after, "t2")
            self.assertEqual(projection.providers[0]["name"], "provider-a")
            self.assertEqual(projection.profiles[0]["name"], "profile-a")
            self.assertIn("t1", render_view(VIEW_ORDER[0], projection))

            apply_stop(state_dir, "operator pause")
            self.assertEqual(
                load_projection(state_dir).to_summary(),
                summarize_state_dir(state_dir),
            )
            apply_cost_brake(state_dir, "burn")
            self.assertEqual(
                load_projection(state_dir).to_summary(),
                summarize_state_dir(state_dir),
            )

    def test_endless_phase_summary_parity(self):
        # Regression: state.json persists the endless phase outcome, but the
        # headless/TUI summaries dropped it, so the end reason and counts were
        # invisible outside the subprocess report.
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            StateStore(state_dir).save(
                {
                    "repo": "<your-repo>",
                    "branch": "experimental",
                    "mode": "endless",
                    "status": "completed",
                    "running": False,
                    "endless_phase": {
                        "ran": True,
                        "end_reason": "max_rounds",
                        "rounds": 3,
                        "failures": 0,
                    },
                    "tasks": [],
                }
            )
            projection = load_projection(state_dir)
            summary = summarize_state_dir(state_dir)
            self.assertEqual(projection.to_summary(), summary)
            self.assertEqual(summary["endless_phase"]["end_reason"], "max_rounds")
            self.assertEqual(summary["endless_phase"]["rounds"], 3)
            self.assertEqual(summary["endless_phase"]["failures"], 0)
            # Empty dict must stay an empty dict on both sides (parity).
            StateStore(state_dir).save(
                {
                    "repo": "<your-repo>",
                    "branch": "experimental",
                    "mode": "endless",
                    "status": "completed",
                    "running": False,
                    "endless_phase": {},
                    "tasks": [],
                }
            )
            empty_summary = summarize_state_dir(state_dir)
            self.assertEqual(load_projection(state_dir).to_summary(), empty_summary)
            self.assertEqual(empty_summary["endless_phase"], {})

    def test_endless_phase_visible_in_status_view(self):
        # Regression: state.json carries the endless phase outcome, but the
        # TUI Status view never rendered it, so the end reason and counts were
        # invisible in the operator UI (only in the headless summary/ledger).
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            StateStore(state_dir).save(
                {
                    "repo": "<your-repo>",
                    "branch": "experimental",
                    "mode": "endless",
                    "status": "completed",
                    "running": False,
                    "endless_phase": {
                        "ran": True,
                        "end_reason": "max_consecutive_failures",
                        "rounds": 4,
                        "failures": 7,
                        "stopped": False,
                    },
                    "tasks": [],
                }
            )
            projection = load_projection(state_dir)
            text = render_view(View.STATUS, projection)
            self.assertIn("endless_end_reason", text)
            self.assertIn("max_consecutive_failures", text)
            self.assertTrue(
                any(
                    "endless_rounds" in line and line.rstrip().endswith(": 4")
                    for line in text.splitlines()
                )
            )
            self.assertTrue(
                any(
                    "endless_failures" in line
                    and line.rstrip().endswith(": 7")
                    for line in text.splitlines()
                )
            )
            # No phase persisted: the section must stay absent (no faux data).
            StateStore(state_dir).save(
                {
                    "repo": "<your-repo>",
                    "branch": "experimental",
                    "mode": "endless",
                    "status": "running",
                    "running": True,
                    "tasks": [],
                }
            )
            plain = render_view(View.STATUS, load_projection(state_dir))
            self.assertNotIn("endless_end_reason", plain)

    def test_read_only_projections_show_tasks_stored_as_mapping(self):
        # State.json normally stores a list, but sanitize_state accepts a
        # mapping keyed by task id (older/hand-edited shape) and flattens it on
        # the next write. Read-only projections dropped those tasks entirely,
        # so the TUI said "No tasks yet" and the queue was empty.
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            (state_dir / "state.json").write_text(
                json.dumps(
                    {
                        "repo": "r",
                        "branch": "experimental",
                        "mode": "batch",
                        "status": "running",
                        "running": True,
                        # No current_task: the active task must be resolved
                        # from the mapping, not just echoed from state.
                        "tasks": {
                            "t1": {
                                "id": "t1",
                                "state": "running",
                                "attempts": 1,
                                "title": "First",
                            },
                            "t2": {
                                "id": "t2",
                                "state": "pending",
                                "attempts": 0,
                                "title": "Second",
                            },
                        },
                    }
                ),
                encoding="utf-8",
            )
            # A live leader makes the health projection unambiguous. Write the current
            # PID file format (with start ticks): a bare integer cannot be tied
            # to a process and must not be trusted as leader identity.
            write_pid_file(
                state_dir / PID_FILENAME,
                {
                    "pid": os.getpid(),
                    "start_ticks": process_start_ticks(os.getpid()),
                },
            )
            summary = summarize_state_dir(state_dir)
            self.assertEqual(summary["status"], "running")
            self.assertEqual(summary["current_task"], "t1")
            self.assertEqual(
                [(t["id"], t["state"], t["title"]) for t in summary["tasks"]],
                [("t1", "running", "First"), ("t2", "pending", "Second")],
            )
            projection = load_projection(state_dir)
            self.assertEqual(
                [(t["id"], t["state"]) for t in projection.tasks],
                [("t1", "running"), ("t2", "pending")],
            )
            self.assertIn("First", render_view(View.QUEUE, projection))
            payload = health_payload(state_dir)
            self.assertEqual(payload["status"], "running")
            self.assertEqual(payload["issues"], [])
            self.assertTrue(payload["supervisor"]["leader_alive"])
            # The projection resolves the same active task from the mapping.
            self.assertEqual(load_projection(state_dir).current_task, "t1")
            # After a STOP the sentinel wins over stale "running" rows, in
            # both projections, even when the tasks were stored as a mapping.
            apply_stop(state_dir, "operator pause")
            self.assertIsNone(load_projection(state_dir).current_task)
            self.assertIsNone(
                summarize_state_dir(state_dir)["current_task"]
            )

    def test_restart_stalled_parity_after_control(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save(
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
            ledger = Ledger(StateStore(state_dir).ledger_path)
            ledger.append(
                "stall_detected",
                task_id="t1",
                policy="end_run",
                window_s=10,
                empty_windows=1,
                pgid=999,
            )
            ledger.append("stall_end_run", task_id="t1", reason="stall:t1")
            before = load_projection(state_dir).to_summary()
            self.assertEqual(before, summarize_state_dir(state_dir))
            self.assertTrue(before["stall"]["detected"])
            result = apply_restart_stalled(state_dir, "retry")
            self.assertTrue(result.ok, result.message)
            after = load_projection(state_dir).to_summary()
            self.assertEqual(after, summarize_state_dir(state_dir))
            self.assertFalse(after["stall"]["detected"])
            self.assertTrue(after["stall"]["cleared"])
            self.assertEqual(after["tasks"][0]["state"], "ready")

    def test_headless_summary_is_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save(
                {"repo": "<your-repo>", "tasks": [{"id": "t1", "state": "done"}]}
            )
            Ledger(StateStore(state_dir).ledger_path).append(
                "completed", task_id="t1"
            )
            before = {
                name: (state_dir / name).read_bytes()
                for name in ("state.json", "ledger.jsonl")
            }
            summarize_state_dir(state_dir)
            load_projection(state_dir)
            after = {
                name: (state_dir / name).read_bytes()
                for name in ("state.json", "ledger.jsonl")
            }
            self.assertEqual(before, after)


@unittest.skipUnless(HAS_TEXTUAL, "textual is not installed")
class TextualParityTests(unittest.TestCase):
    def test_textual_widgets_match_pure_projection_for_every_view(self):
        from autopilot.tui import build_app, render_header
        from textual.widgets import Static

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            code, _out, err = _run_cli(
                ["run", "--tasks", str(FIXTURE), "--state-dir", str(state_dir)],
                state_dir,
            )
            self.assertEqual(code, int(ExitCode.PARTIAL_FAILURE), err)
            projection = load_projection(state_dir)

            async def scenario():
                app = build_app(state_dir, refresh_s=0)
                async with app.run_test(size=(140, 45)) as pilot:
                    await pilot.pause()
                    for key, view in zip("12345", VIEW_ORDER):
                        await pilot.press(key)
                        await pilot.pause()
                        self.assertEqual(
                            app.plain_header_text(),
                            render_header(projection),
                        )
                        self.assertEqual(
                            app.plain_body_text(),
                            render_view(view, projection, selection=0),
                        )
                        self.assertIn(
                            "repo=",
                            str(app.query_one("#header", Static).content),
                        )
                        self.assertEqual(app.projection.to_summary(), summarize_state_dir(state_dir))

            asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
