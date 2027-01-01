# SPDX-License-Identifier: Apache-2.0
"""Real OpenCode subprocess adapter contract tests using a fake binary.

Plan section: 4 (harness abstraction, event/cost reporting), section 5
(adapter contract), and section 11 (deterministic fake-harness tests).
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_SRC = str(Path(__file__).resolve().parents[1])
if not sys.path or sys.path[0] != _SRC:
    sys.path.insert(0, _SRC)

from autopilot.core.errors import ConfigError
from autopilot.core.ledger import Ledger
from autopilot.core.models import Task, TaskState
from autopilot.core.policy import Policy
from autopilot.core.queue import Queue
from autopilot.core.state import StateStore
from autopilot.harness.adapter import HarnessStatus
from autopilot.harness.opencode import (
    OpenCodeProcessHarness,
    RealOpenCodeHarness,
)
from autopilot.supervisor import Supervisor, task_harness_factory


def _write_fake_binary(directory: Path, body: str) -> Path:
    path = directory / "fake-opencode"
    path.write_text(f"#!{sys.executable}\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _wait_terminal(harness, timeout: float = 5.0, events: list | None = None) -> HarnessStatus:
    deadline = time.monotonic() + timeout
    status = harness.status()
    while status is HarnessStatus.RUNNING and time.monotonic() < deadline:
        drained = harness.poll_events()
        if events is not None:
            events.extend(drained)
        time.sleep(0.01)
        status = harness.status()
    if events is not None:
        events.extend(harness.poll_events())
    return status


def _process_alive(pid: int) -> bool:
    try:
        text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return False
    close = text.rfind(")")
    if close >= 0:
        fields = text[close + 2 :].split()
        if fields and fields[0] == "Z":
            return False
    return True


class RealHarnessContractTests(unittest.TestCase):
    def _git_workspace(self, root: Path) -> Path:
        repo = root / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True)
        subprocess.run(
            ["git", "config", "user.email", "test@example.invalid"],
            cwd=repo,
            check=True,
        )
        (repo / "README.txt").write_text("initial\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "initial"], cwd=repo, check=True)
        return repo

    def test_fake_binary_invocation_env_redaction_cost_and_diff(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = self._git_workspace(root)
            args_file = root / "args.json"
            env_file = root / "env.json"
            secret_value = "sk-" + "testsecret123456"
            binary = _write_fake_binary(
                root,
                """
import json, os, pathlib, sys
pathlib.Path(os.environ["FAKE_ARGS_FILE"]).write_text(json.dumps(sys.argv[1:]), encoding="utf-8")
pathlib.Path(os.environ["FAKE_ENV_FILE"]).write_text(
    json.dumps({"CUSTOM_FLAG": os.environ.get("CUSTOM_FLAG", "")}), encoding="utf-8"
)
pathlib.Path("agent.txt").write_text("changed\\n", encoding="utf-8")
print("starting work")
print("leaked token=supersecretvalue and " + os.environ.get("FAKE_SECRET_LINE", ""))
print(json.dumps({"type": "result", "cost_usd": 0.0123, "usage": {"input_tokens": 10, "output_tokens": 5}}))
""",
            )
            harness = RealOpenCodeHarness(
                str(binary),
                env={"CUSTOM_FLAG": "{env:FLAG_VALUE}"},
                env_allowlist=(
                    "FAKE_ARGS_FILE",
                    "FAKE_ENV_FILE",
                    "FAKE_SECRET_LINE",
                ),
            )
            self.assertIsInstance(harness, OpenCodeProcessHarness)
            with mock.patch.dict(
                os.environ,
                {
                    "FAKE_ARGS_FILE": str(args_file),
                    "FAKE_ENV_FILE": str(env_file),
                    "FLAG_VALUE": "flag-at-invoke",
                    "PROMPT_TOKEN": "resolved-prompt",
                    "FAKE_SECRET_LINE": secret_value,
                },
                clear=False,
            ):
                harness.start(
                    Task(
                        id="t1",
                        model="provider-a/model-a",
                        prompt="do {env:PROMPT_TOKEN}",
                    ),
                    repo,
                )
                collected_events: list = []
                status = _wait_terminal(harness, events=collected_events)
            self.assertIs(status, HarnessStatus.COMPLETED)
            events = collected_events
            args = json.loads(args_file.read_text(encoding="utf-8"))
            self.assertEqual(
                args,
                [
                    "run",
                    "--standalone",
                    "-m",
                    "provider-a/model-a",
                    "do resolved-prompt",
                ],
            )
            child_env = json.loads(env_file.read_text(encoding="utf-8"))
            self.assertEqual(child_env["CUSTOM_FLAG"], "flag-at-invoke")
            result = harness.result()
            self.assertTrue(result.completed)
            self.assertEqual(result.exit_code, 0)
            self.assertAlmostEqual(result.cost_usd, 0.0123)
            self.assertEqual(result.usage["input_tokens"], 10)
            self.assertEqual(result.usage["output_tokens"], 5)
            self.assertEqual(result.usage["total_tokens"], 15)
            self.assertIn("agent.txt", result.changed_files)
            self.assertEqual(harness.cost(), 0.0123)
            self.assertIn("agent.txt", harness.diff())
            self.assertTrue(any(event.kind == "output" for event in events))
            combined = "\n".join(event.message for event in events)
            self.assertIn("[REDACTED]", combined)
            self.assertNotIn(secret_value, combined)
            self.assertNotIn("supersecretvalue", combined)
            self.assertNotIn(secret_value, result.summary)
            self.assertEqual(harness.process_group_id(), None)

    def test_nonzero_exit_reports_failure_and_error_kind(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "repo"
            workspace.mkdir()
            binary = _write_fake_binary(
                root,
                """
import sys
print("429 rate limit exceeded")
sys.exit(1)
""",
            )
            harness = RealOpenCodeHarness(str(binary))
            harness.start(Task(id="t1", model="provider-a/model-a", prompt="x"), workspace)
            status = _wait_terminal(harness)
            result = harness.result()
            self.assertIs(status, HarnessStatus.FAILED)
            self.assertFalse(result.completed)
            self.assertEqual(result.exit_code, 1)
            self.assertEqual(result.error_kind, "rate_limit")
            self.assertIn("429", result.error or "")

    def test_missing_binary_fails_gracefully(self):
        with tempfile.TemporaryDirectory() as tmp:
            harness = RealOpenCodeHarness("/nonexistent/fake-opencode-bin")
            harness.start(
                Task(id="t1", model="provider-a/model-a", prompt="x"), Path(tmp)
            )
            result = harness.result()
            self.assertIs(harness.status(), HarnessStatus.FAILED)
            self.assertFalse(result.completed)
            self.assertIn("failed to start opencode", result.error or "")

    def test_missing_env_placeholder_is_config_error_at_invoke_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            harness = RealOpenCodeHarness("opencode")
            with mock.patch.dict(os.environ, {}, clear=True):
                with self.assertRaises(ConfigError) as ctx:
                    harness.start(
                        Task(
                            id="t1",
                            model="provider-a/model-a",
                            prompt="need {env:AUTOPILOT_TEST_MISSING_VAR}",
                        ),
                        Path(tmp),
                    )
            self.assertIn("AUTOPILOT_TEST_MISSING_VAR", str(ctx.exception))

    def test_cancel_kills_process_group_as_unit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "repo"
            workspace.mkdir()
            pid_file = root / "pids.json"
            binary = _write_fake_binary(
                root,
                """
import json, os, pathlib, subprocess, sys, time
child = subprocess.Popen(["sleep", "60"])
pathlib.Path(os.environ["FAKE_PID_FILE"]).write_text(
    json.dumps({"leader": os.getpid(), "child": child.pid}), encoding="utf-8"
)
time.sleep(60)
""",
            )
            harness = RealOpenCodeHarness(
                str(binary),
                env_allowlist=("FAKE_PID_FILE",),
                termination_grace_s=2.0,
            )
            with mock.patch.dict(os.environ, {"FAKE_PID_FILE": str(pid_file)}, clear=False):
                harness.start(
                    Task(id="t1", model="provider-a/model-a", prompt="sleep"), workspace
                )
                deadline = time.monotonic() + 5
                while not pid_file.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(pid_file.exists())
                pids = json.loads(pid_file.read_text(encoding="utf-8"))
                pgid = harness.process_group_id()
                self.assertIsNotNone(pgid)
                harness.cancel()
            self.assertIs(harness.status(), HarnessStatus.CANCELLED)
            self.assertFalse(harness.result().completed)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                if not _process_alive(pids["leader"]) and not _process_alive(pids["child"]):
                    break
                time.sleep(0.05)
            self.assertFalse(_process_alive(pids["leader"]))
            self.assertFalse(_process_alive(pids["child"]))

    def test_supervisor_integration_ledger_progress_cost_and_redaction(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "repo"
            workspace.mkdir()
            secret_value = "sk-" + "ledgersecret999"
            binary = _write_fake_binary(
                root,
                """
import json, pathlib, sys
pathlib.Path("out.txt").write_text("done\\n", encoding="utf-8")
print("agent output line " + __import__("os").environ.get("FAKE_LEDGER_SECRET", ""))
print(json.dumps({"cost_usd": 0.02, "usage": {"prompt_tokens": 7, "completion_tokens": 3}}))
""",
            )
            state_dir = root / "state"
            store = StateStore(state_dir)
            ledger = Ledger(store.ledger_path)
            task = Task(
                id="t1",
                title="Real harness task",
                repo=str(workspace),
                branch="experimental",
                model="provider-a/model-a",
                prompt="do work",
                commit_required=False,
                verify=False,
                harness="opencode",
            )
            queue = Queue([task], ledger=ledger)
            supervisor = Supervisor(
                queue,
                store,
                ledger,
                Policy(state_dir=state_dir),
                harness_factory=task_harness_factory(
                    default="opencode",
                    env_allowlist=("FAKE_LEDGER_SECRET",),
                ),
                poll_interval_s=0.01,
            )
            with mock.patch.dict(
                os.environ,
                {
                    "AUTOPILOT_OPENCODE_BIN": str(binary),
                    "FAKE_LEDGER_SECRET": secret_value,
                },
                clear=False,
            ):
                report = supervisor.run()
            self.assertEqual(report.outcome.value, "completed")
            self.assertEqual(queue.get("t1").state, TaskState.DONE)
            events = ledger.read_all()
            kinds = [event["kind"] for event in events]
            self.assertIn("harness_event", kinds)
            self.assertIn("progress", kinds)
            statuses = [event["status"] for event in events if event["kind"] == "progress"]
            for expected in ("running", "verifying", "committing", "done"):
                self.assertIn(expected, statuses)
            cost_events = [event for event in events if event["kind"] == "cost"]
            self.assertEqual(cost_events[-1]["input_tokens"], 7)
            self.assertEqual(cost_events[-1]["output_tokens"], 3)
            self.assertEqual(cost_events[-1]["total_tokens"], 10)
            self.assertEqual(cost_events[-1]["cost_record"]["total_tokens"], 10)
            ledger_text = store.ledger_path.read_text(encoding="utf-8")
            self.assertNotIn(secret_value, ledger_text)
            self.assertIn("[REDACTED]", ledger_text)


if __name__ == "__main__":
    unittest.main()
