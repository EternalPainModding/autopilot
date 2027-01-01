# SPDX-License-Identifier: Apache-2.0
"""State, ledger, and policy tests for the clean-room core.

Plan section: 4 (recovery from corrupt state, cost evidence, STOP, push
policy) and section 11 (ledger/state rebuild, policy checks).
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

from autopilot.core.errors import CostCapExceeded, PolicyError
from autopilot.core.ledger import REDACTED, Ledger, cost_summary
from autopilot.core.policy import Policy
from autopilot.core.state import StateStore


class StateStoreTests(unittest.TestCase):
    def test_save_and_load_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp))
            self.assertEqual(store.load(), {})
            store.save({"repo": "<your-repo>", "tasks": []})
            self.assertEqual(store.load(), {"repo": "<your-repo>", "tasks": []})
            self.assertFalse(store.state_path.with_name("state.json.tmp").exists())

    def test_corrupt_state_is_quarantined_not_trusted(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp))
            store.state_dir.mkdir(parents=True, exist_ok=True)
            store.state_path.write_text("{partial", encoding="utf-8")
            self.assertEqual(store.load(), {})
            self.assertIsNotNone(store.recovered_from)
            self.assertTrue(store.recovered_from.exists())
            self.assertEqual(store.recovered_from.read_text(encoding="utf-8"), "{partial")
            self.assertFalse(store.state_path.exists())

    def test_non_dict_state_is_quarantined(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp))
            store.state_dir.mkdir(parents=True, exist_ok=True)
            store.state_path.write_text("[1, 2]", encoding="utf-8")
            self.assertEqual(store.load(), {})
            self.assertIsNotNone(store.recovered_from)

    def test_read_state_is_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp))
            store.state_dir.mkdir(parents=True, exist_ok=True)
            store.state_path.write_text("{partial", encoding="utf-8")
            self.assertEqual(store.read_state(), {})
            self.assertTrue(store.state_path.exists())
            self.assertEqual(store.state_path.read_text(encoding="utf-8"), "{partial")

    def test_stop_sentinel_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp))
            self.assertFalse(store.stop_requested())
            store.request_stop("operator")
            self.assertTrue(store.stop_requested())
            self.assertIn("operator", store.stop_path.read_text(encoding="utf-8"))
            store.clear_stop()
            self.assertFalse(store.stop_requested())
            store.clear_stop()


class LedgerTests(unittest.TestCase):
    def test_append_redacts_secrets_and_skips_corrupt_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.jsonl"
            ledger = Ledger(path)
            event = ledger.append(
                "cost",
                task_id="t1",
                amount_usd=0.25,
                cost_kind="reported",
                api_key="sk-" + "should-not-appear",
                nested={"token": "also-secret", "ok": 1},
            )
            self.assertEqual(event["api_key"], REDACTED)
            self.assertEqual(event["nested"]["token"], REDACTED)
            with path.open("a", encoding="utf-8") as handle:
                handle.write("not json\n")
                handle.write("\n")
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("sk-should-not-appear", text)
            self.assertNotIn("also-secret", text)
            events = ledger.read_all()
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["kind"], "cost")
            self.assertEqual(events[0]["task_id"], "t1")

    def test_cost_summary_separates_evidence_classes(self):
        events = [
            {"kind": "cost", "amount_usd": 0.25, "cost_kind": "reported"},
            {"kind": "cost", "amount_usd": 0.10, "cost_kind": "estimate"},
            {"kind": "cost", "amount_usd": None, "cost_kind": "unknown"},
            {"kind": "cost_blocked", "task_id": "t1"},
            {"kind": "task_transition"},
        ]
        summary = cost_summary(events)
        self.assertEqual(summary["reported_usd"], 0.25)
        self.assertEqual(summary["estimated_usd"], 0.10)
        self.assertEqual(summary["unknown_count"], 1)
        self.assertEqual(summary["blocked_count"], 1)

    def test_tail_limits_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Ledger(Path(tmp) / "ledger.jsonl")
            for index in range(5):
                ledger.append("tick", index=index)
            self.assertEqual(len(ledger.tail(2)), 2)
            self.assertEqual(ledger.tail(0), [])


class PolicyTests(unittest.TestCase):
    def test_from_env_parses_cap_and_flags(self):
        policy = Policy.from_env(
            {
                "AUTOPILOT_MAX_TASK_COST_USD": "1.50",
                "AUTOPILOT_ALLOW_PUSH": "1",
                "AUTOPILOT_REQUIRE_VERIFY": "0",
                "AUTOPILOT_HOME": "/example/autopilot-home",
            }
        )
        self.assertEqual(policy.max_task_cost_usd, 1.5)
        self.assertTrue(policy.allow_push)
        self.assertFalse(policy.require_verification)
        self.assertEqual(policy.state_dir, Path("/example/autopilot-home"))

    def test_invalid_cap_is_config_error(self):
        with self.assertRaises(PolicyError):
            Policy.from_env({"AUTOPILOT_MAX_TASK_COST_USD": "nope"})
        with self.assertRaises(PolicyError):
            Policy.from_env({"AUTOPILOT_MAX_TASK_COST_USD": "-1"})

    def test_cost_check_unknown_is_opt_in_conservative(self):
        policy = Policy(max_task_cost_usd=1.0)
        policy.check_cost("t1", 0.5, 0.4)
        policy.check_cost("t1", None, 0.0)
        with self.assertRaises(CostCapExceeded):
            policy.check_cost("t1", 0.2, 0.9)
        strict = Policy(max_task_cost_usd=1.0, require_cost_estimate=True)
        with self.assertRaises(CostCapExceeded):
            strict.check_cost("t1", None, 0.0)

    def test_verification_gate(self):
        policy = Policy(require_verification=True)
        self.assertTrue(policy.verification_allows_commit(True))
        self.assertFalse(policy.verification_allows_commit(False))
        self.assertTrue(policy.verification_allows_commit(False, required=False))

    def test_push_policy_fails_closed(self):
        default = Policy()
        self.assertFalse(default.push_allowed("feature"))
        self.assertFalse(default.push_allowed("main"))
        enabled = Policy(allow_push=True)
        self.assertTrue(enabled.push_allowed("feature"))
        self.assertFalse(enabled.push_allowed("main"))
        self.assertFalse(enabled.push_allowed("master"))
        self.assertTrue(Policy(allow_push=True, allow_protected_push=True).push_allowed("main"))
        # force-push is always refused, even if a flag is set.
        self.assertFalse(Policy(allow_push=True, allow_force_push=True).push_allowed("feature"))
        self.assertFalse(enabled.push_allowed("feature", force=True))
        self.assertEqual(enabled.push_denial_reason("main"), "protected_branch")
        self.assertEqual(default.push_denial_reason("feature"), "push_not_enabled")
        self.assertEqual(enabled.push_denial_reason("feature", force=True), "force_push_forbidden")

    def test_boundary_helper(self):
        self.assertTrue(Policy.boundary_reached("b", "b"))
        self.assertFalse(Policy.boundary_reached("a", "b"))
        self.assertFalse(Policy.boundary_reached("a", None))


if __name__ == "__main__":
    unittest.main()
