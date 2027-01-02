# SPDX-License-Identifier: Apache-2.0
"""TUI projection/keymap and CLI skeleton tests.

Plan section: 4 (terminal UI, headless exit codes) and section 5 (TUI is a
read-only projection of state/ledger).
"""

from __future__ import annotations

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

import autopilot
from autopilot.cli.main import ExitCode, main
from autopilot.core.ledger import Ledger
from autopilot.core.state import StateStore
from autopilot.tui import (
    BANNER,
    KEYMAP,
    VIEW_ORDER,
    View,
    footer_hints,
    load_projection,
    render_screen,
    render_view,
)


class TuiProjectionTests(unittest.TestCase):
    def test_package_version(self):
        self.assertIsInstance(autopilot.__version__, str)
        self.assertTrue(autopilot.__version__)

    def test_five_views_and_numbered_keymap(self):
        self.assertEqual(len(VIEW_ORDER), 5)
        expected = [View.QUEUE, View.LEDGER, View.COST, View.PROVIDERS, View.STATUS]
        self.assertEqual(list(VIEW_ORDER), expected)
        for index, view in enumerate(expected, start=1):
            self.assertEqual(KEYMAP.view_for_key(str(index)), view)
            self.assertEqual(KEYMAP.resolve(str(index), View.QUEUE), ("show_view", view))

    def test_tab_and_shift_tab_cycle(self):
        self.assertEqual(KEYMAP.resolve("tab", View.QUEUE), ("cycle", View.LEDGER))
        self.assertEqual(KEYMAP.resolve("tab", View.STATUS), ("cycle", View.QUEUE))
        self.assertEqual(
            KEYMAP.resolve("shift+tab", View.QUEUE), ("cycle", View.STATUS)
        )
        self.assertEqual(KEYMAP.resolve("?", View.COST), ("help", View.COST))
        self.assertEqual(KEYMAP.resolve("escape", View.COST), ("back", View.COST))
        self.assertEqual(KEYMAP.resolve("q", View.COST), ("quit", View.COST))
        self.assertEqual(KEYMAP.resolve("z", View.COST), ("noop", View.COST))

    def test_footer_hints_generated_from_keymap(self):
        hints = footer_hints(View.COST)
        for key in ("1", "2", "3", "4", "5", "tab", "q"):
            self.assertIn(f"{key}:", hints)
        self.assertIn("*Run & Cost", hints)
        self.assertIn("Key bindings", "\n".join(KEYMAP.help_lines()))

    def test_projection_is_read_only_and_renders_all_views(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            store = StateStore(state_dir)
            store.save(
                {
                    "repo": "<your-repo>",
                    "branch": "experimental",
                    "mode": "batch",
                    "providers": [{"name": "provider-a", "status": "configured"}],
                    "tasks": [
                        {"id": "t1", "state": "running", "attempts": 1, "title": "one"},
                        {"id": "t2", "state": "pending", "attempts": 0, "title": "two"},
                    ],
                }
            )
            ledger = Ledger(store.ledger_path)
            ledger.append("cost", task_id="t1", amount_usd=0.25, cost_kind="reported")
            ledger.append("task_transition", task_id="t1", old="ready", new="running")

            projection = load_projection(state_dir)
            self.assertEqual(projection.status, "running")
            self.assertEqual(projection.repo, "<your-repo>")
            self.assertEqual(len(projection.tasks), 2)
            self.assertEqual(projection.cost["reported_usd"], 0.25)
            self.assertEqual(projection.providers[0]["name"], "provider-a")
            self.assertFalse(projection.banner_enabled)

            for view in VIEW_ORDER:
                with self.subTest(view=view):
                    rendered = render_view(view, projection)
                    self.assertTrue(rendered.strip())

            screen = render_screen(View.QUEUE, projection, status_message="testing")
            self.assertIn("repo=<your-repo>", screen)
            self.assertIn("-- testing --", screen)
            self.assertIn("1:*Batch/Queue", screen)
            self.assertNotIn(BANNER, screen)

            screen_banner = render_screen(
                View.QUEUE,
                load_projection(state_dir, banner=True),
                help_open=True,
            )
            self.assertIn(BANNER, screen_banner)
            self.assertIn("Key bindings", screen_banner)

    def test_corrupt_state_not_modified_by_tui_reader(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            state_path = state_dir / "state.json"
            state_path.write_text("{broken", encoding="utf-8")
            projection = load_projection(state_dir)
            self.assertEqual(projection.tasks, [])
            self.assertEqual(projection.status, "degraded")
            self.assertEqual(projection.health["status"], "degraded")
            self.assertFalse(projection.health["ready"])
            self.assertIn("state_unreadable", projection.health["issues"])
            self.assertTrue(state_path.exists())
            self.assertEqual(state_path.read_text(encoding="utf-8"), "{broken")

    def test_stop_file_sets_stopped_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).request_stop("operator")
            projection = load_projection(state_dir)
            self.assertTrue(projection.stop_requested)
            self.assertEqual(projection.status, "stopped")


class CliTests(unittest.TestCase):
    def _run(self, argv: list[str], env_home: str):
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"AUTOPILOT_HOME": env_home}, clear=False):
            with redirect_stdout(out), redirect_stderr(err):
                code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_exit_codes_are_distinct(self):
        values = [code.value for code in ExitCode]
        self.assertEqual(len(values), len(set(values)))
        self.assertEqual(ExitCode.OK.value, 0)
        self.assertEqual(ExitCode.CONFIG_ERROR.value, 2)
        self.assertEqual(ExitCode.STOP.value, 4)

    def test_run_dry_run_with_tasks_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks = Path(tmp) / "tasks.yaml"
            tasks.write_text(
                "defaults:\n"
                "  repo: <your-repo>\n"
                "  branch: experimental\n"
                "tasks:\n"
                "  - id: t1\n"
                "    title: First\n"
                "    prompt: do work\n"
                "  - id: t2\n"
                "    title: Second\n"
                "    deps: [t1]\n",
                encoding="utf-8",
            )
            code, out, err = self._run(
                ["run", "--dry-run", "--tasks", str(tasks)], tmp
            )
            self.assertEqual(code, 0, err)
            self.assertIn("t1: ready", out)
            self.assertIn("t2: pending", out)

    def test_run_without_tasks_file_is_config_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("pathlib.Path.exists", return_value=False):
                code, _out, err = self._run(["run", "--dry-run"], tmp)
            self.assertEqual(code, int(ExitCode.CONFIG_ERROR))
            self.assertIn("no tasks file", err)

    def test_run_missing_explicit_tasks_is_config_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _out, err = self._run(
                ["run", "--dry-run", "--tasks", str(Path(tmp) / "missing.yaml")], tmp
            )
            self.assertEqual(code, int(ExitCode.CONFIG_ERROR))
            self.assertIn("configuration error", err)

    def test_run_invalid_yaml_is_config_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks = Path(tmp) / "tasks.yaml"
            tasks.write_text("tasks: [unclosed", encoding="utf-8")
            code, _out, err = self._run(
                ["run", "--dry-run", "--tasks", str(tasks)], tmp
            )
            self.assertEqual(code, int(ExitCode.CONFIG_ERROR))
            self.assertIn("invalid YAML", err)

    def test_run_stop_file_returns_stop_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            StateStore(Path(tmp)).request_stop("operator")
            code, _out, err = self._run(["run", "--dry-run"], tmp)
            self.assertEqual(code, int(ExitCode.STOP))
            self.assertIn("STOP", err)

    def test_tui_reports_missing_textual_as_config_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch(
                "autopilot.tui.run_tui", side_effect=RuntimeError("no textual")
            ):
                code, _out, err = self._run(["tui"], tmp)
            self.assertEqual(code, int(ExitCode.CONFIG_ERROR))
            self.assertIn("autopilot tui unavailable", err)


if __name__ == "__main__":
    unittest.main()
