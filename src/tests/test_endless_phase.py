# SPDX-License-Identifier: Apache-2.0
"""Endless-phase rotation, memory, snapshot, progress hooks, failure cap.

Plan section: 4 (endless mode: theme rotation, persistent memory,
snapshot_before_start, check_progress, failure limit ends the phase, clean
stop at stop_after or STOP) and section 11 (endless transition tests).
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
from autopilot.core.registry import parse_registry_mapping
from autopilot.core.state import StateStore
from autopilot.harness.adapter import (
    HarnessAdapter,
    HarnessEvent,
    HarnessResult,
    HarnessStatus,
)
from autopilot.supervisor import RunOutcome, Supervisor


class RecordingHarness(HarnessAdapter):
    name = "recording"

    def __init__(self, task: Task, behavior):
        self.task = task
        self.behavior = behavior
        self._status = HarnessStatus.IDLE
        self._events: list[HarnessEvent] = []
        self._result = HarnessResult(completed=False)

    def start(self, task, workspace):
        self.task = task
        self._status = HarnessStatus.RUNNING
        self._events.append(HarnessEvent(kind="started", message="recording started"))
        outcome = self.behavior(task, workspace)
        if isinstance(outcome, HarnessResult):
            self._result = outcome
        else:
            self._result = HarnessResult(completed=bool(outcome), exit_code=0)
        self._status = (
            HarnessStatus.COMPLETED
            if self._result.completed
            else HarnessStatus.FAILED
        )

    def poll_events(self):
        events, self._events = self._events, []
        return events

    def status(self):
        return self._status

    def cost(self):
        return self._result.cost_usd

    def diff(self):
        return self._result.changed_files

    def result(self):
        return self._result

    def cancel(self):
        self._status = HarnessStatus.CANCELLED


def _run_endless(
    tmp: Path,
    *,
    repos: list[str],
    behavior,
    max_consecutive_failures: int = 2,
    max_rounds: int = 3,
    themes=None,
    check_progress: bool = False,
    snapshot_before_start: bool = True,
    tasks=None,
    stop_after=None,
    progress_hooks=None,
    store_hook=None,
    state_dir: Path | None = None,
    policy: Policy | None = None,
    retries: int | None = None,
):
    mapping = {
        "version": 2,
        "defaults": {
            "repo": repos[0],
            "branch": "experimental",
            "model": "provider-a/model-a",
            "commit_required": False,
            "verify": False,
            "retries": 0,
            "stall_seconds": 60,
        },
        "tasks": tasks or [],
        "endless": {
            "enabled": True,
            "model": "provider-a/model-a",
            "repos": [{"repo": repo, "label": Path(repo).name} for repo in repos],
            "max_consecutive_failures": max_consecutive_failures,
            "sleep_seconds": 0,
            "max_rounds": max_rounds,
            "snapshot_before_start": snapshot_before_start,
            "check_progress": check_progress,
        },
    }
    if themes is not None:
        mapping["endless"]["themes"] = themes
    if retries is not None:
        mapping["endless"]["retries"] = retries
    if stop_after is not None:
        mapping["stop_after"] = stop_after
    registry = parse_registry_mapping(mapping)
    resolved_state_dir = state_dir or (tmp / "state")
    store = StateStore(resolved_state_dir)
    ledger = Ledger(store.ledger_path)
    queue = Queue(registry.tasks, ledger=ledger, stop_after=registry.stop_after)
    records: list[Task] = []

    def factory(task: Task) -> HarnessAdapter:
        harness = RecordingHarness(task, behavior)
        original_start = harness.start

        def start_with_record(started_task, workspace):
            records.append(started_task)
            if store_hook is not None:
                store_hook(store, len(records), started_task)
            original_start(started_task, workspace)

        harness.start = start_with_record  # type: ignore[method-assign]
        return harness

    supervisor = Supervisor(
        queue,
        store,
        ledger,
        policy or Policy(state_dir=state_dir),
        registry=registry,
        harness_factory=factory,
        progress_hooks=progress_hooks,
        poll_interval_s=0.01,
    )
    report = supervisor.run()
    return supervisor, report, queue, store, ledger, records, registry


class EndlessRegistryTests(unittest.TestCase):
    def test_endless_extended_fields_and_task_stall_fields_parse(self):
        registry = parse_registry_mapping(
            {
                "version": 2,
                "defaults": {"stall_policy": "wait", "stall_windows": 2},
                "tasks": [{"id": "a"}],
                "endless": {
                    "enabled": True,
                    "model": "provider-a/model-a",
                    "repos": [{"repo": ".", "model": "provider-a/model-b"}],
                    "themes": [{"name": "t1", "prompt": "p1"}, "t2"],
                    "snapshot_before_start": False,
                    "check_progress": True,
                    "max_rounds": 2,
                    "harness": "stub",
                    "verify_commands": ["true"],
                    "commit_required": False,
                    "verify": False,
                    "retries": 1,
                    "max_consecutive_failures": 3,
                    "sleep_seconds": 0,
                },
            }
        )
        task = registry.get("a")
        self.assertEqual(task.stall_policy, "wait")
        self.assertEqual(task.stall_windows, 2)
        endless = registry.endless
        self.assertTrue(endless.enabled)
        self.assertEqual(endless.themes, ({"name": "t1", "prompt": "p1"}, "t2"))
        self.assertFalse(endless.snapshot_before_start)
        self.assertTrue(endless.check_progress)
        self.assertEqual(endless.max_rounds, 2)
        self.assertEqual(endless.harness, "stub")
        self.assertEqual(endless.verify_commands, ("true",))
        self.assertFalse(endless.commit_required)
        self.assertFalse(endless.verify)
        self.assertEqual(endless.retries, 1)
        with self.assertRaises(ConfigError):
            parse_registry_mapping(
                {
                    "tasks": [],
                    "endless": {
                        "enabled": True,
                        "model": "provider-a/model-a",
                        "max_rounds": -1,
                    },
                }
            )


class EndlessRoundRetryTests(unittest.TestCase):
    def test_failed_round_retries_same_task_before_next_round(self):
        # Regression: endless rounds used to move to the next theme without
        # retrying the failed round, leaving the failed task READY in the
        # queue (a zombie) and ignoring the configured per-round retries.
        attempts: list[str] = []

        def behavior(task, workspace):
            attempts.append(task.id)
            if len(attempts) == 1:
                return HarnessResult(
                    completed=False, exit_code=1, summary="rate_limit exceeded"
                )
            return HarnessResult(completed=True, exit_code=0, summary="ok")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            _sup, report, queue, _store, _ledger, _records, _reg = _run_endless(
                root,
                repos=[str(repo)],
                behavior=behavior,
                max_consecutive_failures=3,
                max_rounds=4,
                retries=1,
            )
            self.assertEqual(report.outcome, RunOutcome.COMPLETED)
            self.assertEqual(report.endless["end_reason"], "max_rounds")
            self.assertEqual(
                attempts,
                [
                    "endless-0001",
                    "endless-0001",  # retry of the same round, not endless-0002
                    "endless-0002",
                    "endless-0003",
                    "endless-0004",
                ],
            )
            first = queue.get("endless-0001")
            self.assertEqual(first.state, TaskState.DONE)
            self.assertEqual(first.attempts, 2)

    def test_exhausted_round_retries_block_task_and_leave_no_ready_zombie(self):
        attempts: list[str] = []

        def behavior(task, workspace):
            attempts.append(task.id)
            return HarnessResult(
                completed=False, exit_code=1, summary="rate_limit exceeded"
            )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            _sup, _report, queue, _store, _ledger, _records, _reg = _run_endless(
                root,
                repos=[str(repo)],
                behavior=behavior,
                max_consecutive_failures=10,
                max_rounds=3,
                retries=2,
            )
            # The first round spends its retries before a second round starts.
            self.assertEqual(attempts[:4], ["endless-0001"] * 3 + ["endless-0002"])
            first = queue.get("endless-0001")
            self.assertEqual(first.state, TaskState.BLOCKED)
            self.assertEqual(first.last_error, "retries_exhausted")
            self.assertNotEqual(first.state, TaskState.READY)


class EndlessPhaseTests(unittest.TestCase):
    def test_endless_progress_ignores_state_dir_inside_repo(self):
        # Regression: with the documented default layout
        # (state dir inside the workspace), autopilot's own state/ledger
        # writes must not satisfy check_progress for a no-op round.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            _sup, report, queue, store, ledger, records, _reg = _run_endless(
                root,
                repos=[str(repo)],
                behavior=lambda task, workspace: True,
                max_consecutive_failures=1,
                max_rounds=3,
                check_progress=True,
                state_dir=repo / "state",
            )
            self.assertEqual(report.endless["rounds"], 1)
            self.assertEqual(
                report.endless["end_reason"], "max_consecutive_failures"
            )
            events = [
                event
                for event in ledger.read_all()
                if event["kind"] == "endless_no_progress"
            ]
            self.assertEqual(len(events), 1)
            self.assertFalse(events[0]["changed"])
            self.assertEqual(len(records), 1)

    def test_rotation_memory_snapshot_and_clean_max_rounds_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo_a = root / "repo-a"
            repo_b = root / "repo-b"
            repo_a.mkdir()
            repo_b.mkdir()
            _sup, report, queue, store, ledger, records, _reg = _run_endless(
                root,
                repos=[str(repo_a), str(repo_b)],
                behavior=lambda task, workspace: True,
                max_rounds=3,
                themes=["alpha", "beta"],
            )
            self.assertEqual(report.outcome, RunOutcome.COMPLETED)
            self.assertEqual(report.endless["rounds"], 3)
            self.assertEqual(report.endless["end_reason"], "max_rounds")
            self.assertEqual(
                [task.repo for task in records],
                [str(repo_a), str(repo_b), str(repo_a)],
            )
            self.assertTrue(all(task.model == "provider-a/model-a" for task in records))
            self.assertIn("alpha", records[0].prompt)
            self.assertIn("beta", records[1].prompt)
            self.assertIn("Round 1", records[1].prompt)  # memory feeds next round
            memory = (store.state_dir / "endless-memory.md").read_text(encoding="utf-8")
            self.assertEqual(memory.count("## ["), 3)
            self.assertIn("(alpha)", memory)
            self.assertIn("(beta)", memory)
            snapshot_path = store.state_dir / "endless-snapshot.json"
            self.assertTrue(snapshot_path.exists())
            snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
            self.assertEqual(snapshot["kind"], "endless_snapshot")
            self.assertTrue(snapshot["endless"]["enabled"])
            events = ledger.read_all()
            kinds = [event["kind"] for event in events]
            for expected in (
                "endless_snapshot",
                "endless_phase_start",
                "endless_round_start",
                "endless_theme",
                "endless_memory",
                "endless_max_rounds_reached",
                "endless_phase_end",
            ):
                self.assertIn(expected, kinds)
            self.assertEqual(kinds.count("endless_round_start"), 3)
            self.assertEqual(kinds.count("endless_memory"), 3)
            themes = [
                event["theme"] for event in events if event["kind"] == "endless_theme"
            ]
            self.assertEqual(themes, ["alpha", "beta", "alpha"])
            end = [e for e in events if e["kind"] == "endless_phase_end"][-1]
            self.assertEqual(end["reason"], "max_rounds")
            self.assertEqual(end["rounds"], 3)
            self.assertEqual([task.id for task in queue.tasks()],
                             ["endless-0001", "endless-0002", "endless-0003"])
            self.assertTrue(all(task.state is TaskState.DONE for task in queue.tasks()))
            state = json.loads(store.state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["status"], "completed")
            self.assertEqual(state["endless_phase"]["rounds"], 3)

    def test_restart_after_completed_rounds_continues_next_round(self):
        # Regression: restarting an endless supervisor reset the round number
        # to 1, redid completed rounds, dropped their rows from state.json,
        # and duplicated memory/ledger entries. Continue after the highest
        # completed round instead.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            state_dir = root / "state"

            def behavior(task, workspace):
                return True

            _sup1, _report1, _queue1, _store1, _ledger1, records1, _reg1 = (
                _run_endless(
                    root,
                    repos=[str(repo)],
                    behavior=behavior,
                    max_consecutive_failures=5,
                    max_rounds=2,
                    state_dir=state_dir,
                )
            )
            self.assertEqual(
                [task.id for task in records1],
                ["endless-0001", "endless-0002"],
            )
            _sup2, report2, queue2, store2, ledger2, records2, _reg2 = (
                _run_endless(
                    root,
                    repos=[str(repo)],
                    behavior=behavior,
                    max_consecutive_failures=5,
                    max_rounds=1,
                    state_dir=state_dir,
                )
            )
            self.assertEqual([task.id for task in records2], ["endless-0003"])
            self.assertEqual(report2.outcome, RunOutcome.COMPLETED)
            # Completed round rows survive in the restored queue/state.
            self.assertEqual(
                [
                    task.id
                    for task in queue2.tasks()
                    if task.id.startswith("endless-")
                ],
                ["endless-0001", "endless-0002", "endless-0003"],
            )
            self.assertTrue(
                all(task.state is TaskState.DONE for task in queue2.tasks())
            )
            memory = (store2.state_dir / "endless-memory.md").read_text(
                encoding="utf-8"
            )
            rounds = [
                int(line.split("Round ", 1)[1].split(" ", 1)[0])
                for line in memory.splitlines()
                if line.startswith("## ") and "Round " in line
            ]
            self.assertEqual(rounds, [1, 2, 3])
            starts = [
                event["round"]
                for event in ledger2.read_all()
                if event["kind"] == "endless_round_start"
            ]
            self.assertEqual(starts, [1, 2, 3])

    def test_restart_redoes_round_that_was_in_flight(self):
        # A round whose start was written but whose completion was not (the
        # leader was killed mid-round) must be re-run, not skipped; once it
        # settles, a later restart continues past it.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            state_dir = root / "state"

            def behavior(task, workspace):
                return True

            _sup1, _report1, _queue1, _store1, ledger1, _records1, _reg1 = (
                _run_endless(
                    root,
                    repos=[str(repo)],
                    behavior=behavior,
                    max_consecutive_failures=5,
                    max_rounds=1,
                    state_dir=state_dir,
                )
            )
            # Simulate a SIGKILL after round 2 started but before its memory
            # entry (i.e. before the round could be considered complete).
            ledger1.append(
                "endless_round_start",
                task_id="endless-0002",
                round=2,
                theme="interrupted",
                repo=str(repo),
                branch="experimental",
                model="provider-a/model-a",
            )
            _sup2, _report2, _queue2, _store2, ledger2, records2, _reg2 = (
                _run_endless(
                    root,
                    repos=[str(repo)],
                    behavior=behavior,
                    max_consecutive_failures=5,
                    max_rounds=3,
                    state_dir=state_dir,
                )
            )
            self.assertEqual(
                [task.id for task in records2],
                ["endless-0002", "endless-0003", "endless-0004"],
            )
            _sup3, _report3, _queue3, _store3, _ledger3, records3, _reg3 = (
                _run_endless(
                    root,
                    repos=[str(repo)],
                    behavior=behavior,
                    max_consecutive_failures=5,
                    max_rounds=1,
                    state_dir=state_dir,
                )
            )
            self.assertEqual([task.id for task in records3], ["endless-0005"])

    def test_max_consecutive_failures_ends_phase_without_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            _sup, report, queue, store, ledger, records, _reg = _run_endless(
                root,
                repos=[str(repo)],
                behavior=lambda task, workspace: HarnessResult(
                    completed=False,
                    exit_code=1,
                    error="config error: broken",
                    error_kind="config",
                ),
                max_consecutive_failures=2,
                max_rounds=10,
            )
            self.assertEqual(report.outcome, RunOutcome.PARTIAL_FAILURE)
            self.assertEqual(len(records), 2)
            events = ledger.read_all()
            kinds = [event["kind"] for event in events]
            self.assertEqual(kinds.count("endless_failure"), 2)
            self.assertEqual(kinds.count("endless_aborted"), 1)
            failures = [e for e in events if e["kind"] == "endless_failure"]
            self.assertEqual([e["consecutive"] for e in failures], [1, 2])
            end = [e for e in events if e["kind"] == "endless_phase_end"][-1]
            self.assertEqual(end["reason"], "max_consecutive_failures")
            self.assertEqual(end["rounds"], 2)
            memory = (store.state_dir / "endless-memory.md").read_text(encoding="utf-8")
            self.assertEqual(memory.count("## ["), 2)
            self.assertEqual(queue.get("endless-0001").state, TaskState.FAILED)
            self.assertEqual(queue.get("endless-0002").state, TaskState.FAILED)

    def test_success_resets_consecutive_failure_counter(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            outcomes = [False, True, False, False, True]
            index = {"value": 0}

            def behavior(task, workspace):
                ok = outcomes[min(index["value"], len(outcomes) - 1)]
                index["value"] += 1
                return HarnessResult(
                    completed=ok,
                    exit_code=0 if ok else 1,
                    error=None if ok else "config error: broken",
                    error_kind=None if ok else "config",
                )

            _sup, report, _queue, _store, ledger, records, _reg = _run_endless(
                root,
                repos=[str(repo)],
                behavior=behavior,
                max_consecutive_failures=2,
                max_rounds=10,
            )
            self.assertEqual(len(records), 4)
            self.assertEqual(report.outcome, RunOutcome.PARTIAL_FAILURE)
            failures = [
                e for e in ledger.read_all() if e["kind"] == "endless_failure"
            ]
            self.assertEqual([e["consecutive"] for e in failures], [1, 1, 2])
            self.assertEqual(failures[-1]["round"], 4)

    def test_default_progress_requires_real_change_outside_state_dir(self):
        # Negative control: with the state directory outside the workspace the
        # default progress rule must still require a real workspace change.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            changed = {"done": False}

            def behavior(task: Task, workspace: Path) -> bool:
                if not changed["done"]:
                    changed["done"] = True
                    (workspace / "work.txt").write_text("done", encoding="utf-8")
                return True

            _sup, report, _queue, _store, ledger, records, _reg = _run_endless(
                root,
                repos=[str(repo)],
                behavior=behavior,
                max_consecutive_failures=1,
                max_rounds=3,
                check_progress=True,
            )
            self.assertEqual(len(records), 2)
            self.assertEqual(
                report.endless["end_reason"], "max_consecutive_failures"
            )
            no_progress = [
                event
                for event in ledger.read_all()
                if event["kind"] == "endless_no_progress"
            ]
            self.assertEqual(len(no_progress), 1)
            self.assertEqual(no_progress[0]["round"], 2)
            self.assertFalse(no_progress[0]["changed"])

    def test_check_progress_hook_no_progress_counts_toward_failure_cap(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            contexts: list[dict] = []

            def hook(context):
                contexts.append(dict(context))
                return {"progress": False, "detail": "no meaningful diff"}

            _sup, report, _queue, store, ledger, records, _reg = _run_endless(
                root,
                repos=[str(repo)],
                behavior=lambda task, workspace: True,
                max_consecutive_failures=1,
                max_rounds=5,
                check_progress=True,
                progress_hooks=[hook],
            )
            self.assertEqual(len(records), 1)
            self.assertEqual(report.outcome, RunOutcome.PARTIAL_FAILURE)
            self.assertEqual(len(contexts), 1)
            for key in ("round", "task", "repo", "workspace", "result", "changed"):
                self.assertIn(key, contexts[0])
            events = ledger.read_all()
            kinds = [event["kind"] for event in events]
            self.assertIn("endless_no_progress", kinds)
            self.assertIn("endless_aborted", kinds)
            no_progress = next(
                e for e in events if e["kind"] == "endless_no_progress"
            )
            self.assertEqual(no_progress["details"], ["no meaningful diff"])
            end = [e for e in events if e["kind"] == "endless_phase_end"][-1]
            self.assertEqual(end["reason"], "max_consecutive_failures")
            memory = (store.state_dir / "endless-memory.md").read_text(encoding="utf-8")
            self.assertIn("- progress: no", memory)

    def test_progress_hook_true_allows_rounds_to_continue(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            _sup, report, _queue, _store, ledger, records, _reg = _run_endless(
                root,
                repos=[str(repo)],
                behavior=lambda task, workspace: True,
                max_consecutive_failures=1,
                max_rounds=2,
                check_progress=True,
                progress_hooks=[lambda ctx: (True, "changed")],
            )
            self.assertEqual(len(records), 2)
            self.assertEqual(report.outcome, RunOutcome.COMPLETED)
            kinds = [e["kind"] for e in ledger.read_all()]
            self.assertEqual(kinds.count("endless_progress"), 2)
            self.assertNotIn("endless_no_progress", kinds)

    def test_stop_during_endless_ends_phase_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()

            def store_hook(store, count, task):
                if count == 1:
                    store.request_stop("operator endless stop")

            _sup, report, queue, store, ledger, records, _reg = _run_endless(
                root,
                repos=[str(repo)],
                behavior=lambda task, workspace: True,
                max_rounds=5,
                store_hook=store_hook,
            )
            self.assertEqual(len(records), 1)
            self.assertEqual(report.outcome, RunOutcome.STOPPED)
            self.assertEqual(report.stop_reason, "operator endless stop")
            events = ledger.read_all()
            kinds = [event["kind"] for event in events]
            self.assertIn("endless_stop_requested", kinds)
            self.assertIn("stop", kinds)
            end = [e for e in events if e["kind"] == "endless_phase_end"][-1]
            self.assertEqual(end["reason"], "stop")
            state = json.loads(store.state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["status"], "stopped")
            self.assertEqual(state["stop_reason"], "operator endless stop")
            self.assertEqual(queue.get("endless-0001").state, TaskState.DONE)

    def test_endless_cost_cap_persists_phase_summary(self):
        # Regression: an early endless return on a per-task cost cap saved
        # state.json before assigning _endless_summary, so persisted state
        # lost the phase end reason/stats that the report and ledger carry.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            state_dir = root / "state"
            capped = Policy(state_dir=state_dir, max_task_cost_usd=0.01)
            _sup, report, _queue, store, ledger, records, _reg = _run_endless(
                root,
                repos=[str(repo)],
                behavior=lambda task, workspace: HarnessResult(
                    completed=True,
                    exit_code=0,
                    cost_usd=0.5,
                    changed_files=["work.txt"],
                ),
                max_consecutive_failures=5,
                max_rounds=5,
                policy=capped,
                state_dir=state_dir,
            )
            self.assertEqual(report.outcome, RunOutcome.COST_STOPPED)
            self.assertEqual(report.endless["end_reason"], "cost_cap")
            end = [
                event
                for event in ledger.read_all()
                if event["kind"] == "endless_phase_end"
            ][-1]
            self.assertEqual(end["reason"], "cost_cap")
            state = json.loads(store.state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["status"], "cost_stopped")
            # The endless loop re-saves after the mid-run cost guard, which
            # already persisted stop_reason; dropping it would leave state
            # indistinguishable from a cost stop without a cause.
            self.assertEqual(state["stop_reason"], f"cost_cap:{records[0].id}")
            self.assertEqual(state["endless_phase"]["end_reason"], "cost_cap")
            self.assertEqual(state["endless_phase"]["rounds"], 1)

    def test_stop_after_boundary_ends_batch_before_endless_phase(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            _sup, report, queue, store, ledger, records, _reg = _run_endless(
                root,
                repos=[str(repo)],
                behavior=lambda task, workspace: True,
                max_rounds=5,
                tasks=[{"id": "t1", "title": "one", "prompt": "do one"}],
                stop_after="t1",
            )
            self.assertEqual(report.outcome, RunOutcome.COMPLETED)
            self.assertTrue(report.boundary_reached)
            self.assertEqual([task.id for task in records], ["t1"])
            kinds = [event["kind"] for event in ledger.read_all()]
            self.assertNotIn("endless_phase_start", kinds)
            self.assertNotIn("endless_round_start", kinds)
            self.assertFalse((store.state_dir / "endless-memory.md").exists())
            self.assertFalse((store.state_dir / "endless-snapshot.json").exists())
            self.assertEqual([task.id for task in queue.tasks()], ["t1"])

    def test_snapshot_before_start_false_skips_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            _sup, report, _queue, store, ledger, _records, _reg = _run_endless(
                root,
                repos=[str(repo)],
                behavior=lambda task, workspace: True,
                max_rounds=1,
                snapshot_before_start=False,
            )
            self.assertEqual(report.outcome, RunOutcome.COMPLETED)
            self.assertFalse((store.state_dir / "endless-snapshot.json").exists())
            kinds = [event["kind"] for event in ledger.read_all()]
            self.assertNotIn("endless_snapshot", kinds)


class EndlessLongThemeSlugTests(unittest.TestCase):
    def test_long_theme_slug_bounded_prompt_full_and_stable(self):
        long_a = "fix " + ("padding " * 400) + "alpha-tail-unique"
        long_b = "fix " + ("padding " * 400) + "beta-tail-unique"
        # The themes share a very long prefix so only the digest can keep the
        # slugs distinct; both must stay bounded instead of slugging the prompt.
        self.assertEqual(long_a[:300], long_b[:300])

        def run(root: Path):
            repo = root / "repo"
            repo.mkdir()
            _sup, report, _queue, store, ledger, records, _reg = _run_endless(
                root,
                repos=[str(repo)],
                behavior=lambda task, workspace: True,
                max_rounds=2,
                themes=[long_a, long_b],
                state_dir=root / "state",
            )
            self.assertEqual(report.outcome, RunOutcome.COMPLETED)
            return records, store, ledger

        with tempfile.TemporaryDirectory() as tmp1, tempfile.TemporaryDirectory() as tmp2:
            records1, store1, ledger1 = run(Path(tmp1))
            records2, _store2, _ledger2 = run(Path(tmp2))

            self.assertEqual(
                [task.id for task in records1],
                ["endless-0001", "endless-0002"],
            )
            slugs = [task.extra["endless_theme"] for task in records1]
            self.assertNotEqual(slugs[0], slugs[1])
            for task, theme in zip(records1, (long_a, long_b)):
                slug = task.extra["endless_theme"]
                self.assertLessEqual(len(slug), 80)
                self.assertEqual(
                    task.title,
                    f"Endless round {int(task.id.rsplit('-', 1)[1])}: {slug}",
                )
                self.assertLessEqual(len(task.title), 18 + 80)
                # The full theme text still drives the prompt; only the slug
                # (title/ledger/memory identifier) is bounded.
                self.assertIn(theme, task.prompt)
                self.assertNotIn(theme, task.title)

            # Slugs are deterministic across runs.
            self.assertEqual(slugs, [t.extra["endless_theme"] for t in records2])
            self.assertEqual(
                [t.title for t in records1], [t.title for t in records2]
            )

            # Neither the ledger nor the round memory embeds the full prompt.
            ledger_text = "".join(
                json.dumps(event, sort_keys=True) for event in ledger1.read_all()
            )
            self.assertNotIn(long_a, ledger_text)
            self.assertNotIn(long_b, ledger_text)
            memory = (store1.state_dir / "endless-memory.md").read_text(
                encoding="utf-8"
            )
            self.assertNotIn(long_a, memory)
            self.assertNotIn(long_b, memory)
            self.assertIn(f"Round 1 ({slugs[0]})", memory)
            self.assertIn(f"Round 2 ({slugs[1]})", memory)


if __name__ == "__main__":
    unittest.main()
