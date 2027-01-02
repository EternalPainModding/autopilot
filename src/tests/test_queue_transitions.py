# SPDX-License-Identifier: Apache-2.0
"""Placeholder queue-transition tests for the clean-room core.

Plan section: 4 (batch mode, retries, STOP, cost guard, commit policy) and
section 11 (queue transitions and leases).
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

_SRC = str(Path(__file__).resolve().parents[1])
if not sys.path or sys.path[0] != _SRC:
    sys.path.insert(0, _SRC)

from autopilot.core.errors import (
    CostCapExceeded,
    InvalidTransition,
    MissingCommitError,
    PolicyError,
    StopRequested,
)
from autopilot.core.models import Task, TaskState
from autopilot.core.policy import Policy
from autopilot.core.queue import Queue


def _queue(*tasks: Task, **kwargs) -> Queue:
    queue = Queue(tasks, **kwargs)
    queue.refresh_ready()
    return queue


class QueueTransitionTests(unittest.TestCase):
    def test_happy_path_transitions_to_done(self):
        queue = _queue(Task(id="t1", title="first"))
        self.assertEqual(queue.get("t1").state, TaskState.READY)
        task = queue.claim("t1", owner="worker-1")
        self.assertEqual(task.state, TaskState.CLAIMED)
        self.assertEqual(task.attempts, 1)
        self.assertEqual(task.lease_owner, "worker-1")
        queue.start("t1")
        queue.begin_verification("t1")
        queue.mark_verified("t1")
        done = queue.complete("t1", commit_present=True)
        self.assertEqual(done.state, TaskState.DONE)
        self.assertIsNone(done.lease_owner)
        self.assertEqual(queue.ready_tasks(), [])

    def test_invalid_transition_rejected(self):
        queue = Queue([Task(id="t1")])
        with self.assertRaises(InvalidTransition):
            queue.transition("t1", TaskState.RUNNING)

    def test_dependency_unmet_stays_pending_then_ready(self):
        queue = _queue(
            Task(id="a"),
            Task(id="b", deps=("a",)),
        )
        self.assertEqual(queue.get("a").state, TaskState.READY)
        self.assertEqual(queue.get("b").state, TaskState.PENDING)
        queue.claim("a")
        queue.start("a")
        queue.begin_verification("a")
        queue.mark_verified("a")
        queue.complete("a")
        queue.refresh_ready()
        self.assertEqual(queue.get("b").state, TaskState.READY)

    def test_dependency_failure_blocks_dependent(self):
        queue = _queue(
            Task(id="a", retries=0),
            Task(id="b", deps=("a",)),
        )
        queue.claim("a")
        queue.start("a")
        queue.fail("a", "boom")
        self.assertEqual(queue.get("a").state, TaskState.BLOCKED)
        queue.refresh_ready()
        b = queue.get("b")
        self.assertEqual(b.state, TaskState.BLOCKED)
        self.assertIn("dependency_failed:a", b.last_error or "")

    def test_blocked_dependency_unblocks_after_targeted_retry(self):
        # Regression: a dependency that fails and is retried only for itself
        # (targeted `autopilot retry --task a`) must let its blocked
        # dependent resume once a finishes. BLOCKED is not terminal; a plain
        # refresh used to strand the dependent forever.
        queue = _queue(
            Task(id="a", retries=0),
            Task(id="b", deps=("a",)),
        )
        queue.claim("a")
        queue.start("a")
        queue.fail("a", "boom", retry=False)  # fail-fast: terminal failure
        queue.refresh_ready()
        self.assertEqual(queue.get("b").state, TaskState.BLOCKED)
        self.assertIn("dependency_failed:a", queue.get("b").last_error or "")

        # Targeted retry of a only: b is still blocked (a is not done) and
        # must not be promoted early, but a plain refresh must not strand it
        # once a completes.
        queue.transition("a", TaskState.READY, reason=None)
        queue.refresh_ready()
        self.assertEqual(queue.get("a").state, TaskState.READY)
        self.assertEqual(queue.get("b").state, TaskState.BLOCKED)
        self.assertIn("dependency_failed:a", queue.get("b").last_error or "")

        queue.claim("a")
        queue.start("a")
        queue.begin_verification("a")
        queue.mark_verified("a")
        queue.complete("a")
        queue.refresh_ready()
        self.assertEqual(queue.get("b").state, TaskState.READY)
        self.assertIsNone(queue.get("b").last_error)
        self.assertEqual(queue.get("b"), queue.ready_tasks()[-1])

    def test_retry_exhausted_task_is_not_auto_unblocked(self):
        # A BLOCKED task that exhausted its retry budget must not be
        # resurrected by a dependency resolving or a refresh; only an
        # explicit targeted/full retry may requeue it.
        queue = _queue(
            Task(id="c"),
            Task(id="a", retries=0, deps=("c",)),
            Task(id="b", deps=("a",)),
        )
        queue.claim("c")
        queue.start("c")
        queue.begin_verification("c")
        queue.mark_verified("c")
        queue.complete("c")
        queue.refresh_ready()
        self.assertEqual(queue.get("c").state, TaskState.DONE)

        queue.claim("a")
        queue.start("a")
        queue.fail("a", "boom")  # retries=0 -> BLOCKED retries_exhausted
        queue.refresh_ready()
        self.assertEqual(queue.get("a").state, TaskState.BLOCKED)
        self.assertEqual(queue.get("a").last_error, "retries_exhausted")
        self.assertEqual(queue.get("b").state, TaskState.BLOCKED)
        # c is DONE (good terminal state) yet a must stay blocked; b stays
        # blocked behind a even though a's own dependency is satisfied.
        queue.refresh_ready()
        self.assertEqual(queue.get("a").state, TaskState.BLOCKED)
        self.assertEqual(queue.get("b").state, TaskState.BLOCKED)

    def test_missing_dependency_blocks(self):
        queue = _queue(Task(id="b", deps=("missing",)))
        self.assertEqual(queue.get("b").state, TaskState.BLOCKED)
        self.assertIn("missing_dependency:missing", queue.get("b").last_error or "")

    def test_own_reason_blocked_task_is_not_promoted_by_refresh(self):
        # Regression: a task blocked for its own reason (not a dependency
        # condition) must stay blocked across refresh_ready() — otherwise
        # every refresh resurrects it and the supervisor loops forever.
        for reason in ("branch_refused", "verify_failed", "protected_branch"):
            with self.subTest(reason=reason):
                queue = _queue(Task(id="a"))
                queue.claim("a")
                queue.start("a")
                queue.fail("a", reason, retry=False)  # -> FAILED
                queue.transition("a", TaskState.BLOCKED, reason=reason)
                queue.refresh_ready()
                task = queue.get("a")
                self.assertEqual(task.state, TaskState.BLOCKED)
                self.assertEqual(task.last_error, reason)
                self.assertEqual(queue.ready_tasks(), [])

    def test_retries_are_bounded(self):
        queue = _queue(Task(id="t1", retries=1))
        queue.claim("t1")
        queue.start("t1")
        task = queue.fail("t1", "verify failed")
        self.assertEqual(task.state, TaskState.READY)
        queue.claim("t1")
        queue.start("t1")
        task = queue.fail("t1", "verify failed again")
        self.assertEqual(task.state, TaskState.BLOCKED)
        self.assertEqual(task.attempts, 2)
        self.assertEqual(task.last_error, "retries_exhausted")

    def test_fail_without_retry_stays_failed(self):
        queue = _queue(Task(id="t1"))
        queue.claim("t1")
        queue.start("t1")
        task = queue.fail("t1", "fatal", retry=False)
        self.assertEqual(task.state, TaskState.FAILED)

    def test_stop_blocks_new_claims_and_marks_pending(self):
        queue = _queue(Task(id="a"), Task(id="b"))
        stopped = queue.honor_stop("operator stop")
        self.assertEqual(stopped, 2)
        self.assertTrue(all(t.state is TaskState.STOPPED for t in queue.tasks()))
        with self.assertRaises(StopRequested):
            queue.claim("a")

    def test_honor_stop_leaves_non_queued_tasks_untouched(self):
        # A pause must not touch tasks that are not queued: failing a
        # fail-fast task and blocking an exhausted one, then verifying one,
        # must survive honor_stop with state and last_error intact. Only the
        # queued (pending/ready) tasks are marked stopped.
        queue = _queue(
            Task(id="queued"),
            Task(id="failfast"),
            Task(id="exhausted", retries=0),
            Task(id="verified"),
        )
        queue.claim("failfast")
        queue.start("failfast")
        queue.fail("failfast", "harness_failed:auth", retry=False)
        queue.claim("exhausted")
        queue.start("exhausted")
        queue.fail("exhausted", "harness_failed:boom")
        self.assertEqual(queue.get("exhausted").state, TaskState.BLOCKED)
        queue.claim("verified")
        queue.start("verified")
        queue.begin_verification("verified")
        queue.mark_verified("verified")
        stopped = queue.honor_stop("operator stop")
        self.assertEqual(stopped, 1)
        self.assertEqual(queue.get("queued").state, TaskState.STOPPED)
        self.assertEqual(queue.get("queued").last_error, "operator stop")
        self.assertEqual(queue.get("failfast").state, TaskState.FAILED)
        self.assertEqual(queue.get("failfast").last_error, "harness_failed:auth")
        self.assertEqual(queue.get("exhausted").state, TaskState.BLOCKED)
        self.assertEqual(queue.get("exhausted").last_error, "retries_exhausted")
        self.assertEqual(queue.get("verified").state, TaskState.VERIFIED)

    def test_stop_resume_cycle_does_not_resurrect_failed_or_blocked(self):
        # Restore turns every stopped task back into a ready one, so stopping
        # a non-queued task would silently resurrect it past the retry policy.
        # A full stop/resume cycle must leave fail-fast and exhausted-retry
        # tasks unclaimable and must not stamp them with the stop reason.
        queue = _queue(
            Task(id="queued"),
            Task(id="failfast"),
            Task(id="exhausted", retries=0),
        )
        queue.claim("failfast")
        queue.start("failfast")
        queue.fail("failfast", "harness_failed:auth", retry=False)
        queue.claim("exhausted")
        queue.start("exhausted")
        queue.fail("exhausted", "harness_failed:boom")
        queue.honor_stop("maintenance")
        resumed = _queue(
            Task(id="queued"),
            Task(id="failfast"),
            Task(id="exhausted", retries=0),
        )
        resumed.restore_state(queue.snapshot())
        self.assertEqual(resumed.get("queued").state, TaskState.READY)
        self.assertIsNone(resumed.get("queued").last_error)
        self.assertEqual(resumed.get("failfast").state, TaskState.FAILED)
        self.assertEqual(
            resumed.get("failfast").last_error, "harness_failed:auth"
        )
        self.assertEqual(resumed.get("exhausted").state, TaskState.BLOCKED)
        self.assertEqual(resumed.get("exhausted").last_error, "retries_exhausted")
        self.assertEqual(resumed.get("failfast").attempts, 1)
        # The resurrected tasks are not claimable; only the queued one is.
        self.assertEqual(
            [task.id for task in resumed.ready_tasks()], ["queued"]
        )

    def test_restore_state_clears_stop_stamp_on_resume(self):
        # The stop reason stamped when a queued task was marked stopped is a
        # pause record, not an error of the task: resuming must clear it so
        # read-only projections do not report a healthy task as failed.
        queue = _queue(Task(id="a"))
        queue.honor_stop("maintenance")
        resumed = _queue(Task(id="a"))
        resumed.restore_state(queue.snapshot())
        self.assertEqual(resumed.get("a").state, TaskState.READY)
        self.assertIsNone(resumed.get("a").last_error)
        # A non-stopped task keeps its error record through restore.
        failed = _queue(Task(id="b"))
        failed.claim("b")
        failed.start("b")
        failed.fail("b", "harness_failed:auth", retry=False)
        restored = _queue(Task(id="b"))
        restored.restore_state(failed.snapshot())
        self.assertEqual(restored.get("b").state, TaskState.FAILED)
        self.assertEqual(restored.get("b").last_error, "harness_failed:auth")

    def test_stop_flag_on_claim(self):
        queue = _queue(Task(id="a"))
        with self.assertRaises(StopRequested):
            queue.claim("a", stop_requested=True)
        self.assertEqual(queue.get("a").state, TaskState.READY)

    def test_stop_file_blocks_claim_through_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            (state_dir / "STOP").write_text("operator stop\n", encoding="utf-8")
            policy = Policy(state_dir=state_dir)
            queue = _queue(Task(id="a"))
            with self.assertRaises(StopRequested):
                queue.claim("a", policy=policy)

    def test_cost_cap_blocks_claim_and_keeps_task_ready(self):
        policy = Policy(max_task_cost_usd=0.10, require_cost_estimate=True)
        queue = _queue(Task(id="a"))
        with self.assertRaises(CostCapExceeded):
            queue.claim("a", policy=policy, cost_estimate_usd=0.11)
        self.assertEqual(queue.get("a").state, TaskState.READY)
        self.assertEqual(queue.get("a").attempts, 0)
        with self.assertRaises(CostCapExceeded):
            queue.claim("a", policy=policy, cost_estimate_usd=None)
        task = queue.claim("a", policy=policy, cost_estimate_usd=0.05)
        self.assertEqual(task.state, TaskState.CLAIMED)

    def test_missing_required_commit_is_distinct_from_verification_failure(self):
        queue = _queue(Task(id="a", commit_required=True))
        queue.claim("a")
        queue.start("a")
        queue.begin_verification("a")
        queue.mark_verified("a")
        with self.assertRaises(MissingCommitError):
            queue.complete("a", commit_present=False)
        self.assertEqual(queue.get("a").state, TaskState.VERIFIED)
        self.assertEqual(queue.complete("a", commit_present=True).state, TaskState.DONE)

    def test_stop_after_boundary(self):
        queue = _queue(Task(id="a"), Task(id="b"), stop_after="a")
        self.assertFalse(queue.boundary_reached())
        queue.claim("a")
        queue.start("a")
        queue.begin_verification("a")
        queue.mark_verified("a")
        queue.complete("a")
        self.assertTrue(queue.boundary_reached())
        with self.assertRaises(StopRequested):
            queue.claim("b")

    def test_claim_without_ready_tasks_raises_policy_error(self):
        queue = Queue()
        with self.assertRaises(PolicyError):
            queue.claim()

    def test_from_registry_applies_defaults_and_stop_after(self):
        data = {
            "defaults": {
                "repo": "<your-repo>",
                "branch": "experimental",
                "model": "provider-a/model-a",
                "retries": 2,
            },
            "stop_after": "b",
            "tasks": [
                {"id": "a", "title": "A", "prompt": "do a"},
                {"id": "b", "title": "B", "deps": ["a"]},
            ],
        }
        queue = Queue.from_registry(data)
        self.assertEqual(queue.stop_after, "b")
        self.assertEqual(queue.get("a").repo, "<your-repo>")
        self.assertEqual(queue.get("a").branch, "experimental")
        self.assertEqual(queue.get("a").retries, 2)
        self.assertEqual(queue.get("b").deps, ("a",))

    def test_duplicate_ids_and_unknown_tasks(self):
        with self.assertRaises(PolicyError):
            Queue([Task(id="a"), Task(id="a")])
        with self.assertRaises(PolicyError):
            Queue().get("missing")


if __name__ == "__main__":
    unittest.main()
