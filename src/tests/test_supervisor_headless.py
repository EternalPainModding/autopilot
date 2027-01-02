# SPDX-License-Identifier: Apache-2.0
"""Headless supervisor execution tests (stub harness, real transitions).

Plan section: 4 (batch mode, retries, deps, verify gates, commit policy, STOP,
cost caps, fallback chains) and section 11 (supervisor/queue tests).
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

_SRC = str(Path(__file__).resolve().parents[1])
if not sys.path or sys.path[0] != _SRC:
    sys.path.insert(0, _SRC)

from autopilot.core.ledger import Ledger
from autopilot.cli.controls import apply_retry_blocked
from autopilot.core.models import Task, TaskState
from autopilot.core.policy import Policy
from autopilot.core.queue import Queue
from autopilot.core.state import StateStore, rebuild_state_from_ledger
from autopilot.harness.adapter import (
    HarnessAdapter,
    HarnessEvent,
    HarnessResult,
    HarnessStatus,
)
from autopilot.harness.opencode import OpenCodeHarness
from autopilot.providers.profiles import parse_profiles
from autopilot.supervisor import RunOutcome, Supervisor


class FakeHarness(HarnessAdapter):
    """Deterministic test adapter whose result comes from a callback."""

    name = "fake"

    def __init__(self, callback, *, estimate_usd: float | None = None):
        self.callback = callback
        self.estimate_usd = estimate_usd
        self._status = HarnessStatus.IDLE
        self._result = HarnessResult(completed=False)
        self._events: list[HarnessEvent] = []
        self._cost: float | None = None

    def estimate_cost(self, task, model=None):
        return self.estimate_usd

    def start(self, task, workspace):
        self._status = HarnessStatus.RUNNING
        self._events.append(HarnessEvent(kind="started", message="fake started"))
        outcome = self.callback(task, workspace)
        if isinstance(outcome, HarnessResult):
            self._result = outcome
        else:
            self._result = HarnessResult(
                completed=True,
                exit_code=0,
                summary="fake completed",
                cost_usd=outcome.get("cost_usd") if isinstance(outcome, dict) else None,
            )
        self._cost = self._result.cost_usd
        self._status = (
            HarnessStatus.COMPLETED
            if self._result.completed
            else HarnessStatus.FAILED
        )
        self._events.append(HarnessEvent(kind="finished", message="fake finished"))

    def poll_events(self):
        events, self._events = self._events, []
        return events

    def status(self):
        return self._status

    def cost(self):
        return self._cost

    def diff(self):
        return self._result.changed_files

    def result(self):
        return self._result

    def cancel(self):
        self._status = HarnessStatus.CANCELLED


def _ledger_kinds(ledger: Ledger) -> list[str]:
    return [event.get("kind", "") for event in ledger.read_all()]


def _make_env(tmp: Path, tasks: list[Task], **kwargs):
    repo = tmp / "repo"
    repo.mkdir(exist_ok=True)
    for task in tasks:
        if task.repo is None:
            task.repo = str(repo)
        if task.verify is None and not task.verify_commands:
            task.verify = False
    store = StateStore(tmp / "state")
    ledger = Ledger(store.ledger_path)
    queue = Queue(tasks, ledger=ledger, stop_after=kwargs.pop("stop_after", None))
    policy = kwargs.pop("policy", Policy(state_dir=store.state_dir))
    supervisor = Supervisor(
        queue,
        store,
        ledger,
        policy,
        **kwargs,
    )
    return supervisor, queue, store, ledger


class SupervisorHappyPathTests(unittest.TestCase):
    def test_stub_harness_happy_path_writes_state_and_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            supervisor, queue, store, ledger = _make_env(
                tmp_path,
                [
                    Task(
                        id="t1",
                        title="First",
                        model="provider-a/model-a",
                        commit_required=False,
                        verify_commands=('python3 -c "print(1)"',),
                    )
                ],
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.COMPLETED)
            self.assertEqual(queue.get("t1").state, TaskState.DONE)
            kinds = _ledger_kinds(ledger)
            for expected in ("start", "cost", "verify_result", "completed"):
                self.assertIn(expected, kinds)
            state = json.loads(store.state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["status"], "completed")
            self.assertEqual(state["tasks"][0]["state"], "done")
            self.assertEqual(state["tasks"][0]["model_used"], "provider-a/model-a")
            self.assertFalse(state["running"])

    def test_verify_failure_retries_are_additional_attempts(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            supervisor, queue, store, ledger = _make_env(
                tmp_path,
                [
                    Task(
                        id="t1",
                        title="Fails verify",
                        model="provider-a/model-a",
                        commit_required=False,
                        retries=1,
                        verify_commands=('python3 -c "import sys; sys.exit(2)"',),
                    )
                ],
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.PARTIAL_FAILURE)
            task = queue.get("t1")
            self.assertEqual(task.state, TaskState.FAILED)
            self.assertEqual(task.attempts, 2)
            self.assertTrue((task.last_error or "").startswith("verify_failed:"))
            kinds = _ledger_kinds(ledger)
            self.assertEqual(kinds.count("verify_failed"), 2)
            self.assertEqual(kinds.count("retry"), 1)
            self.assertNotIn("model_fallback", kinds)

    def test_dependency_failure_blocks_dependents(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            supervisor, queue, store, ledger = _make_env(
                tmp_path,
                [
                    Task(
                        id="a",
                        model="provider-a/model-a",
                        commit_required=False,
                        retries=0,
                        verify_commands=('python3 -c "import sys; sys.exit(1)"',),
                    ),
                    Task(
                        id="b",
                        model="provider-a/model-a",
                        deps=("a",),
                        commit_required=False,
                    ),
                ],
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.PARTIAL_FAILURE)
            self.assertEqual(queue.get("a").state, TaskState.FAILED)
            self.assertEqual(queue.get("b").state, TaskState.BLOCKED)
            self.assertIn("dependency_failed:a", queue.get("b").last_error or "")
            self.assertNotIn("start", [e.get("kind") for e in ledger.read_all() if e.get("task_id") == "b"])

    def test_missing_repo_blocks_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            supervisor, queue, store, _ledger = _make_env(
                tmp_path,
                [
                    Task(
                        id="t1",
                        model="provider-a/model-a",
                        repo=str(tmp_path / "does-not-exist"),
                        commit_required=False,
                    )
                ],
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.PARTIAL_FAILURE)
            self.assertEqual(queue.get("t1").state, TaskState.BLOCKED)
            self.assertIn("repo_missing", queue.get("t1").last_error or "")

    def test_restore_skips_completed_tasks_and_runs_remaining(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            store = StateStore(tmp_path / "state")
            store.save(
                {
                    "tasks": [
                        {"id": "t1", "state": "done", "attempts": 1},
                        {"id": "t2", "state": "pending", "attempts": 0},
                    ]
                }
            )
            supervisor, queue, store, ledger = _make_env(
                tmp_path,
                [
                    Task(id="t1", model="provider-a/model-a", commit_required=False),
                    Task(id="t2", model="provider-a/model-a", commit_required=False),
                ],
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.COMPLETED)
            self.assertEqual(queue.get("t1").state, TaskState.DONE)
            self.assertEqual(queue.get("t2").state, TaskState.DONE)
            starts = [
                event for event in ledger.read_all() if event.get("kind") == "start"
            ]
            self.assertEqual([event["task_id"] for event in starts], ["t2"])


class SupervisorStopTests(unittest.TestCase):
    def test_stop_before_run_marks_tasks_stopped_with_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            store = StateStore(tmp_path / "state")
            store.request_stop("maintenance")
            supervisor, queue, store, ledger = _make_env(
                tmp_path,
                [
                    Task(id="t1", model="provider-a/model-a", commit_required=False),
                    Task(id="t2", model="provider-a/model-a", commit_required=False),
                ],
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.STOPPED)
            self.assertEqual(report.stop_reason, "maintenance")
            self.assertTrue(
                all(task.state is TaskState.STOPPED for task in queue.tasks())
            )
            stops = [
                event for event in ledger.read_all() if event.get("kind") == "stop"
            ]
            self.assertTrue(stops)
            self.assertEqual(stops[-1]["reason"], "maintenance")
            state = json.loads(store.state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["status"], "stopped")
            self.assertEqual(state["stop_reason"], "maintenance")

    def test_stop_during_active_task_lets_active_finish_and_skips_next(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            store = StateStore(tmp_path / "state")

            def on_start(task, workspace):
                store.request_stop("operator stop")
                return HarnessResult(completed=True, exit_code=0)

            supervisor, queue, store, ledger = _make_env(
                tmp_path,
                [
                    Task(id="t1", model="provider-a/model-a", commit_required=False),
                    Task(id="t2", model="provider-a/model-a", commit_required=False),
                ],
                harness_factory=lambda task: FakeHarness(on_start),
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.STOPPED)
            self.assertEqual(queue.get("t1").state, TaskState.DONE)
            self.assertEqual(queue.get("t2").state, TaskState.STOPPED)
            events = ledger.read_all()
            self.assertEqual(
                [e["task_id"] for e in events if e.get("kind") == "start"],
                ["t1"],
            )
            self.assertEqual(events[-1]["kind"], "stop")
            self.assertEqual(events[-1]["reason"], "operator stop")

    def test_stop_after_boundary_ends_batch_cleanly_before_rest(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            supervisor, queue, store, ledger = _make_env(
                tmp_path,
                [
                    Task(id="a", model="provider-a/model-a", commit_required=False),
                    Task(id="b", model="provider-a/model-a", commit_required=False),
                ],
                stop_after="a",
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.COMPLETED)
            self.assertTrue(report.boundary_reached)
            self.assertEqual(report.stop_reason, "stop_after:a")
            self.assertEqual(queue.get("a").state, TaskState.DONE)
            self.assertNotEqual(queue.get("b").state, TaskState.DONE)
            self.assertNotIn(
                "start",
                [
                    e.get("kind")
                    for e in ledger.read_all()
                    if e.get("task_id") == "b"
                ],
            )
            state = json.loads(store.state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["status"], "stopped_after_boundary")
            self.assertEqual(state["stop_reason"], "stop_after:a")
            kinds = _ledger_kinds(ledger)
            self.assertIn("stop_after_reached", kinds)
            self.assertIn("stop", kinds)

    def test_fail_fast_task_is_not_rerun_after_stop_resume_cycle(self):
        # A STOP/resume cycle must not resurrect a fail-fast (retry=False)
        # task: it stays FAILED across the stop, and the next run must not
        # spend another paid harness attempt on it.
        from autopilot.cli.controls import apply_stop

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            starts: list[str] = []

            def on_start(task, workspace):
                starts.append(task.id)
                if task.id == "t1":
                    return HarnessResult(
                        completed=False,
                        exit_code=1,
                        error="authentication failed",
                        error_kind="auth",
                    )
                return HarnessResult(completed=True, exit_code=0, summary="ok")

            tasks = [
                Task(id="t1", model="provider-a/model-a", commit_required=False),
                Task(id="t2", model="provider-a/model-a", commit_required=False),
            ]
            supervisor, queue, store, ledger = _make_env(
                tmp_path,
                tasks,
                harness_factory=lambda task: FakeHarness(on_start),
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.PARTIAL_FAILURE)
            self.assertEqual(queue.get("t1").state, TaskState.FAILED)
            self.assertEqual(queue.get("t2").state, TaskState.DONE)
            self.assertEqual(starts, ["t1", "t2"])

            # Operator STOP, then clears it before the next run.
            result = apply_stop(store.state_dir, "maintenance")
            self.assertTrue(result.ok)
            (store.state_dir / "STOP").unlink()
            state = json.loads(store.state_path.read_text(encoding="utf-8"))
            by_id = {task["id"]: task for task in state["tasks"]}
            self.assertEqual(by_id["t1"]["state"], "failed")
            self.assertIn("authentication failed", str(by_id["t1"]["last_error"]))

            # Second run: t1 must not be claimed again; t2 is already done.
            supervisor2, queue2, _store2, _ledger2 = _make_env(
                tmp_path,
                [
                    Task(
                        id="t1",
                        model="provider-a/model-a",
                        commit_required=False,
                    ),
                    Task(
                        id="t2",
                        model="provider-a/model-a",
                        commit_required=False,
                    ),
                ],
                harness_factory=lambda task: FakeHarness(on_start),
            )
            supervisor2.run()
            self.assertEqual(starts, ["t1", "t2"])
            self.assertEqual(queue2.get("t1").state, TaskState.FAILED)
            self.assertEqual(queue2.get("t1").attempts, 1)
            self.assertEqual(queue2.get("t2").state, TaskState.DONE)


class SupervisorRestartRecoveryTests(unittest.TestCase):
    def test_restart_requeues_active_task_with_valid_lease(self):
        # Regression: a crash/SIGKILL leaves the active task in state.json
        # with a lease that is still valid. The new supervisor holds the
        # leader lock, so that lease cannot belong to a live run; waiting for
        # the lease TTL (default 3600s) stalled recovery with a partial
        # failure and zero progress. The runner must requeue it the same way
        # the watchdog does when the lock is free.
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            seed_store = StateStore(tmp_path / "state")
            now = time.time()
            seed_store.save(
                {
                    "status": "running",
                    "running": True,
                    "current_task": "setup",
                    "tasks": [
                        {
                            "id": "setup",
                            "state": "running",
                            "attempts": 1,
                            "lease_owner": "supervisor",
                            "leased_at": now - 5,
                            "lease_expires_at": now + 3595,
                        }
                    ],
                }
            )
            starts: list[str] = []

            def on_start(task, workspace):
                starts.append(task.id)
                return HarnessResult(completed=True, exit_code=0, summary="ok")

            supervisor, queue, store, ledger = _make_env(
                tmp_path,
                [
                    Task(
                        id="setup",
                        title="Setup before crash",
                        model="provider-a/model-a",
                        commit_required=False,
                        lease_seconds=3600,
                        retries=1,
                    ),
                    Task(
                        id="after",
                        title="After setup",
                        model="provider-a/model-a",
                        deps=("setup",),
                        commit_required=False,
                    ),
                ],
                harness_factory=lambda task: FakeHarness(on_start),
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.COMPLETED)
            self.assertEqual(starts, ["setup", "after"])
            # The crashed attempt is counted, then the resumed run completes
            # within the retry budget (one of two attempts allowed).
            self.assertEqual(queue.get("setup").attempts, 2)
            self.assertEqual(queue.get("setup").state, TaskState.DONE)
            self.assertEqual(queue.get("after").state, TaskState.DONE)
            recovered = [
                event
                for event in ledger.read_all()
                if event.get("kind") == "stale_lease_recovered"
            ]
            self.assertEqual(len(recovered), 1)
            self.assertEqual(recovered[0]["task_id"], "setup")
            self.assertEqual(recovered[0]["old"], "running")
            self.assertEqual(recovered[0]["new"], "ready")
            self.assertEqual(store.load()["status"], "completed")

    def test_restart_blocks_active_task_with_exhausted_retries(self):
        # Regression: crash recovery must not spend an attempt the retry
        # budget does not allow. The crashed attempt counts, so an active task
        # with attempts > retries is blocked instead of being rerun (the old
        # recovery ignored the budget and paid for an extra attempt).
        for retries, attempts in ((0, 1), (1, 2)):
            with self.subTest(retries=retries, attempts=attempts):
                with tempfile.TemporaryDirectory() as tmp:
                    tmp_path = Path(tmp)
                    seed_store = StateStore(tmp_path / "state")
                    now = time.time()
                    seed_store.save(
                        {
                            "status": "running",
                            "running": True,
                            "current_task": "setup",
                            "tasks": [
                                {
                                    "id": "setup",
                                    "state": "running",
                                    "attempts": attempts,
                                    "retries": retries,
                                    "lease_owner": "supervisor",
                                    "leased_at": now - 5,
                                    "lease_expires_at": now + 3595,
                                }
                            ],
                        }
                    )
                    starts: list[str] = []

                    def on_start(task, workspace):
                        starts.append(task.id)
                        return HarnessResult(completed=True, exit_code=0, summary="ok")

                    supervisor, queue, store, ledger = _make_env(
                        tmp_path,
                        [
                            Task(
                                id="setup",
                                title="Exhausted setup",
                                model="provider-a/model-a",
                                commit_required=False,
                                lease_seconds=3600,
                                retries=retries,
                            )
                        ],
                        harness_factory=lambda task: FakeHarness(on_start),
                    )
                    report = supervisor.run()
                    self.assertEqual(report.outcome, RunOutcome.PARTIAL_FAILURE)
                    self.assertEqual(starts, [])
                    task = queue.get("setup")
                    self.assertEqual(task.state, TaskState.BLOCKED)
                    self.assertEqual(task.attempts, attempts)
                    self.assertEqual(task.last_error, "retries_exhausted")
                    blocked = [
                        event
                        for event in ledger.read_all()
                        if event.get("kind") == "stale_lease_recovered"
                        and event.get("new") == "blocked"
                    ]
                    self.assertEqual(len(blocked), 1)
                    self.assertEqual(blocked[0]["task_id"], "setup")
                    self.assertEqual(store.load()["tasks"][0]["state"], "blocked")


class SupervisorDependencyRetryTests(unittest.TestCase):
    def test_targeted_retry_resumes_blocked_dependent(self):
        # Regression: after t1 fails terminally and the operator retries only
        # t1, t2 (blocked by t1) must resume when t1 completes instead of
        # being stranded in BLOCKED. This is the real
        # `autopilot retry --task t1` + `autopilot run` flow.
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            attempts: dict[str, int] = {}

            def on_start(task, workspace):
                attempts[task.id] = attempts.get(task.id, 0) + 1
                if task.id == "t1" and attempts["t1"] == 1:
                    return HarnessResult(
                        completed=False, exit_code=1, summary="boom"
                    )
                return HarnessResult(completed=True, exit_code=0, summary="ok")

            tasks = [
                Task(
                    id="t1",
                    title="First",
                    model="provider-a/model-a",
                    commit_required=False,
                    retries=0,
                ),
                Task(
                    id="t2",
                    title="Second",
                    model="provider-a/model-a",
                    deps=("t1",),
                    commit_required=False,
                ),
            ]
            supervisor, queue, store, _ledger = _make_env(
                tmp_path,
                tasks,
                harness_factory=lambda task: FakeHarness(on_start),
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.PARTIAL_FAILURE)
            self.assertIn(queue.get("t1").state, (TaskState.FAILED, TaskState.BLOCKED))
            # t2 must be blocked by t1's terminal failure and stay stuck
            # behind a targeted retry that only requeues t1.
            self.assertEqual(queue.get("t2").state, TaskState.BLOCKED)

            # Targeted retry of t1 only.
            retried = apply_retry_blocked(store.state_dir, task_id="t1")
            self.assertTrue(retried.ok)
            by_id = {t["id"]: t for t in store.load()["tasks"]}
            self.assertEqual(by_id["t1"]["state"], "ready")
            self.assertEqual(by_id["t2"]["state"], "blocked")

            # New process/rider over the same state: t1 must finish and t2
            # must resume automatically once t1 is done.
            supervisor2, queue2, _store2, _ledger2 = _make_env(
                tmp_path,
                [
                    Task(
                        id="t1",
                        title="First",
                        model="provider-a/model-a",
                        commit_required=False,
                        retries=0,
                    ),
                    Task(
                        id="t2",
                        title="Second",
                        model="provider-a/model-a",
                        deps=("t1",),
                        commit_required=False,
                    ),
                ],
                harness_factory=lambda task: FakeHarness(on_start),
            )
            report2 = supervisor2.run()
            self.assertEqual(report2.outcome, RunOutcome.COMPLETED)
            self.assertEqual(attempts["t1"], 2)
            self.assertEqual(attempts["t2"], 1)
            self.assertEqual(queue2.get("t1").state, TaskState.DONE)
            self.assertEqual(queue2.get("t2").state, TaskState.DONE)


class SupervisorCostTests(unittest.TestCase):
    def test_cost_cap_unknown_estimate_blocks_before_claim(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            policy = Policy(
                max_task_cost_usd=0.10, require_cost_estimate=True
            )
            supervisor, queue, store, ledger = _make_env(
                tmp_path,
                [Task(id="t1", model="provider-a/model-a", commit_required=False)],
                policy=policy,
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.COST_STOPPED)
            self.assertEqual(queue.get("t1").state, TaskState.READY)
            self.assertEqual(queue.get("t1").attempts, 0)
            kinds = _ledger_kinds(ledger)
            self.assertIn("cost_blocked", kinds)
            self.assertIn("cost_stop", kinds)
            state = json.loads(store.state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["status"], "cost_stopped")
            self.assertIn("cost_cap", state["stop_reason"])

            # Round 33: cost_blocked/cost_stop replaced the paired ``stop``
            # event, so a ledger rebuild used to lose the run reason/status.
            rebuilt = rebuild_state_from_ledger(ledger.read_all())
            self.assertEqual(rebuilt["status"], "cost_stopped")
            self.assertEqual(rebuilt["stop_reason"], state["stop_reason"])

    def test_cost_cap_breach_after_run_hard_stops_without_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            policy = Policy(max_task_cost_usd=0.10)
            supervisor, queue, store, ledger = _make_env(
                tmp_path,
                [
                    Task(
                        id="t1",
                        model="provider-a/model-a",
                        commit_required=False,
                        retries=3,
                    )
                ],
                policy=policy,
                harness_factory=lambda task: OpenCodeHarness(
                    auto_complete=True,
                    stub_estimate_usd=0.05,
                    stub_cost_usd=0.50,
                ),
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.COST_STOPPED)
            task = queue.get("t1")
            self.assertEqual(task.state, TaskState.BLOCKED)
            self.assertEqual(task.attempts, 1)
            self.assertEqual(task.last_error, "cost_cap_exceeded")
            self.assertEqual(_ledger_kinds(ledger).count("cost_blocked"), 1)

    def test_cost_cap_breach_after_run_rebuild_keeps_stop_reason(self):
        # Regression (round 33): a spend-cap breach after the run writes
        # ``cost_blocked``/``cost_stop`` but no paired ``stop`` event, so a
        # ledger rebuild (corrupt state, watchdog recovery,
        # ``--rebuild-state``) used to drop the terminal status/reason.
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            policy = Policy(max_task_cost_usd=0.10)
            supervisor, queue, store, ledger = _make_env(
                tmp_path,
                [
                    Task(
                        id="t1",
                        model="provider-a/model-a",
                        commit_required=False,
                        retries=3,
                    )
                ],
                policy=policy,
                harness_factory=lambda task: OpenCodeHarness(
                    auto_complete=True,
                    stub_estimate_usd=0.05,
                    stub_cost_usd=0.50,
                ),
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.COST_STOPPED)
            live = json.loads(store.state_path.read_text(encoding="utf-8"))
            self.assertEqual(live["status"], "cost_stopped")
            self.assertEqual(live["stop_reason"], "cost_cap:t1")

            rebuilt = rebuild_state_from_ledger(ledger.read_all())
            self.assertEqual(rebuilt["status"], "cost_stopped")
            self.assertEqual(rebuilt["stop_reason"], "cost_cap:t1")
            self.assertEqual(
                {task["id"]: task["state"] for task in rebuilt["tasks"]},
                {task["id"]: task["state"] for task in live["tasks"]},
            )

            # Watchdog/``--rebuild-state`` path: corrupt state is replaced.
            store.state_path.write_text("{broken", encoding="utf-8")
            saved = store.rebuild_from_ledger()
            self.assertEqual(saved["status"], "cost_stopped")
            self.assertEqual(saved["stop_reason"], "cost_cap:t1")

    def test_uncapped_run_records_reported_and_unknown_cost(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            supervisor, queue, _store, ledger = _make_env(
                tmp_path,
                [
                    Task(
                        id="t1",
                        model="provider-a/model-a",
                        commit_required=False,
                    )
                ],
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.COMPLETED)
            self.assertEqual(report.cost["unknown_count"], 1)
            self.assertEqual(report.cost["reported_usd"], 0.0)


class SupervisorFallbackTests(unittest.TestCase):
    def test_rate_limit_falls_back_to_next_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            seen: list[str] = []

            def behavior(task, workspace):
                seen.append(task.model or "")
                if task.model == "provider-a/model-a":
                    return HarnessResult(
                        completed=False,
                        exit_code=1,
                        error="429 rate limit exceeded",
                        error_kind="rate_limit",
                    )
                return HarnessResult(completed=True, exit_code=0, cost_usd=0.01)

            supervisor, queue, store, ledger = _make_env(
                tmp_path,
                [
                    Task(
                        id="t1",
                        model="provider-a/model-a",
                        fallback_model="provider-a/model-b, provider-b/model-c",
                        commit_required=False,
                    )
                ],
                harness_factory=lambda task: FakeHarness(behavior),
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.COMPLETED)
            self.assertEqual(seen, ["provider-a/model-a", "provider-a/model-b"])
            events = ledger.read_all()
            fallback = [e for e in events if e.get("kind") == "model_fallback"]
            self.assertEqual(len(fallback), 1)
            self.assertEqual(fallback[0]["to_model"], "provider-a/model-b")
            completed = [e for e in events if e.get("kind") == "completed"]
            self.assertEqual(completed[0]["model"], "provider-a/model-b")
            state = json.loads(store.state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["tasks"][0]["model_used"], "provider-a/model-b")

    def test_auth_failure_fails_fast_without_fallback_or_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            seen: list[str] = []

            def behavior(task, workspace):
                seen.append(task.model or "")
                return HarnessResult(
                    completed=False,
                    exit_code=1,
                    error="401 unauthorized: invalid api key",
                    error_kind="auth",
                )

            supervisor, queue, _store, ledger = _make_env(
                tmp_path,
                [
                    Task(
                        id="t1",
                        model="provider-a/model-a",
                        fallback_model="provider-a/model-b",
                        retries=2,
                        commit_required=False,
                    )
                ],
                harness_factory=lambda task: FakeHarness(behavior),
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.PARTIAL_FAILURE)
            self.assertEqual(seen, ["provider-a/model-a"])
            task = queue.get("t1")
            self.assertEqual(task.state, TaskState.FAILED)
            self.assertEqual(task.attempts, 1)
            kinds = _ledger_kinds(ledger)
            self.assertNotIn("model_fallback", kinds)
            self.assertNotIn("retry", kinds)

    def test_verification_failure_does_not_fall_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            seen: list[str] = []

            def behavior(task, workspace):
                seen.append(task.model or "")
                return HarnessResult(completed=True, exit_code=0)

            supervisor, queue, _store, ledger = _make_env(
                tmp_path,
                [
                    Task(
                        id="t1",
                        model="provider-a/model-a",
                        fallback_model="provider-a/model-b",
                        retries=1,
                        commit_required=False,
                        verify_commands=('python3 -c "import sys; sys.exit(1)"',),
                    )
                ],
                harness_factory=lambda task: FakeHarness(behavior),
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.PARTIAL_FAILURE)
            self.assertEqual(
                seen, ["provider-a/model-a", "provider-a/model-a"]
            )
            self.assertNotIn("model_fallback", _ledger_kinds(ledger))

    def test_profile_model_chain_is_used_with_source_attribution(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            profiles = parse_profiles(
                {
                    "profiles": {
                        "profile-a": {
                            "model": "provider-a/model-a",
                            "source": "vendor documentation",
                            "provider": "provider-a",
                            "fallback": ["provider-a/model-b"],
                        }
                    }
                }
            )
            seen: list[str] = []

            def behavior(task, workspace):
                seen.append(task.model or "")
                if task.model == "provider-a/model-a":
                    return HarnessResult(
                        completed=False,
                        exit_code=1,
                        error="quota exceeded",
                        error_kind="quota",
                    )
                return HarnessResult(completed=True, exit_code=0)

            supervisor, queue, _store, ledger = _make_env(
                tmp_path,
                [
                    Task(
                        id="t1",
                        model="profile-a",
                        commit_required=False,
                    )
                ],
                profiles=profiles,
                harness_factory=lambda task: FakeHarness(behavior),
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.COMPLETED)
            self.assertEqual(seen, ["provider-a/model-a", "provider-a/model-b"])
            start_events = [
                e for e in ledger.read_all() if e.get("kind") == "start"
            ]
            self.assertEqual(start_events[0]["source"], "vendor documentation")


class SupervisorCommitTests(unittest.TestCase):
    def _git_repo(self, root: Path) -> Path:
        repo = root / "repo"
        repo.mkdir()
        subprocess.run(
            ["git", "init", "-q", "-b", "experimental"], cwd=repo, check=True
        )
        subprocess.run(
            ["git", "config", "user.name", "Test User"], cwd=repo, check=True
        )
        subprocess.run(
            ["git", "config", "user.email", "test@example.invalid"],
            cwd=repo,
            check=True,
        )
        (repo / "README.txt").write_text("initial\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "initial"], cwd=repo, check=True)
        return repo

    def test_verified_work_is_committed_and_push_stays_skipped_by_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = self._git_repo(tmp_path)
            supervisor, queue, store, ledger = _make_env(
                tmp_path,
                [
                    Task(
                        id="t1",
                        title="Add change",
                        model="provider-a/model-a",
                        repo=str(repo),
                        branch="experimental",
                        commit_required=True,
                    )
                ],
                harness_factory=lambda task: OpenCodeHarness(
                    auto_complete=True, write_files={"change.txt": "verified\n"}
                ),
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.COMPLETED)
            self.assertEqual(queue.get("t1").state, TaskState.DONE)
            subject = subprocess.run(
                ["git", "log", "-1", "--pretty=%s"],
                cwd=repo,
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            self.assertIn("autopilot: t1", subject)
            events = ledger.read_all()
            self.assertIn("commit", [e.get("kind") for e in events])
            push_skipped = [
                e for e in events if e.get("kind") == "push_skipped"
            ]
            self.assertEqual(push_skipped[0]["reason"], "push_not_enabled")

    @staticmethod
    def _noop_harness(task, workspace):
        return HarnessResult(
            completed=True,
            exit_code=0,
            summary="fake completed",
            changed_files=[],
        )

    def test_missing_required_commit_blocks_when_retry_budget_exhausted(self):
        # Regression: a missing required commit left the task VERIFIED, a
        # non-terminal state that is neither claimable nor requeued on a
        # restart and invisible to the default retry control.
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = self._git_repo(tmp_path)
            supervisor, queue, store, ledger = _make_env(
                tmp_path,
                [
                    Task(
                        id="t1",
                        model="provider-a/model-a",
                        repo=str(repo),
                        commit_required=True,
                    )
                ],
                harness_factory=lambda task: FakeHarness(self._noop_harness),
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.PARTIAL_FAILURE)
            task = queue.get("t1")
            self.assertEqual(task.state, TaskState.BLOCKED)
            self.assertEqual(task.last_error, "retries_exhausted")
            self.assertEqual(task.attempts, 1)
            kinds = _ledger_kinds(ledger)
            self.assertEqual(kinds.count("missing_commit"), 1)
            self.assertNotIn("completed", kinds)
            state = json.loads(store.state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["tasks"][0]["state"], "blocked")

    def test_missing_required_commit_retries_then_blocks_at_budget(self):
        # With budget left the missing commit must retry like any other
        # failed attempt; the second attempt then exhausts the budget and
        # blocks instead of parking the task in VERIFIED forever.
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = self._git_repo(tmp_path)
            supervisor, queue, store, ledger = _make_env(
                tmp_path,
                [
                    Task(
                        id="t1",
                        model="provider-a/model-a",
                        repo=str(repo),
                        commit_required=True,
                        retries=1,
                    )
                ],
                harness_factory=lambda task: FakeHarness(self._noop_harness),
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.PARTIAL_FAILURE)
            task = queue.get("t1")
            self.assertEqual(task.state, TaskState.BLOCKED)
            self.assertEqual(task.last_error, "retries_exhausted")
            self.assertEqual(task.attempts, 2)
            kinds = _ledger_kinds(ledger)
            self.assertEqual(kinds.count("missing_commit"), 2)
            self.assertEqual(kinds.count("retry"), 1)
            self.assertNotIn("completed", kinds)
            state = json.loads(store.state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["tasks"][0]["state"], "blocked")

    def test_missing_required_commit_retry_can_succeed_and_complete(self):
        # The retry route must not just burn attempts: when the next attempt
        # produces the missing commit, the task completes and the run reports
        # success rather than sticking at the earlier failed attempt.
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = self._git_repo(tmp_path)
            attempts = {"count": 0}

            def flaky_harness(task, workspace):
                attempts["count"] += 1
                if attempts["count"] > 1:
                    (workspace / "change.txt").write_text("change\n")
                return HarnessResult(
                    completed=True,
                    exit_code=0,
                    summary="fake completed",
                    changed_files=["change.txt"] if attempts["count"] > 1 else [],
                )

            supervisor, queue, store, ledger = _make_env(
                tmp_path,
                [
                    Task(
                        id="t1",
                        model="provider-a/model-a",
                        repo=str(repo),
                        commit_required=True,
                        retries=1,
                    )
                ],
                harness_factory=lambda task: FakeHarness(flaky_harness),
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.COMPLETED)
            task = queue.get("t1")
            self.assertEqual(task.state, TaskState.DONE)
            self.assertEqual(task.attempts, 2)
            kinds = _ledger_kinds(ledger)
            self.assertEqual(kinds.count("missing_commit"), 1)
            self.assertEqual(kinds.count("commit"), 1)
            self.assertEqual(kinds.count("completed"), 1)
            subject = subprocess.run(
                ["git", "log", "-1", "--pretty=%s"],
                cwd=repo,
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            self.assertIn("autopilot: t1", subject)

    def test_restart_does_not_retry_missing_commit_after_budget_exhausted(self):
        # Regression: restarting with a VERIFIED task neither retried nor
        # recovered it. An exhausted task must stay blocked across restarts,
        # and a restart must not spend another attempt or commit leftover
        # work as if the task were ready.
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = self._git_repo(tmp_path)
            tasks = [
                Task(
                    id="t1",
                    model="provider-a/model-a",
                    repo=str(repo),
                    commit_required=True,
                )
            ]
            supervisor, queue, store, ledger = _make_env(
                tmp_path,
                tasks,
                harness_factory=lambda task: FakeHarness(self._noop_harness),
            )
            first = supervisor.run()
            self.assertEqual(first.outcome, RunOutcome.PARTIAL_FAILURE)
            self.assertEqual(queue.get("t1").state, TaskState.BLOCKED)
            self.assertEqual(queue.get("t1").attempts, 1)

            def committing_harness(task, workspace):
                (workspace / "change.txt").write_text("change\n")
                return HarnessResult(
                    completed=True,
                    exit_code=0,
                    summary="fake completed",
                    changed_files=["change.txt"],
                )

            _supervisor2, second_queue, _store2, _ledger2 = _make_env(
                tmp_path,
                tasks,
                harness_factory=lambda task: FakeHarness(committing_harness),
            )
            second = _supervisor2.run()
            self.assertEqual(second.outcome, RunOutcome.PARTIAL_FAILURE)
            self.assertEqual(second_queue.get("t1").state, TaskState.BLOCKED)
            self.assertEqual(second_queue.get("t1").attempts, 1)
            subject = subprocess.run(
                ["git", "log", "-1", "--pretty=%s"],
                cwd=repo,
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            self.assertNotIn("autopilot: t1", subject)
            self.assertFalse((repo / "change.txt").exists())


class _CrashAfterStopAfterReached(Supervisor):
    """Simulates a crash between the paired boundary ledger writes."""

    def _ledger(self, kind, task_id=None, **fields):
        super()._ledger(kind, task_id=task_id, **fields)
        if kind == "stop_after_reached":
            raise RuntimeError(
                "simulated crash between paired ledger writes"
            )


class StopAfterBoundaryRebuildTests(unittest.TestCase):
    def test_crash_between_boundary_writes_rebuilds_stopped_after_boundary(self):
        # Regression: runners persist ``stop_after_reached`` before the paired
        # ``stop``; if the process dies in that window, watchdog rebuild must
        # still classify the run as ``stopped_after_boundary`` instead of
        # silently dropping the boundary outcome.
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "repo"
            repo.mkdir()
            tasks = [
                Task(
                    id="t1",
                    title="one",
                    model="provider-a/model-a",
                    commit_required=False,
                    verify=False,
                    repo=str(repo),
                ),
                Task(
                    id="t2",
                    title="two",
                    model="provider-a/model-a",
                    commit_required=False,
                    verify=False,
                    repo=str(repo),
                ),
                Task(
                    id="t3",
                    title="three",
                    model="provider-a/model-a",
                    commit_required=False,
                    verify=False,
                    repo=str(repo),
                ),
            ]
            store = StateStore(tmp_path / "state")
            ledger = Ledger(store.ledger_path)
            queue = Queue(tasks, ledger=ledger, stop_after="t2")
            supervisor = _CrashAfterStopAfterReached(
                queue,
                store,
                ledger,
                Policy(state_dir=store.state_dir),
                harness_factory=lambda task: FakeHarness(
                    lambda task, workspace: HarnessResult(
                        completed=True, summary="ok"
                    )
                ),
                poll_interval_s=0.01,
            )
            with self.assertRaises(RuntimeError):
                supervisor.run()

            kinds = _ledger_kinds(ledger)
            self.assertIn("stop_after_reached", kinds)
            self.assertNotIn("stop", kinds)  # crash before the paired stop

            rebuilt = rebuild_state_from_ledger(ledger.read_all())
            self.assertEqual(rebuilt["stop_reason"], "stop_after:t2")
            self.assertEqual(rebuilt["status"], "stopped_after_boundary")
            self.assertEqual(
                next(t["state"] for t in rebuilt["tasks"] if t["id"] == "t1"),
                "done",
            )

            # Watchdog recovery path: rebuild from the ledger and rewrite it.
            rebuilt_live = store.rebuild_from_ledger()
            self.assertEqual(rebuilt_live["status"], "stopped_after_boundary")
            saved = json.loads(store.state_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["status"], "stopped_after_boundary")
            self.assertEqual(saved["stop_reason"], "stop_after:t2")


if __name__ == "__main__":
    unittest.main()
