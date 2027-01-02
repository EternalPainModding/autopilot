# SPDX-License-Identifier: Apache-2.0
"""Crash tolerance, stale leases, sanitization, and ledger rebuild tests.

Plan section: 4 (recovery from corrupt state, STOP) and section 11
(ledger/state rebuild, leases).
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

from autopilot.core.ledger import Ledger, cost_summary
from autopilot.core.state import (
    StateStore,
    rebuild_state_from_ledger,
    resolved_status,
    sanitize_state,
)


class SanitizeTests(unittest.TestCase):
    def test_sanitize_repairs_bad_entries_and_invalid_states(self):
        state, report = sanitize_state(
            {
                "running": True,
                "tasks": [
                    "not-a-task",
                    {"id": "", "state": "ready"},
                    {"id": "a", "state": "mystery", "attempts": "bad"},
                    {"id": "a", "state": "done"},
                    {"id": "b", "state": "pending", "attempts": -4},
                ],
            }
        )
        self.assertTrue(report.sanitized)
        self.assertIn("invalid_state:a:mystery", report.issues)
        self.assertIn("invalid_attempts:a", report.issues)
        self.assertIn("duplicate_task_id:a", report.issues)
        self.assertIn("negative_attempts:b", report.issues)
        self.assertEqual([t["id"] for t in state["tasks"]], ["a", "b"])
        a, b = state["tasks"]
        self.assertEqual(a["state"], "pending")
        self.assertEqual(a["attempts"], 0)
        self.assertEqual(b["attempts"], 0)
        self.assertFalse(state["running"])

    def test_sanitize_converts_legacy_task_mapping(self):
        state, report = sanitize_state(
            {"tasks": {"a": {"state": "done", "attempts": 1}}}
        )
        self.assertIn("tasks_mapping_converted", report.issues)
        self.assertEqual(state["tasks"][0]["id"], "a")
        self.assertEqual(state["tasks"][0]["state"], "done")

    def test_stale_lease_is_requeued_and_fresh_lease_is_kept(self):
        now = 1000.0
        state, report = sanitize_state(
            {
                "tasks": [
                    {
                        "id": "stale",
                        "state": "running",
                        "lease_owner": "old",
                        "leased_at": 100.0,
                        "lease_expires_at": 500.0,
                    },
                    {
                        "id": "fresh",
                        "state": "running",
                        "lease_owner": "live",
                        "leased_at": 990.0,
                        "lease_expires_at": 2000.0,
                    },
                    {
                        "id": "within-budget",
                        "state": "running",
                        "attempts": 1,
                        "retries": 1,
                        "lease_owner": "live",
                        "leased_at": 900.0,
                        "lease_expires_at": 1000.0,
                    },
                    {
                        "id": "no-ts",
                        "state": "claimed",
                        "lease_owner": "crashed",
                    },
                ]
            },
            lease_ttl_s=300.0,
            now=now,
        )
        self.assertEqual(
            report.stale_leases, ("stale", "within-budget", "no-ts")
        )
        by_id = {task["id"]: task for task in state["tasks"]}
        self.assertEqual(by_id["stale"]["state"], "ready")
        self.assertIsNone(by_id["stale"]["lease_owner"])
        self.assertEqual(by_id["stale"]["last_error"], "stale_lease_recovered")
        self.assertEqual(by_id["fresh"]["state"], "running")
        self.assertEqual(by_id["fresh"]["lease_owner"], "live")
        self.assertEqual(by_id["no-ts"]["state"], "ready")
        # A crashed attempt counts toward the budget: this lease may still be
        # retried because attempts (1) do not exceed retries (1).
        self.assertEqual(by_id["within-budget"]["state"], "ready")
        self.assertEqual(
            by_id["within-budget"]["last_error"], "stale_lease_recovered"
        )

    def test_stale_lease_exhausted_budget_is_blocked_not_requeued(self):
        # Regression: sanitizing a stale lease must not grant an extra paid
        # attempt. An active task with attempts > retries has already spent
        # its budget (the crashed attempt counts), so it is blocked rather
        # than requeued for another run.
        now = 1000.0
        state, report = sanitize_state(
            {
                "tasks": [
                    {
                        "id": "spent-ts",
                        "state": "running",
                        "attempts": 2,
                        "retries": 1,
                        "lease_owner": "old",
                        "leased_at": 100.0,
                        "lease_expires_at": 500.0,
                    },
                    {
                        "id": "spent-no-ts",
                        "state": "claimed",
                        "attempts": 1,
                        "retries": 0,
                        "lease_owner": "crashed",
                    },
                ]
            },
            lease_ttl_s=300.0,
            now=now,
        )
        self.assertEqual(
            report.stale_leases, ("spent-ts", "spent-no-ts")
        )
        by_id = {task["id"]: task for task in state["tasks"]}
        self.assertEqual(by_id["spent-ts"]["state"], "blocked")
        self.assertEqual(by_id["spent-ts"]["last_error"], "retries_exhausted")
        self.assertIsNone(by_id["spent-ts"]["lease_owner"])
        self.assertEqual(by_id["spent-no-ts"]["state"], "blocked")
        self.assertEqual(by_id["spent-no-ts"]["last_error"], "retries_exhausted")
        self.assertEqual(
            [
                issue
                for issue in report.issues
                if issue.startswith("retries_exhausted:")
            ],
            ["retries_exhausted:spent-ts", "retries_exhausted:spent-no-ts"],
        )

    def test_state_store_load_sanitizes_and_tracks_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp))
            store.ensure_dir()
            store.state_path.write_text(
                json.dumps(
                    {
                        "tasks": [
                            {
                                "id": "t1",
                                "state": "running",
                                "lease_owner": "dead",
                                "lease_expires_at": 1.0,
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            loaded = store.load(lease_ttl_s=10.0, now=100.0)
            self.assertEqual(loaded["tasks"][0]["state"], "ready")
            self.assertIsNotNone(store.last_sanitize_report)
            self.assertIn("t1", store.last_sanitize_report.stale_leases)


class LedgerRebuildTests(unittest.TestCase):
    def _events(self):
        return [
            {"kind": "task_transition", "task_id": "t1", "old": "pending", "new": "ready"},
            {"kind": "task_transition", "task_id": "t1", "old": "ready", "new": "claimed"},
            {"kind": "start", "task_id": "t1", "attempt": 1, "model": "provider-a/model-a"},
            {"kind": "task_transition", "task_id": "t1", "old": "claimed", "new": "running"},
            {"kind": "cost", "task_id": "t1", "amount_usd": 0.2, "cost_kind": "reported"},
            {
                "kind": "task_transition",
                "task_id": "t1",
                "old": "running",
                "new": "verifying",
            },
            {"kind": "verify_failed", "task_id": "t1", "reason": "verify_command_failed"},
            {
                "kind": "task_transition",
                "task_id": "t1",
                "old": "verifying",
                "new": "failed",
                "reason": "verify_failed:verify_command_failed",
            },
            {
                "kind": "task_transition",
                "task_id": "t1",
                "old": "failed",
                "new": "blocked",
                "reason": "retries_exhausted",
            },
            {"kind": "task_transition", "task_id": "t2", "old": "pending", "new": "ready"},
            {"kind": "start", "task_id": "t2", "attempt": 2, "model": "provider-a/model-b"},
            {"kind": "completed", "task_id": "t2", "attempt": 2, "model": "provider-a/model-b"},
            {"kind": "stop", "reason": "operator stop"},
        ]

    def test_rebuild_state_from_ledger_is_deterministic(self):
        events = self._events()
        state = rebuild_state_from_ledger(
            events,
            base_state={"repo": "<your-repo>", "branch": "experimental"},
        )
        self.assertTrue(state["rebuilt_from_ledger"])
        self.assertEqual(state["repo"], "<your-repo>")
        self.assertEqual(state["branch"], "experimental")
        self.assertEqual(state["stop_reason"], "operator stop")
        by_id = {task["id"]: task for task in state["tasks"]}
        self.assertEqual(by_id["t1"]["state"], "blocked")
        self.assertEqual(by_id["t1"]["attempts"], 1)
        self.assertEqual(by_id["t1"]["model_used"], "provider-a/model-a")
        self.assertEqual(by_id["t1"]["last_error"], "retries_exhausted")
        self.assertEqual(by_id["t2"]["state"], "done")
        self.assertEqual(by_id["t2"]["attempts"], 2)
        self.assertEqual(by_id["t2"]["model_used"], "provider-a/model-b")
        self.assertIsNone(by_id["t2"]["lease_owner"])
        self.assertEqual(state["cost"], cost_summary(events))
        self.assertEqual(
            state["tasks"],
            rebuild_state_from_ledger(events)["tasks"],
        )

    def test_store_rebuilds_state_from_ledger_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp))
            ledger = Ledger(store.ledger_path)
            for event in self._events():
                kind = event.pop("kind")
                task_id = event.pop("task_id", None)
                ledger.append(kind, task_id=task_id, **event)
            store.state_path.write_text("{broken", encoding="utf-8")
            self.assertEqual(store.load(), {})
            self.assertIsNotNone(store.recovered_from)
            rebuilt = store.rebuild_from_ledger(ledger)
            self.assertTrue(store.state_path.exists())
            saved = json.loads(store.state_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["tasks"], rebuilt["tasks"])
            self.assertEqual(saved["stop_reason"], "operator stop")

    def test_rebuild_honors_stop_after_reached_without_following_stop(self):
        # Crash window: runner writes ``stop_after_reached`` before the paired
        # ``stop``; a rebuild must not lose the boundary outcome.
        events = [
            {"kind": "start", "task_id": "t1", "attempt": 1, "model": "m"},
            {"kind": "completed", "task_id": "t1", "attempt": 1, "model": "m"},
            {
                "kind": "stop_after_reached",
                "task_id": "t2",
                "reason": "stop_after:t2",
            },
        ]
        state = rebuild_state_from_ledger(events)
        self.assertEqual(state["stop_reason"], "stop_after:t2")
        self.assertEqual(state["status"], "stopped_after_boundary")
        self.assertEqual(
            resolved_status(state), "stopped_after_boundary"
        )
        by_id = {task["id"]: task for task in state["tasks"]}
        self.assertEqual(by_id["t1"]["state"], "done")

    def test_rebuild_later_stop_overrides_stop_after_reached(self):
        # The runner's durable ``stop`` must still win when it exists.
        events = [
            {
                "kind": "stop_after_reached",
                "task_id": "t2",
                "reason": "stop_after:t2",
            },
            {"kind": "stop", "reason": "operator stop"},
        ]
        state = rebuild_state_from_ledger(events)
        self.assertEqual(state["stop_reason"], "operator stop")
        self.assertEqual(state["status"], "stopped")

    def test_rebuild_recovers_cost_cap_stop_reason(self):
        # A spend-cap stop writes ``cost_blocked``/``cost_stop`` without a
        # paired ``stop`` event; the live run ends ``cost_stopped`` with reason
        # ``cost_cap:<task>``. Rebuild must reproduce that terminal state.
        events = [
            {"kind": "start", "task_id": "t1", "attempt": 1},
            {"kind": "cost", "task_id": "t1", "amount_usd": 0.5},
            {
                "kind": "cost_blocked",
                "task_id": "t1",
                "reason": (
                    "task t1: spent 0.0000 + estimate 0.5000 exceeds "
                    "cap 0.1000"
                ),
            },
            {
                "kind": "cost_stop",
                "task_id": "t1",
                "reason": (
                    "task t1: spent 0.0000 + estimate 0.5000 exceeds "
                    "cap 0.1000"
                ),
            },
            {
                "kind": "task_transition",
                "task_id": "t1",
                "new": "blocked",
                "reason": "cost_cap_exceeded",
            },
            {"kind": "blocked", "task_id": "t1", "reason": "cost_cap_exceeded"},
        ]
        state = rebuild_state_from_ledger(events)
        self.assertEqual(state["status"], "cost_stopped")
        self.assertEqual(state["stop_reason"], "cost_cap:t1")
        by_id = {task["id"]: task for task in state["tasks"]}
        self.assertEqual(by_id["t1"]["state"], "blocked")
        self.assertEqual(by_id["t1"]["last_error"], "cost_cap_exceeded")

    def test_rebuild_later_stop_overrides_cost_cap_reason(self):
        # A later operator STOP still wins over a cost-cap reason.
        events = [
            {"kind": "cost_stop", "task_id": "t1", "reason": "cap"},
            {"kind": "stop", "reason": "operator stop"},
        ]
        state = rebuild_state_from_ledger(events)
        self.assertEqual(state["stop_reason"], "operator stop")
        self.assertEqual(state["status"], "stopped")


if __name__ == "__main__":
    unittest.main()
