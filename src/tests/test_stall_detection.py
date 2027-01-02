# SPDX-License-Identifier: Apache-2.0
"""Stall-detection window, policy, and supervisor integration tests.

Plan section: 4 (stall detection uses CPU-activity windows and configurable
policy: wait / checkpoint request / stop process group / end run) and section
11 (deterministic fake harness tests).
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
from autopilot.harness.opencode import OpenCodeHarness
from autopilot.supervisor.stall import workspace_fingerprint
from autopilot.supervisor import (
    RunOutcome,
    StallDetector,
    StallPolicy,
    Supervisor,
    parse_stall_policy,
)


class FakeClock:
    def __init__(self, start: float = 0.0) -> None:
        self.now = start

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += max(float(seconds), 0.001)


class ControlledHarness(HarnessAdapter):
    name = "controlled"

    def __init__(
        self,
        *,
        complete_after: int | None = None,
        output_activity: bool = False,
    ) -> None:
        self.complete_after = complete_after
        self.output_activity = output_activity
        self.status_calls = 0
        self.output_lines = 0
        self.cancelled = False
        self.checkpoint_requests = 0
        self._status = HarnessStatus.IDLE
        self._events: list[HarnessEvent] = []

    def start(self, task, workspace):
        self._status = HarnessStatus.RUNNING
        self._events.append(HarnessEvent(kind="started", message="controlled started"))

    def poll_events(self):
        if self._status is HarnessStatus.RUNNING and self.output_activity:
            self.output_lines += 1
            self._events.append(HarnessEvent(kind="output", message="working"))
        events, self._events = self._events, []
        return events

    def status(self):
        if self._status is HarnessStatus.RUNNING:
            self.status_calls += 1
            if (
                self.complete_after is not None
                and self.status_calls >= self.complete_after
            ):
                self._status = HarnessStatus.COMPLETED
        return self._status

    def cost(self):
        return None

    def diff(self):
        return ()

    def result(self):
        return HarnessResult(
            completed=self._status is HarnessStatus.COMPLETED,
            exit_code=0 if self._status is HarnessStatus.COMPLETED else None,
            error=None if self._status is HarnessStatus.COMPLETED else "not completed",
            error_kind=None if self._status is HarnessStatus.COMPLETED else "stall",
        )

    def cancel(self):
        self.cancelled = True
        if self._status is HarnessStatus.RUNNING:
            self._status = HarnessStatus.CANCELLED
            self._events.append(HarnessEvent(kind="cancelled", message="cancelled"))

    def activity_snapshot(self):
        return {"output_lines": self.output_lines, "output_bytes": self.output_lines}

    def request_checkpoint(self):
        self.checkpoint_requests += 1
        return True


def _make_supervisor(tmp: Path, task: Task, harness, **kwargs):
    repo = tmp / "repo"
    repo.mkdir(exist_ok=True)
    if task.repo is None:
        task.repo = str(repo)
    if task.verify is None and not task.verify_commands:
        task.verify = False
    state_dir = tmp / "state"
    store = StateStore(state_dir)
    ledger = Ledger(store.ledger_path)
    queue = Queue([task], ledger=ledger)
    policy = Policy(state_dir=state_dir)
    clock = FakeClock()
    supervisor = Supervisor(
        queue,
        store,
        ledger,
        policy,
        harness_factory=lambda _task: harness,
        poll_interval_s=0.01,
        sleep_fn=clock.sleep,
        monotonic_fn=clock.monotonic,
        **kwargs,
    )
    return supervisor, queue, store, ledger


class WorkspaceFingerprintTests(unittest.TestCase):
    def test_excludes_entire_subtrees(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "work"
            state = root / "state"
            work.mkdir()
            state.mkdir()
            (work / "a.txt").write_text("a", encoding="utf-8")
            (state / "state.json").write_text("{}", encoding="utf-8")
            before = workspace_fingerprint(root, exclude_paths=[state])
            (state / "state.json").write_text(
                '{"current_task": "x"}', encoding="utf-8"
            )
            self.assertEqual(workspace_fingerprint(root, exclude_paths=[state]), before)
            self.assertNotEqual(workspace_fingerprint(root), before)

    def test_symlink_loop_does_not_raise(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a").symlink_to("b")
            (root / "b").symlink_to("a")
            (root / "keep.txt").write_text("keep", encoding="utf-8")
            before = workspace_fingerprint(root, exclude_paths=[root / "state"])
            self.assertTrue(before)
            # A loop is not an exclusion target and must not crash pruning.
            self.assertEqual(
                workspace_fingerprint(root, exclude_paths=[root / "a"]), before
            )

    def test_excludes_single_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "keep.txt").write_text("keep", encoding="utf-8")
            (root / "state.json").write_text("{}", encoding="utf-8")
            before = workspace_fingerprint(
                root, exclude_paths=[root / "state.json"]
            )
            (root / "state.json").write_text(
                '{"current_task": "x"}', encoding="utf-8"
            )
            self.assertEqual(
                workspace_fingerprint(root, exclude_paths=[root / "state.json"]),
                before,
            )
            # Relative paths resolve against the workspace root as well.
            before_relative = workspace_fingerprint(
                root, exclude_paths=["state.json"]
            )
            (root / "state.json").write_text("changed", encoding="utf-8")
            self.assertEqual(
                workspace_fingerprint(root, exclude_paths=["state.json"]),
                before_relative,
            )
            # Negative control: without the exclusion the change is visible.
            self.assertNotEqual(workspace_fingerprint(root), before_relative)

    def test_relative_paths_and_nested_excludes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pkg").mkdir()
            (root / "pkg" / "state").mkdir()
            (root / "pkg" / "keep.txt").write_text("keep", encoding="utf-8")
            before = workspace_fingerprint(
                root, exclude_paths=["pkg/state"]
            )
            (root / "pkg" / "state" / "x").write_text(
                "changing", encoding="utf-8"
            )
            self.assertEqual(
                workspace_fingerprint(root, exclude_paths=["pkg/state"]), before
            )
            (root / "pkg" / "added.txt").write_text("new", encoding="utf-8")
            self.assertNotEqual(
                workspace_fingerprint(root, exclude_paths=["pkg/state"]), before
            )

    def test_edits_beyond_five_thousand_files_are_detected(self):
        # Regression: the fingerprint used to stop walking after 5000 entries,
        # so edits to files beyond that silently looked like no activity and
        # could stall a productive task. Every file must contribute.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for index in range(12):
                directory = root / f"d{index:02d}"
                directory.mkdir()
                for offset in range(500):
                    (directory / f"f{offset:04d}.txt").write_text(
                        f"{index}-{offset}", encoding="utf-8"
                    )
            before = workspace_fingerprint(root)
            self.assertTrue(before)
            # The 5500th entry is past the old 5000-entry cap.
            (root / "d11" / "f0500.txt").write_text(
                "changed-beyond-cap", encoding="utf-8"
            )
            self.assertNotEqual(workspace_fingerprint(root), before)


class StallDetectorUnitTests(unittest.TestCase):
    def test_no_activity_across_configured_windows_flags_stall(self):
        clock = FakeClock()
        detector = StallDetector(
            10.0, windows=2, clock=clock.monotonic, cpu_sampler=lambda _pgid: 0.0
        )
        self.assertIsNone(detector.observe(now=0.0, output_count=0))
        self.assertIsNone(detector.observe(now=5.0, output_count=0))
        first = detector.observe(now=10.0, output_count=0)
        self.assertIsNotNone(first)
        self.assertFalse(first.stalled)
        self.assertEqual(first.empty_windows, 1)
        second = detector.observe(now=20.0, output_count=0)
        self.assertIsNotNone(second)
        self.assertTrue(second.stalled)
        self.assertEqual(second.empty_windows, 2)

    def test_cpu_output_events_and_workspace_activity_prevent_stall(self):
        clock = FakeClock()
        detector = StallDetector(
            10.0, windows=1, clock=clock.monotonic, cpu_sampler=lambda _pgid: 0.0
        )
        detector.observe(
            now=0.0,
            cpu_seconds=0.0,
            output_count=0,
            event_count=0,
            workspace_fingerprint="a",
        )
        obs = detector.observe(
            now=10.0,
            cpu_seconds=1.5,
            output_count=0,
            event_count=0,
            workspace_fingerprint="a",
        )
        self.assertFalse(obs.stalled)
        self.assertIn("cpu", obs.activity)
        obs = detector.observe(
            now=20.0,
            cpu_seconds=1.5,
            output_count=3,
            event_count=0,
            workspace_fingerprint="a",
        )
        self.assertFalse(obs.stalled)
        self.assertIn("output", obs.activity)
        obs = detector.observe(
            now=30.0,
            cpu_seconds=1.5,
            output_count=3,
            event_count=2,
            workspace_fingerprint="a",
        )
        self.assertFalse(obs.stalled)
        self.assertIn("events", obs.activity)
        obs = detector.observe(
            now=40.0,
            cpu_seconds=1.5,
            output_count=3,
            event_count=2,
            workspace_fingerprint="b",
        )
        self.assertFalse(obs.stalled)
        self.assertIn("workspace", obs.activity)

    def test_long_active_task_never_stalls_without_time_limit(self):
        clock = FakeClock()
        detector = StallDetector(
            10.0, windows=1, clock=clock.monotonic, cpu_sampler=lambda _pgid: 0.0
        )
        detector.observe(now=0.0, output_count=0, event_count=0)
        for index in range(1, 100):
            obs = detector.observe(
                now=index * 10.0,
                output_count=index,
                event_count=0,
            )
            self.assertIsNotNone(obs)
            self.assertFalse(obs.stalled)
            self.assertEqual(obs.empty_windows, 0)

    def test_policy_parsing_aliases_and_invalid(self):
        self.assertIs(parse_stall_policy("wait"), StallPolicy.WAIT)
        self.assertIs(
            parse_stall_policy("checkpoint"),
            StallPolicy.CHECKPOINT_REQUEST,
        )
        self.assertIs(
            parse_stall_policy("stop_process_group"),
            StallPolicy.STOP_PROCESS_GROUP,
        )
        self.assertIs(parse_stall_policy("end_run"), StallPolicy.END_RUN)
        self.assertIs(parse_stall_policy(None), StallPolicy.STOP_PROCESS_GROUP)
        with self.assertRaises(ConfigError):
            parse_stall_policy("mystery")


class SupervisorStallPolicyTests(unittest.TestCase):
    def test_default_stops_process_group_ledgers_and_clears_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            harness = ControlledHarness()
            task = Task(
                id="t1",
                model="provider-a/model-a",
                commit_required=False,
                stall_seconds=0.03,
                stall_policy="stop_process_group",
            )
            supervisor, queue, store, ledger = _make_supervisor(
                Path(tmp), task, harness
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.PARTIAL_FAILURE)
            self.assertTrue(harness.cancelled)
            self.assertEqual(queue.get("t1").state, TaskState.FAILED)
            events = ledger.read_all()
            kinds = [event["kind"] for event in events]
            for expected in (
                "stall_detected",
                "stall_action",
                "stall_process_group_stopped",
                "stall_cleared",
                "stall_state_cleared",
            ):
                self.assertIn(expected, kinds)
            detected = next(e for e in events if e["kind"] == "stall_detected")
            self.assertEqual(detected["policy"], "stop_process_group")
            self.assertIn("last_activity_window_s", detected)
            self.assertIn("task_state", detected)
            self.assertIn("harness_changed", detected)
            self.assertIn("repo_changed", detected)
            state = json.loads(store.state_path.read_text(encoding="utf-8"))
            self.assertFalse(state["running"])
            self.assertIsNone(state["current_task"])
            self.assertIsNone(state["tasks"][0]["lease_owner"])

    def test_wait_policy_keeps_running_until_completion(self):
        with tempfile.TemporaryDirectory() as tmp:
            harness = ControlledHarness(complete_after=6)
            task = Task(
                id="t1",
                model="provider-a/model-a",
                commit_required=False,
                stall_seconds=0.03,
                stall_policy="wait",
            )
            supervisor, queue, _store, ledger = _make_supervisor(
                Path(tmp), task, harness
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.COMPLETED)
            self.assertEqual(queue.get("t1").state, TaskState.DONE)
            self.assertFalse(harness.cancelled)
            kinds = [event["kind"] for event in ledger.read_all()]
            self.assertIn("stall_detected", kinds)
            self.assertIn("stall_wait", kinds)
            self.assertNotIn("stall_process_group_stopped", kinds)

    def test_checkpoint_policy_requests_checkpoint_and_continues(self):
        with tempfile.TemporaryDirectory() as tmp:
            harness = ControlledHarness(complete_after=6)
            task = Task(
                id="t1",
                model="provider-a/model-a",
                commit_required=False,
                stall_seconds=0.03,
                stall_policy="checkpoint_request",
            )
            supervisor, queue, _store, ledger = _make_supervisor(
                Path(tmp), task, harness
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.COMPLETED)
            self.assertGreaterEqual(harness.checkpoint_requests, 1)
            self.assertFalse(harness.cancelled)
            events = ledger.read_all()
            kinds = [event["kind"] for event in events]
            self.assertIn("stall_checkpoint_requested", kinds)
            checkpoint = next(
                e for e in events if e["kind"] == "stall_checkpoint_requested"
            )
            self.assertTrue(checkpoint["delivered"])

    def test_end_run_policy_ends_run_with_stalled_outcome(self):
        with tempfile.TemporaryDirectory() as tmp:
            harness = ControlledHarness()
            task = Task(
                id="t1",
                model="provider-a/model-a",
                commit_required=False,
                stall_seconds=0.03,
                stall_policy="end_run",
            )
            supervisor, queue, store, ledger = _make_supervisor(
                Path(tmp), task, harness
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.STALLED)
            self.assertEqual(report.stop_reason, "stall:t1")
            self.assertTrue(harness.cancelled)
            self.assertEqual(queue.get("t1").state, TaskState.FAILED)
            kinds = [event["kind"] for event in ledger.read_all()]
            self.assertIn("stall_end_run", kinds)
            self.assertIn("stall_process_group_stopped", kinds)
            state = json.loads(store.state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["status"], "stalled")
            self.assertEqual(state["stop_reason"], "stall:t1")

    def test_active_output_prevents_stall_until_completion(self):
        with tempfile.TemporaryDirectory() as tmp:
            harness = ControlledHarness(complete_after=8, output_activity=True)
            task = Task(
                id="t1",
                model="provider-a/model-a",
                commit_required=False,
                stall_seconds=0.03,
                stall_policy="stop_process_group",
            )
            supervisor, queue, _store, ledger = _make_supervisor(
                Path(tmp), task, harness
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.COMPLETED)
            self.assertEqual(queue.get("t1").state, TaskState.DONE)
            self.assertFalse(harness.cancelled)
            kinds = [event["kind"] for event in ledger.read_all()]
            self.assertNotIn("stall_detected", kinds)

    def test_stub_fake_harness_stall_policy_exercised(self):
        with tempfile.TemporaryDirectory() as tmp:
            harness = OpenCodeHarness(auto_complete=False)
            task = Task(
                id="t1",
                model="provider-a/model-a",
                commit_required=False,
                stall_seconds=0.03,
                stall_policy="stop_process_group",
            )
            supervisor, queue, _store, ledger = _make_supervisor(
                Path(tmp), task, harness
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.PARTIAL_FAILURE)
            self.assertIs(harness.status(), HarnessStatus.CANCELLED)
            self.assertEqual(queue.get("t1").state, TaskState.FAILED)
            self.assertIn("stall_detected", [e["kind"] for e in ledger.read_all()])


if __name__ == "__main__":
    unittest.main()
