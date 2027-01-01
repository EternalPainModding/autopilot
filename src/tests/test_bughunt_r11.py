# SPDX-License-Identifier: Apache-2.0
"""Regression tests for R11 bughunt round 2 (integration & harness)."""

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
from autopilot.harness.adapter import (
    HarnessAdapter,
    HarnessEvent,
    HarnessResult,
    HarnessStatus,
)
from autopilot.harness.factory import create_harness
from autopilot.harness.opencode import OpenCodeHarness, RealOpenCodeHarness
from autopilot.providers.config import provider_statuses
from autopilot.providers.profiles import parse_profiles
from autopilot.providers.registry import ProviderRegistry, ProviderSpec
from autopilot.supervision.alerts import AlertManager
from autopilot.supervision.health import health_payload
from autopilot.supervision.watchdog import WatchdogHooks
from autopilot.supervisor import RunOutcome, Supervisor
from autopilot.supervisor.commit import (
    commit_verified_work,
    current_head,
    push_if_allowed,
)
from autopilot.supervisor.verify import run_verify_commands


def _write_fake_binary(directory: Path, body: str) -> Path:
    path = directory / "fake-opencode"
    path.write_text(f"#!{sys.executable}\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _wait_terminal(
    harness, timeout: float = 5.0, events: list | None = None
) -> HarnessStatus:
    deadline = time.monotonic() + timeout
    status = harness.status()
    while status is HarnessStatus.RUNNING and time.monotonic() < deadline:
        drained = harness.poll_events()
        if events is not None:
            events.extend(drained)
        time.sleep(0.01)
        status = harness.status()
    drained = harness.poll_events()
    if events is not None:
        events.extend(drained)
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


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=False,
    )


def _init_git_repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir()
    subprocess.run(
        ["git", "init", "-q", "-b", "experimental"], cwd=repo, check=True
    )
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.invalid"],
        cwd=repo,
        check=True,
    )
    return repo


def _make_supervisor(
    tmp: Path,
    task: Task,
    *,
    factory,
    policy: Policy | None = None,
    cost_estimator=None,
):
    repo = tmp / "repo"
    repo.mkdir(exist_ok=True)
    task.repo = str(repo)
    if task.verify is None and not task.verify_commands:
        task.verify = False
    state_dir = tmp / "state"
    store = StateStore(state_dir)
    ledger = Ledger(store.ledger_path)
    queue = Queue([task], ledger=ledger)
    supervisor = Supervisor(
        queue,
        store,
        ledger,
        policy or Policy(state_dir=state_dir),
        harness_factory=factory,
        cost_estimator=cost_estimator,
        poll_interval_s=0.01,
    )
    return supervisor, queue, ledger


class HarnessStubRegressionTests(unittest.TestCase):
    def test_stub_restart_resets_previous_terminal_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            harness = OpenCodeHarness(auto_complete=False)
            harness.start(Task(id="t1"), workspace)
            harness.complete_stub(
                exit_code=1,
                changed_files=("old.txt",),
                cost_usd=0.5,
                error_kind="rate_limit",
            )
            self.assertEqual(harness.status(), HarnessStatus.FAILED)

            harness.start(Task(id="t2"), workspace)
            placeholder = harness.result()
            self.assertFalse(placeholder.completed)
            self.assertIsNone(placeholder.error)
            self.assertIsNone(placeholder.exit_code)
            self.assertEqual(placeholder.changed_files, ())
            self.assertIsNone(harness.cost())

            harness.complete_stub(exit_code=0)
            completed = harness.result()
            self.assertTrue(completed.completed)
            self.assertIsNone(completed.error)
            self.assertIsNone(completed.error_kind)

    def test_stub_write_files_rejects_workspace_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "repo"
            workspace.mkdir()
            harness = OpenCodeHarness(
                write_files={"../escape.txt": "nope", "ok.txt": "ok"}
            )
            with self.assertRaises(ConfigError):
                harness.start(Task(id="t1"), workspace)
            self.assertFalse((root / "escape.txt").exists())
            self.assertFalse((workspace / "ok.txt").exists())

            absolute = root / "absolute.txt"
            harness = OpenCodeHarness(write_files={str(absolute): "nope"})
            with self.assertRaises(ConfigError):
                harness.start(Task(id="t2"), workspace)
            self.assertFalse(absolute.exists())

    def test_factory_invalid_stub_options_raise_config_error(self):
        for options in (
            {"stub_exit_code": "nope"},
            {"stub_cost_usd": "nope"},
            {"stub_estimate_usd": "nope"},
            {"stub_delay_seconds": "nope"},
            {"stub_changed_files": 5},
        ):
            with self.subTest(options=options):
                with self.assertRaises(ConfigError):
                    create_harness("stub", stub_options=options)


class RealHarnessRegressionTests(unittest.TestCase):
    def test_token_totals_recompute_and_invalid_utf8_output_is_contained(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            workspace = root / "repo"
            workspace.mkdir()
            binary = _write_fake_binary(
                root,
                """
import json, sys
print(json.dumps({"usage": {"input_tokens": 10, "output_tokens": 5}}))
sys.stdout.flush()
print(json.dumps({"usage": {"input_tokens": 12, "output_tokens": 7}}))
sys.stdout.flush()
sys.stdout.buffer.write(b"bad \\xff\\xfe bytes\\n")
sys.stdout.buffer.flush()
print(json.dumps({"cost_usd": 0.25}))
sys.stdout.flush()
print(json.dumps({"cost_usd": -5}))
sys.stdout.flush()
""",
            )
            harness = RealOpenCodeHarness(str(binary))
            events: list = []
            harness.start(Task(id="t1", model="provider-a/model-a"), workspace)
            status = _wait_terminal(harness, events=events)
            result = harness.result()
            self.assertIs(status, HarnessStatus.COMPLETED)
            self.assertEqual(result.usage["input_tokens"], 12)
            self.assertEqual(result.usage["output_tokens"], 7)
            self.assertEqual(result.usage["total_tokens"], 19)
            self.assertAlmostEqual(result.cost_usd, 0.25)
            self.assertTrue(
                any(
                    event.kind == "output" and "bad" in event.message
                    for event in events
                )
            )


class ProviderValidationRegressionTests(unittest.TestCase):
    def test_headers_env_rejects_non_string_env_names(self):
        for value in (None, True, 5, ["VAR"]):
            with self.subTest(value=value):
                with self.assertRaises(ConfigError):
                    ProviderRegistry.from_config(
                        {
                            "providers": [
                                {
                                    "name": "provider-a",
                                    "headers_env": {"X-Tenant": value},
                                }
                            ]
                        }
                    )
                registry = ProviderRegistry()
                with self.assertRaises(ConfigError):
                    registry.register(
                        ProviderSpec(
                            name="provider-a",
                            headers_env={"X-Tenant": value},  # type: ignore[dict-item]
                        )
                    )

    def test_provider_status_and_key_handle_non_string_env_values(self):
        registry = ProviderRegistry()
        registry.register(
            ProviderSpec(name="provider-a", api_key_env="PROVIDER_A_KEY")
        )
        env = {"PROVIDER_A_KEY": 123}
        rows = provider_statuses(registry, env=env)  # type: ignore[arg-type]
        self.assertEqual(rows[0]["status"], "configured")
        self.assertEqual(
            registry.resolve_key("provider-a", env=env),  # type: ignore[arg-type]
            "123",
        )

    def test_profile_rejects_blank_or_non_string_model_and_provider(self):
        for model in ("   ", "", None, 123, {"id": "m"}):
            with self.subTest(model=model):
                with self.assertRaises(ConfigError):
                    parse_profiles(
                        {
                            "profiles": {
                                "profile-a": {
                                    "model": model,
                                    "source": "user report",
                                }
                            }
                        }
                    )
        with self.assertRaises(ConfigError):
            parse_profiles(
                {
                    "profiles": {
                        "profile-a": {
                            "model": "provider-a/model-a",
                            "source": "user report",
                            "provider": 5,
                        }
                    }
                }
            )
        profiles = parse_profiles(
            {
                "profiles": {
                    "profile-a": {
                        "model": "  provider-a/model-a  ",
                        "source": "user report",
                        "provider": " provider-a ",
                    }
                }
            }
        )
        self.assertEqual(profiles["profile-a"].model, "provider-a/model-a")
        self.assertEqual(profiles["profile-a"].provider, "provider-a")


class VerifyGateRegressionTests(unittest.TestCase):
    def test_verify_timeout_kills_shell_child_and_returns_quickly(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            pid_file = workspace / "child.pid"
            child_code = (
                "import os, pathlib, time; "
                f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid())); "
                "time.sleep(3)"
            )
            command = f'"{sys.executable}" -c "{child_code}"; echo done'
            started = time.monotonic()
            result = run_verify_commands([command], workspace, timeout_s=0.2)
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 2.0)
            self.assertFalse(result.passed)
            self.assertEqual(result.reason, "verify_timeout")
            self.assertTrue(result.commands[0].timed_out)
            self.assertIsNone(result.commands[0].returncode)
            if pid_file.exists():
                pid = int(pid_file.read_text(encoding="utf-8"))
                deadline = time.monotonic() + 1.0
                while _process_alive(pid) and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertFalse(_process_alive(pid))

    def test_verify_missing_command_127_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = run_verify_commands(
                ["autopilot-definitely-missing-command-xyz"],
                Path(tmp),
            )
            self.assertFalse(result.passed)
            self.assertEqual(result.reason, "verify_command_failed")
            self.assertEqual(result.commands[0].returncode, 127)


class CommitPushPolicyRegressionTests(unittest.TestCase):
    def test_commit_refuses_unmerged_merge_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_git_repo(Path(tmp))
            (repo / "file.txt").write_text("base\n", encoding="utf-8")
            _git(repo, "add", "-A")
            _git(repo, "commit", "-q", "-m", "base")
            base_branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()

            _git(repo, "checkout", "-q", "-b", "side")
            (repo / "file.txt").write_text("side\n", encoding="utf-8")
            _git(repo, "commit", "-q", "-am", "side")
            _git(repo, "checkout", "-q", base_branch)
            (repo / "file.txt").write_text("main\n", encoding="utf-8")
            _git(repo, "commit", "-q", "-am", "main")
            merged = _git(repo, "merge", "side")
            self.assertNotEqual(merged.returncode, 0)
            head_before = current_head(repo)
            self.assertTrue(_git(repo, "ls-files", "-u").stdout.strip())

            result = commit_verified_work(
                Task(id="t1", title="conflict", commit_required=True),
                repo,
                base_head=head_before,
            )
            self.assertFalse(result.commit_present)
            self.assertFalse(result.created)
            self.assertEqual(result.reason, "merge_conflict")
            self.assertEqual(current_head(repo), head_before)
            self.assertTrue(_git(repo, "ls-files", "-u").stdout.strip())

    def test_push_policy_blocks_ref_protected_and_option_branches(self):
        policy = Policy(allow_push=True)
        self.assertFalse(policy.push_allowed("refs/heads/main"))
        self.assertEqual(
            policy.push_denial_reason("refs/heads/main"), "protected_branch"
        )
        self.assertFalse(policy.push_allowed("  refs/heads/master "))
        self.assertFalse(policy.push_allowed("--force"))
        self.assertEqual(policy.push_denial_reason("--mirror"), "invalid_branch")
        self.assertTrue(policy.push_allowed("refs/heads/feature"))
        with tempfile.TemporaryDirectory() as tmp:
            result = push_if_allowed(
                Task(id="t1", branch="refs/heads/main", commit_required=True),
                Path(tmp),
                policy=policy,
            )
            self.assertFalse(result.attempted)
            self.assertEqual(result.denied_reason, "protected_branch")


class _CrashingHarness(HarnessAdapter):
    name = "crashing"

    def __init__(self) -> None:
        self.cancelled = False
        self._status = HarnessStatus.IDLE
        self._events: list[HarnessEvent] = []

    def start(self, task, workspace):
        self._status = HarnessStatus.RUNNING
        self._events.append(HarnessEvent(kind="started", message="started"))

    def poll_events(self):
        events, self._events = self._events, []
        return events

    def status(self):
        raise RuntimeError("adapter crashed while polling status")

    def cost(self):
        return None

    def diff(self):
        return ()

    def result(self):
        return HarnessResult(completed=False, error="not finished")

    def cancel(self):
        self.cancelled = True
        self._status = HarnessStatus.CANCELLED


class _InvalidResultHarness(_CrashingHarness):
    def status(self):
        return HarnessStatus.COMPLETED

    def result(self):
        return None  # type: ignore[return-value]


class SupervisorIntegrationRegressionTests(unittest.TestCase):
    def test_adapter_crash_cancels_running_harness(self):
        with tempfile.TemporaryDirectory() as tmp:
            harness = _CrashingHarness()
            task = Task(
                id="t1",
                model="provider-a/model-a",
                commit_required=False,
                retries=0,
            )
            supervisor, queue, ledger = _make_supervisor(
                Path(tmp), task, factory=lambda _task: harness
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.PARTIAL_FAILURE)
            self.assertTrue(harness.cancelled)
            self.assertEqual(queue.get("t1").state, TaskState.FAILED)
            kinds = [event["kind"] for event in ledger.read_all()]
            self.assertIn("harness_error", kinds)

    def test_invalid_harness_result_is_contained(self):
        with tempfile.TemporaryDirectory() as tmp:
            harness = _InvalidResultHarness()
            task = Task(
                id="t1",
                model="provider-a/model-a",
                commit_required=False,
                retries=0,
            )
            supervisor, queue, ledger = _make_supervisor(
                Path(tmp), task, factory=lambda _task: harness
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.PARTIAL_FAILURE)
            self.assertEqual(queue.get("t1").state, TaskState.FAILED)
            errors = [
                event
                for event in ledger.read_all()
                if event.get("kind") == "harness_error"
            ]
            self.assertTrue(
                any(event.get("error") == "harness_invalid_result" for event in errors)
            )

    def test_cost_estimator_exception_does_not_crash_supervisor(self):
        with tempfile.TemporaryDirectory() as tmp:
            def broken_estimator(task, model):
                raise RuntimeError("estimator exploded")

            task = Task(
                id="t1",
                model="provider-a/model-a",
                commit_required=False,
            )
            supervisor, queue, _ledger = _make_supervisor(
                Path(tmp),
                task,
                factory=lambda _task: OpenCodeHarness(auto_complete=True),
                cost_estimator=broken_estimator,
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.COMPLETED)
            self.assertEqual(queue.get("t1").state, TaskState.DONE)


class SupervisionRegressionTests(unittest.TestCase):
    def test_watchdog_does_not_restart_terminal_state_with_stale_active_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save(
                {
                    "status": "completed",
                    "running": True,
                    "current_task": "t1",
                    "tasks": [{"id": "t1", "state": "running"}],
                }
            )
            tasks = state_dir / "tasks.yaml"
            tasks.write_text("version: 2\ntasks:\n  - id: t1\n", encoding="utf-8")
            hooks = WatchdogHooks(
                state_dir,
                tasks_path=tasks,
                env={},
                log_file=state_dir / "watchdog.log",
            )
            with mock.patch.object(hooks, "_spawn_supervisor") as spawn:
                report = hooks.fix()
            spawn.assert_not_called()
            self.assertNotEqual(report.action, "restarted")
            state = json.loads(
                (state_dir / "state.json").read_text(encoding="utf-8")
            )
            self.assertEqual(state["status"], "completed")
            kinds = [
                event["kind"]
                for event in Ledger(state_dir / "ledger.jsonl").read_all()
            ]
            self.assertNotIn("watchdog_restart", kinds)

    def test_watchdog_does_not_restart_idle_state_with_only_done_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            hooks = WatchdogHooks(state_dir, env={})
            tasks = state_dir / "tasks.yaml"
            tasks.write_text("version: 2\ntasks: []\n", encoding="utf-8")
            self.assertFalse(
                hooks._needs_restart(
                    {
                        "status": "idle",
                        "tasks": [{"id": "t1", "state": "done"}],
                    },
                    tasks,
                )
            )

    def test_health_marks_unreadable_ledger_degraded(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save({"status": "idle", "tasks": []})
            (state_dir / "ledger.jsonl").mkdir()
            payload = health_payload(state_dir)
            self.assertEqual(payload["status"], "degraded")
            self.assertFalse(payload["ready"])
            self.assertIn("ledger_unreadable", payload["issues"])

            hooks = WatchdogHooks(state_dir, env={}, log_file=state_dir / "wd.log")
            report = hooks.check()
            self.assertFalse(report.healthy)
            self.assertIn("ledger_unreadable", report.issues)

    def test_alert_command_timeout_returns_quickly(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            command = f'"{sys.executable}" -c "import time; time.sleep(3)"; echo done'
            manager = AlertManager(
                state_dir,
                command=command,
                command_timeout_s=0.2,
                env={},
            )
            started = time.monotonic()
            delivery = manager.emit(
                "crash", "timeout test", ts="2026-01-01T00:00:00+00:00"
            )
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 2.0)
            self.assertTrue(delivery.delivered)
            self.assertIn("command:TimeoutExpired", delivery.errors)


if __name__ == "__main__":
    unittest.main()
