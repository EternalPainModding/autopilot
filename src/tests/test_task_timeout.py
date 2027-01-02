# SPDX-License-Identifier: Apache-2.0
"""Per-attempt wall-clock task timeouts: config, endless overrides, runtime kill.

Plan section: 4 (per-task settings and timeouts) and 11 (deterministic fake
harness tests plus a real process-group test for child termination).
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

_SRC = str(Path(__file__).resolve().parents[1])
if not sys.path or sys.path[0] != _SRC:
    sys.path.insert(0, _SRC)

from autopilot.cli.main import main
from autopilot.core.errors import ConfigError
from autopilot.core.ledger import Ledger
from autopilot.core.models import Task, TaskState
from autopilot.core.policy import Policy
from autopilot.core.queue import Queue
from autopilot.core.registry import EndlessConfig, parse_registry_mapping
from autopilot.core.state import StateStore
from autopilot.harness.adapter import (
    HarnessAdapter,
    HarnessEvent,
    HarnessResult,
    HarnessStatus,
)
from autopilot.supervisor.endless import resolve_round_spec
from autopilot.supervisor.runner import RunOutcome, Supervisor


class FakeClock:
    def __init__(self, start: float = 0.0) -> None:
        self.now = start

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += max(float(seconds), 0.001)


MODEL = "provider/model"


class _ScriptedHarness(HarnessAdapter):
    """Status-driven harness; ``complete_after=None`` never completes."""

    name = "scripted"

    def __init__(self, *, complete_after: int | None = None) -> None:
        self.complete_after = complete_after
        self.status_calls = 0
        self.cancelled = False

    def start(self, task: Task, workspace: Path) -> None:
        return None

    def poll_events(self) -> list[HarnessEvent]:
        return []

    def status(self) -> HarnessStatus:
        self.status_calls += 1
        if (
            self.complete_after is not None
            and self.status_calls >= self.complete_after
        ):
            return HarnessStatus.COMPLETED
        return HarnessStatus.RUNNING

    def cost(self) -> float | None:
        return None

    def diff(self) -> tuple[str, ...]:
        return ()

    def result(self) -> HarnessResult:
        done = (
            self.complete_after is not None
            and self.status_calls >= self.complete_after
        )
        return HarnessResult(
            completed=done,
            exit_code=0 if done else None,
            error=None if done else "harness still running",
        )

    def cancel(self) -> None:
        self.cancelled = True

    def process_group_id(self) -> int | None:
        # No external process group: the supervisor's fake clock drives the
        # timeout test, and a real subprocess group is covered separately.
        return None


class _GroupChildHarness(HarnessAdapter):
    """Launches a leader process in a new session plus an in-group child.

    The adapter is not part of that group (it runs in the supervisor), so
    killing ``process_group_id()`` proves the whole group - not just the
    harness object - is terminated.
    """

    name = "group-child"

    _WORKER = "import time\ntime.sleep(600)\n"

    def __init__(self) -> None:
        self.leader: subprocess.Popen[bytes] | None = None
        self.child_pid_file: Path | None = None
        self.child_pid: int | None = None
        self.cancelled = False

    def start(self, task: Task, workspace: Path) -> None:
        self.child_pid_file = workspace / "group-child.pid"
        script = (
            "import subprocess, sys, time\n"
            f"child = subprocess.Popen([sys.executable, {self._WORKER!r}])\n"
            "open(sys.argv[1], 'w').write(str(child.pid))\n"
            "time.sleep(600)\n"
        )
        self.leader = subprocess.Popen(
            [sys.executable, "-c", script, str(self.child_pid_file)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )

    def poll_events(self) -> list[HarnessEvent]:
        return []

    def status(self) -> HarnessStatus:
        if self.leader is not None and self.leader.poll() is not None:
            return HarnessStatus.COMPLETED
        return HarnessStatus.RUNNING

    def cost(self) -> float | None:
        return None

    def diff(self) -> tuple[str, ...]:
        return ()

    def result(self) -> HarnessResult:
        done = self.status() is HarnessStatus.COMPLETED
        return HarnessResult(
            completed=done,
            exit_code=0 if done else None,
            error=None if done else "harness still running",
        )

    def cancel(self) -> None:
        self.cancelled = True
        if self.leader is not None and self.leader.poll() is None:
            self.leader.terminate()

    def process_group_id(self) -> int | None:
        return self.leader.pid if self.leader is not None else None

    def wait_for_child_pid(self, timeout: float = 5.0) -> int | None:
        assert self.child_pid_file is not None
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                text = self.child_pid_file.read_text(encoding="utf-8").strip()
                if text:
                    return int(text)
            except (OSError, ValueError):
                pass
            time.sleep(0.01)
        return None


def _make_supervisor(
    tmp: Path,
    task: Task,
    harness_factory=None,
    *,
    poll_interval_s: float = 0.01,
    sleep_fn=None,
    monotonic_fn=None,
    cost_estimator=None,
):
    repo = tmp / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    if task.repo is None:
        task.repo = str(repo)
    if task.verify is None and not task.verify_commands:
        task.verify = False
    state_dir = tmp / "state"
    store = StateStore(state_dir)
    ledger = Ledger(store.ledger_path)
    queue = Queue([task], ledger=ledger)
    policy = Policy(state_dir=state_dir)
    kwargs: dict[str, Any] = {
        "poll_interval_s": poll_interval_s,
    }
    if harness_factory is not None:
        kwargs["harness_factory"] = harness_factory
    if sleep_fn is not None:
        kwargs["sleep_fn"] = sleep_fn
    if monotonic_fn is not None:
        kwargs["monotonic_fn"] = monotonic_fn
    if cost_estimator is not None:
        kwargs["cost_estimator"] = cost_estimator
    return Supervisor(queue, store, ledger, policy, **kwargs)


def _wait_gone(pid: int, timeout: float = 6.0) -> bool:
    """True once /proc reports exited (a zombie counts as exited)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
            state = stat.rsplit(")", 1)[1].split()[0]
            if state in {"Z", "X", "x"}:
                return True
        except (FileNotFoundError, ProcessLookupError):
            return True
        except OSError:
            pass
        time.sleep(0.02)
    return False


class TaskTimeoutConfigTests(unittest.TestCase):
    def _registry(self, **overrides: Any) -> Any:
        data: dict[str, Any] = {
            "version": 2,
            "defaults": {},
            "tasks": [{"id": "t1"}],
        }
        for key, value in overrides.items():
            data[key] = value
        return parse_registry_mapping(data)

    def test_default_is_off(self) -> None:
        registry = self._registry()
        self.assertEqual(registry.defaults.task_timeout_seconds, 0.0)
        self.assertEqual(registry.tasks[0].task_timeout_seconds, 0.0)

    def test_explicit_zero_disables_even_with_defaults(self) -> None:
        registry = parse_registry_mapping(
            {
                "version": 2,
                "defaults": {"task_timeout_seconds": 999},
                "tasks": [{"id": "t1", "task_timeout_seconds": 0}],
            }
        )
        self.assertEqual(registry.defaults.task_timeout_seconds, 999.0)
        self.assertEqual(registry.tasks[0].task_timeout_seconds, 0.0)

    def test_task_override_and_null_mean_off(self) -> None:
        registry = parse_registry_mapping(
            {
                "version": 2,
                "defaults": {"task_timeout_seconds": 100},
                "tasks": [
                    {"id": "t1", "task_timeout_seconds": 7.5},
                    {"id": "t2", "task_timeout_seconds": None},
                ],
            }
        )
        self.assertEqual(registry.tasks[0].task_timeout_seconds, 7.5)
        # An explicit null is the off switch, not an inheritance of 100.
        self.assertEqual(registry.tasks[1].task_timeout_seconds, 0.0)

    def test_invalid_timeouts_fail_closed(self) -> None:
        bad_values = (-1, "soon", True, float("nan"), float("inf"))
        for value in bad_values:
            with self.subTest(value=value):
                with self.assertRaises(ConfigError):
                    parse_registry_mapping(
                        {
                            "version": 2,
                            "defaults": {"task_timeout_seconds": value},
                            "tasks": [{"id": "t1"}],
                        }
                    )
                with self.assertRaises(ConfigError):
                    parse_registry_mapping(
                        {
                            "version": 2,
                            "tasks": [
                                {
                                    "id": "t1",
                                    "task_timeout_seconds": value,
                                }
                            ],
                        }
                    )
                with self.assertRaises(ConfigError):
                    parse_registry_mapping(
                        {
                            "version": 2,
                            "endless": {
                                "enabled": True,
                                "model": "m",
                                "task_timeout_seconds": value,
                                "repos": [{"repo": "."}],
                                "themes": ["theme"],
                            },
                            "tasks": [],
                        }
                    )
                with self.assertRaises(ConfigError):
                    parse_registry_mapping(
                        {
                            "version": 2,
                            "endless": {
                                "enabled": True,
                                "model": "m",
                                "repos": [
                                    {
                                        "repo": ".",
                                        "task_timeout_seconds": value,
                                    }
                                ],
                                "themes": ["theme"],
                            },
                            "tasks": [],
                        }
                    )

    def test_cli_config_error_exits_two(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for index, value in enumerate(("-1", "soon", ".nan", "true")):
                with self.subTest(value=value):
                    tasks = root / f"tasks-{index}.yaml"
                    tasks.write_text(
                        "version: 2\n"
                        "defaults:\n"
                        f"  task_timeout_seconds: {value}\n"
                        "tasks:\n"
                        "  - id: t1\n",
                        encoding="utf-8",
                    )
                    code = main(
                        [
                            "run",
                            "--tasks",
                            str(tasks),
                            "--state-dir",
                            str(root / "state"),
                            "--dry-run",
                        ]
                    )
                    self.assertEqual(code, 2)


class TaskTimeoutEndlessTests(unittest.TestCase):
    def _registry(self, **endless_extra: Any) -> Any:
        endless: dict[str, Any] = {
            "enabled": True,
            "model": "m",
            "repos": [{"repo": "."}],
            "themes": ["theme"],
        }
        endless.update(endless_extra)
        return parse_registry_mapping(
            {
                "version": 2,
                "defaults": {"task_timeout_seconds": 100},
                "endless": endless,
                "tasks": [],
            }
        )

    def test_endless_override_and_default_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry = self._registry(task_timeout_seconds=5)
            spec = resolve_round_spec(
                registry.endless,
                round_number=1,
                state_dir=Path(tmp),
                defaults=registry.defaults,
            )
            self.assertEqual(spec.task_timeout_seconds, 5.0)

    def test_endless_null_disables_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry = parse_registry_mapping(
                {
                    "version": 2,
                    "defaults": {"task_timeout_seconds": 100},
                    "endless": {
                        "enabled": True,
                        "model": "m",
                        "task_timeout_seconds": None,
                        "repos": [{"repo": "."}],
                        "themes": ["theme"],
                    },
                    "tasks": [],
                }
            )
            # Endless-level null is the off switch at that tier, not an
            # inheritance of the defaults.
            spec = resolve_round_spec(
                registry.endless,
                round_number=1,
                state_dir=Path(tmp),
                defaults=registry.defaults,
            )
            self.assertEqual(spec.task_timeout_seconds, 0.0)

    def test_endless_zero_disables_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry = parse_registry_mapping(
                {
                    "version": 2,
                    "defaults": {"task_timeout_seconds": 100},
                    "endless": {
                        "enabled": True,
                        "model": "m",
                        "task_timeout_seconds": 0,
                        "repos": [{"repo": "."}],
                        "themes": ["theme"],
                    },
                    "tasks": [],
                }
            )
            # Endless 0 beats the defaults, and a repo entry (when absent)
            # falls through rather than disabling the endless tier.
            spec = resolve_round_spec(
                registry.endless,
                round_number=1,
                state_dir=Path(tmp),
                defaults=registry.defaults,
            )
            self.assertEqual(spec.task_timeout_seconds, 0.0)

    def test_repo_beats_endless_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry = self._registry(
                task_timeout_seconds=0,
                repos=[{"repo": ".", "task_timeout_seconds": 7}],
            )
            spec = resolve_round_spec(
                registry.endless,
                round_number=1,
                state_dir=Path(tmp),
                defaults=registry.defaults,
            )
            # Precedence is repo > endless > defaults, so the repo 7 wins.
            self.assertEqual(spec.task_timeout_seconds, 7.0)

    def test_endless_inherits_defaults_when_unset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry = self._registry()
            spec = resolve_round_spec(
                registry.endless,
                round_number=1,
                state_dir=Path(tmp),
                defaults=registry.defaults,
            )
            self.assertEqual(spec.task_timeout_seconds, 100.0)

    def test_endless_repo_null_is_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry = self._registry(
                repos=[{"repo": ".", "task_timeout_seconds": None}]
            )
            spec = resolve_round_spec(
                registry.endless,
                round_number=1,
                state_dir=Path(tmp),
                defaults=registry.defaults,
            )
            # Explicit repo null is off, not endless/defaults inheritance.
            self.assertEqual(spec.task_timeout_seconds, 0.0)

    def test_resolved_task_carries_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry = self._registry(task_timeout_seconds=42)
            spec = resolve_round_spec(
                registry.endless,
                round_number=1,
                state_dir=Path(tmp),
                defaults=registry.defaults,
            )
            self.assertEqual(spec.to_task().task_timeout_seconds, 42.0)

    def test_programmatic_endless_null_is_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry = self._registry()
            endless = EndlessConfig(
                enabled=True,
                model="m",
                repos=({"repo": str(tmp)},),
                themes=("theme",),
                extra={"task_timeout_seconds": None},
            )
            spec = resolve_round_spec(
                endless,
                round_number=1,
                state_dir=Path(tmp),
                defaults=registry.defaults,
            )
            self.assertEqual(spec.task_timeout_seconds, 0.0)

    def test_programmatic_endless_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry = self._registry()
            endless = EndlessConfig(
                enabled=True,
                model="m",
                repos=({"repo": str(tmp)},),
                themes=("theme",),
                extra={"task_timeout_seconds": -3},
            )
            with self.assertRaises(ConfigError):
                resolve_round_spec(
                    endless,
                    round_number=1,
                    state_dir=Path(tmp),
                    defaults=registry.defaults,
                )
            # A programmatic repo-level null is off at that tier.
            endless = EndlessConfig(
                enabled=True,
                model="m",
                repos=(
                    {"repo": str(tmp), "task_timeout_seconds": None},
                ),
                themes=("theme",),
                extra={"task_timeout_seconds": 9},
            )
            spec = resolve_round_spec(
                endless,
                round_number=1,
                state_dir=Path(tmp),
            )
            self.assertEqual(spec.task_timeout_seconds, 0.0)


class TaskTimeoutRuntimeTests(unittest.TestCase):
    def test_timeout_classifies_retries_and_leads_ledger(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            attempts = {"n": 0}

            def factory(_task: Task) -> HarnessAdapter:
                attempts["n"] += 1
                # First attempt never finishes; the retry completes.
                return _ScriptedHarness(
                    complete_after=None if attempts["n"] == 1 else 1
                )

            task = Task(
                id="t1",
                repo=str(root / "repo"),
                model=MODEL,
                task_timeout_seconds=0.2,
                retries=1,
                verify=False,
                commit_required=False,
            )
            clock = FakeClock()
            supervisor = _make_supervisor(
                root,
                task,
                factory,
                sleep_fn=clock.sleep,
                monotonic_fn=clock.monotonic,
                cost_estimator=lambda _task, _model: None,
            )
            report = supervisor.run()

            self.assertIs(report.outcome, RunOutcome.COMPLETED)
            events = ledger_events(supervisor.ledger)
            self.assertEqual(
                [e for e in events if e["kind"] == "timeout_detected"].__len__(),
                1,
            )
            detected = next(
                e
                for e in events
                if e["kind"] == "timeout_detected" and e.get("task_id") == "t1"
            )
            self.assertEqual(detected["policy"], "terminate_process_group")
            self.assertIsNone(detected["pgid"])
            action = next(
                e
                for e in events
                if e["kind"] == "timeout_action"
                and e.get("task_id") == "t1"
            )
            self.assertFalse(action["terminated"])
            self.assertEqual(action["grace_s"], 2.0)
            failed = next(
                e
                for e in events
                if e["kind"] == "harness_failed" and e.get("task_id") == "t1"
            )
            self.assertEqual(failed["classification"], "fallback_eligible")
            self.assertIn("timeout", failed["error"])
            self.assertTrue(
                any(e["kind"] == "retry" and e.get("task_id") == "t1" for e in events)
            )
            self.assertEqual(task.attempts, 2)
            self.assertEqual(task.state, TaskState.DONE)

    def test_zero_or_default_off_does_not_fire(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def make(task: Task) -> Supervisor:
                clock = FakeClock()
                return _make_supervisor(
                    root,
                    task,
                    lambda _task: _ScriptedHarness(complete_after=3),
                    sleep_fn=clock.sleep,
                    monotonic_fn=clock.monotonic,
                )

            for mode, overrides in (
                ("zero", {"task_timeout_seconds": 0}),
                ("null", {"task_timeout_seconds": None}),
            ):
                with self.subTest(mode=mode):
                    task = Task(
                        id=f"t-off-{mode}",
                        repo=str(root / "repo"),
                        model=MODEL,
                        retries=0,
                        verify=False,
                        commit_required=False,
                        **overrides,
                    )
                    supervisor = make(task)
                    report = supervisor.run()
                    self.assertIs(report.outcome, RunOutcome.COMPLETED)
                    self.assertEqual(
                        [
                            e
                            for e in ledger_events(supervisor.ledger)
                            if e["kind"] == "timeout_detected"
                        ],
                        [],
                    )

    def test_process_group_children_are_terminated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            harness: _GroupChildHarness | None = None

            def factory(_task: Task) -> HarnessAdapter:
                nonlocal harness
                harness = _GroupChildHarness()
                return harness

            task = Task(
                id="t1",
                repo=str(root / "repo"),
                model=MODEL,
                task_timeout_seconds=0.5,
                retries=0,
                verify=False,
                commit_required=False,
            )
            supervisor = _make_supervisor(root, task, factory)
            report = supervisor.run()

            self.assertIs(report.outcome, RunOutcome.PARTIAL_FAILURE)
            assert harness is not None
            assert harness.leader is not None
            child_pid = harness.wait_for_child_pid()
            self.assertIsNotNone(child_pid)
            assert child_pid is not None
            # Both the session leader and the child in the group must die.
            self.assertTrue(_wait_gone(harness.leader.pid), "leader still alive")
            self.assertTrue(
                _wait_gone(child_pid), "process-group child still alive"
            )
            self.assertTrue(harness.cancelled)

            events = ledger_events(supervisor.ledger)
            detected = next(
                e
                for e in events
                if e["kind"] == "timeout_detected" and e.get("task_id") == "t1"
            )
            self.assertEqual(detected["policy"], "terminate_process_group")
            self.assertIsNotNone(detected["pgid"])
            action = next(
                e
                for e in events
                if e["kind"] == "timeout_action"
                and e.get("task_id") == "t1"
            )
            self.assertTrue(action["terminated"])
            self.assertEqual(action["grace_s"], 2.0)
            failed = next(
                e
                for e in events
                if e["kind"] == "harness_failed" and e.get("task_id") == "t1"
            )
            self.assertEqual(failed["classification"], "fallback_eligible")
            self.assertEqual(failed["failure_kind"], "timeout")
            # With no retries the failed attempt is parked as blocked.
            self.assertEqual(task.attempts, 1)
            self.assertIn(task.state, {TaskState.FAILED, TaskState.BLOCKED})


class TaskTimeoutDeadlineTests(unittest.TestCase):
    def test_timeout_is_not_extended_by_large_poll_interval(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clock = FakeClock()
            task = Task(
                id="t1",
                repo=str(root / "repo"),
                model=MODEL,
                task_timeout_seconds=0.3,
                retries=0,
                verify=False,
                commit_required=False,
            )
            supervisor = _make_supervisor(
                root,
                task,
                lambda _task: _ScriptedHarness(complete_after=None),
                poll_interval_s=5.0,
                sleep_fn=clock.sleep,
                monotonic_fn=clock.monotonic,
                cost_estimator=lambda _task, _model: None,
            )
            report = supervisor.run()

            self.assertIs(report.outcome, RunOutcome.PARTIAL_FAILURE)
            # A 5s poll interval must not stretch the 0.3s hard deadline.
            self.assertLess(clock.now, 1.0, "timeout overshot the poll interval")
            detected = [
                e
                for e in ledger_events(supervisor.ledger)
                if e["kind"] == "timeout_detected"
            ]
            self.assertEqual(len(detected), 1)
            self.assertEqual(detected[0]["timeout_s"], 0.3)


class TaskTimeoutPersistenceTests(unittest.TestCase):
    def test_restore_preserves_task_and_verify_timeouts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            task = Task(
                id="endless-0001",
                repo=str(root / "repo"),
                model=MODEL,
                task_timeout_seconds=7.5,
                verify_timeout_seconds=30.0,
                retries=0,
                verify=False,
                commit_required=False,
                state=TaskState.BLOCKED,
                attempts=1,
                last_error="harness_failed:task timeout after 7.5s",
            )
            snapshot = Queue([task]).snapshot()
            self.assertEqual(snapshot[0]["task_timeout_seconds"], 7.5)
            self.assertEqual(snapshot[0]["verify_timeout_seconds"], 30.0)

            # Simulate a supervisor restart rebuilding the endless round from
            # the persisted task entry (the ID is not part of the static
            # registry, so it is restored explicitly).
            restored_queue = Queue([Task(id="static")])
            restored_queue.restore_state(
                snapshot, preserve_ids={"endless-0001"}
            )
            restored = restored_queue.get("endless-0001")
            self.assertEqual(restored.task_timeout_seconds, 7.5)
            self.assertEqual(restored.verify_timeout_seconds, 30.0)
            self.assertEqual(restored.attempts, 1)
            self.assertEqual(restored.state, TaskState.BLOCKED)


def ledger_events(ledger: Ledger) -> list[dict[str, Any]]:
    return ledger.read_all()