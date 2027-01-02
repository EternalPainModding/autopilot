# SPDX-License-Identifier: Apache-2.0
"""R19 bughunt round: cost-cap spent enforcement + fail-closed env parsing.

Plan section: 4 (cost guard: the per-task cap is enforced before and during
paid work), 9 (security & safety: fail closed), 10 (operations configuration).
Covers three findings from the targeted logic hunt:

1. ``Policy.check_cost`` skipped the spent-vs-cap comparison whenever the
   pre-claim estimate was unknown (the default for OpenCode), so a task
   already over its cap could be re-claimed for another paid attempt after
   ``autopilot retry`` requeued the cost-blocked task.
2. ``AUTOPILOT_ALERT_MAX_PER_MINUTE=-5`` clamped to the ``0`` = unlimited
   sentinel, silently disabling alert rate limiting (fail-open), while the
   JSON config parser for the same field rejects negatives outright.
3. ``_env_bool`` silently defaulted malformed boolean env values (e.g. the
   typo ``ture``), dropping an explicit operator opt-in, unlike every other
   parser in the policy module which raises ``PolicyError``.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

_SRC = str(Path(__file__).resolve().parents[1])
if not sys.path or sys.path[0] != _SRC:
    sys.path.insert(0, _SRC)

from autopilot.core.errors import CostCapExceeded, PolicyError
from autopilot.core.ledger import Ledger
from autopilot.core.models import Task, TaskState
from autopilot.core.policy import Policy
from autopilot.core.queue import Queue
from autopilot.supervision.alerts import AlertManager
from autopilot.supervision.config import (
    DEFAULT_ALERT_MAX_PER_MINUTE,
    AlertConfig,
    SupervisionConfig,
)


class UnknownEstimateSpentEnforcementTests(unittest.TestCase):
    """Bug 1: spent-vs-cap stays enforced when the estimate is unknown."""

    def test_spent_over_cap_blocks_when_estimate_unknown(self):
        policy = Policy(max_task_cost_usd=5.0)
        with self.assertRaises(CostCapExceeded):
            policy.check_cost("t1", None, 6.0)

    def test_consistent_with_zero_estimate(self):
        """Same spent amount: unknown estimate and 0.0 estimate agree.

        The old code made ``check_cost(id, None, over_cap)`` pass while
        ``check_cost(id, 0.0, over_cap)`` raised — identical state,
        different verdict based only on None vs 0.0.
        """
        policy = Policy(max_task_cost_usd=5.0)

        def verdict(estimate: float | None, spent: float) -> str:
            try:
                policy.check_cost("t1", estimate, spent)
                return "pass"
            except CostCapExceeded:
                return "blocked"

        for spent in (0.0, 4.999, 5.0, 5.001, 6.0, 100.0):
            with self.subTest(spent=spent):
                self.assertEqual(verdict(None, spent), verdict(0.0, spent))

    def test_spent_at_or_below_cap_allows_unknown_estimate(self):
        policy = Policy(max_task_cost_usd=5.0)
        policy.check_cost("t1", None, 0.0)
        policy.check_cost("t1", None, 4.0)
        policy.check_cost("t1", None, 5.0)  # boundary matches 0.0-estimate behavior

    def test_spent_validation_applies_without_estimate(self):
        policy = Policy(max_task_cost_usd=5.0)
        bad_values = (
            float("nan"),
            float("inf"),
            float("-inf"),
            -1.0,
            True,
            False,
            "x",
            object(),
        )
        for bad in bad_values:
            with self.subTest(spent=bad):
                with self.assertRaises(PolicyError):
                    policy.check_cost("t1", None, bad)

    def test_no_cap_makes_spent_check_inert(self):
        Policy().check_cost("t1", None, 999.0)

    def test_strict_estimate_mode_unchanged(self):
        policy = Policy(max_task_cost_usd=5.0, require_cost_estimate=True)
        with self.assertRaises(CostCapExceeded):
            policy.check_cost("t1", None, 0.0)

    def test_queue_claim_blocked_pre_claim_when_spent_over_cap(self):
        """The reachable hole: retry requeues a cost-blocked task; the next
        claim must refuse another paid attempt once ledger spend is over cap.
        """
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.jsonl"
            ledger = Ledger(path)
            queue = Queue([Task(id="t1")], ledger=ledger)
            queue.refresh_ready()
            policy = Policy(max_task_cost_usd=5.0)
            with self.assertRaises(CostCapExceeded):
                queue.claim(
                    "t1",
                    cost_estimate_usd=None,
                    spent_usd=6.0,
                    policy=policy,
                )
            task = queue.get("t1")
            self.assertIs(task.state, TaskState.READY)
            self.assertEqual(task.attempts, 0)
            kinds = [event.get("kind") for event in ledger.read_all()]
            self.assertIn("cost_blocked", kinds)


class AlertRateLimitEnvTests(unittest.TestCase):
    """Bug 2: a negative rate-limit env value must not disable limiting."""

    def test_negative_env_falls_back_to_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = AlertManager(
                Path(tmp), env={"AUTOPILOT_ALERT_MAX_PER_MINUTE": "-5"}
            )
            self.assertEqual(manager.max_per_minute, DEFAULT_ALERT_MAX_PER_MINUTE)
            padded = AlertManager(
                Path(tmp), env={"AUTOPILOT_ALERT_MAX_PER_MINUTE": " -5 "}
            )
            self.assertEqual(padded.max_per_minute, DEFAULT_ALERT_MAX_PER_MINUTE)

    def test_negative_env_falls_back_to_config_value(self):
        config = SupervisionConfig(alerts=AlertConfig(max_per_minute=7))
        with tempfile.TemporaryDirectory() as tmp:
            manager = AlertManager(
                Path(tmp),
                env={"AUTOPILOT_ALERT_MAX_PER_MINUTE": "-5"},
                config=config,
            )
            self.assertEqual(manager.max_per_minute, 7)

    def test_zero_and_positive_env_values_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            zero = AlertManager(
                Path(tmp), env={"AUTOPILOT_ALERT_MAX_PER_MINUTE": "0"}
            )
            self.assertEqual(zero.max_per_minute, 0)  # explicit unlimited sentinel
            nine = AlertManager(Path(tmp), env={"AUTOPILOT_ALERT_MAX_PER_MINUTE": "9"})
            self.assertEqual(nine.max_per_minute, 9)


class StrictBoolEnvTests(unittest.TestCase):
    """Bug 3: malformed boolean env values raise instead of silently defaulting."""

    BOOL_VARS: tuple[tuple[str, bool], ...] = (
        ("AUTOPILOT_REQUIRE_VERIFY", True),
        ("AUTOPILOT_ALLOW_PUSH", False),
        ("AUTOPILOT_ALLOW_PROTECTED_PUSH", False),
        ("AUTOPILOT_ALLOW_PROTECTED_BRANCH", False),
        ("AUTOPILOT_COST_CAP_REQUIRE_ESTIMATE", False),
    )

    def _flag(self, policy: Policy, name: str) -> bool:
        return {
            "AUTOPILOT_REQUIRE_VERIFY": policy.require_verification,
            "AUTOPILOT_ALLOW_PUSH": policy.allow_push,
            "AUTOPILOT_ALLOW_PROTECTED_PUSH": policy.allow_protected_push,
            "AUTOPILOT_ALLOW_PROTECTED_BRANCH": policy.allow_protected_branch,
            "AUTOPILOT_COST_CAP_REQUIRE_ESTIMATE": policy.require_cost_estimate,
        }[name]

    def test_typo_raises_naming_variable(self):
        for name, _default in self.BOOL_VARS:
            with self.subTest(name=name):
                with self.assertRaises(PolicyError) as ctx:
                    Policy.from_env({name: "ture"})
                self.assertIn(name, str(ctx.exception))

    def test_valid_values_accepted(self):
        policy = Policy.from_env(
            {
                "AUTOPILOT_REQUIRE_VERIFY": " FALSE ",
                "AUTOPILOT_ALLOW_PUSH": "True",
                "AUTOPILOT_ALLOW_PROTECTED_PUSH": "yes",
                "AUTOPILOT_ALLOW_PROTECTED_BRANCH": "on",
                "AUTOPILOT_COST_CAP_REQUIRE_ESTIMATE": "1",
            }
        )
        self.assertFalse(policy.require_verification)
        self.assertTrue(policy.allow_push)
        self.assertTrue(policy.allow_protected_push)
        self.assertTrue(policy.allow_protected_branch)
        self.assertTrue(policy.require_cost_estimate)

    def test_unset_or_empty_uses_default(self):
        for name, default in self.BOOL_VARS:
            with self.subTest(name=name):
                self.assertEqual(self._flag(Policy.from_env({name: ""}), name), default)
                self.assertEqual(
                    self._flag(Policy.from_env({name: "   "}), name), default
                )
                self.assertEqual(self._flag(Policy.from_env({}), name), default)


if __name__ == "__main__":
    unittest.main()