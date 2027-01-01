# SPDX-License-Identifier: Apache-2.0
"""Fallback classification tests (eligible vs fail-fast failures).

Plan section: 4 (fallback chains) and section 6 (quota/credit, rate limits,
timeouts, unavailable capability = fallback; auth/config = fail fast).
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_SRC = str(Path(__file__).resolve().parents[1])
if not sys.path or sys.path[0] != _SRC:
    sys.path.insert(0, _SRC)

from autopilot.supervisor import FailureClass, classify_failure, is_fallback_eligible


class FallbackClassificationTests(unittest.TestCase):
    def test_fallback_eligible_failures(self):
        eligible = [
            ("insufficient_quota: exceeded your quota", None),
            ("payment required: out of credits", None),
            ("429 too many requests", None),
            ("request timed out", None),
            ("model capability unavailable", None),
            ("temporarily unavailable", None),
            ("anything", "rate_limit"),
            ("anything", "timeout"),
            ("anything", "capability"),
        ]
        for message, kind in eligible:
            with self.subTest(message=message, kind=kind):
                self.assertEqual(
                    classify_failure(message, kind=kind),
                    FailureClass.FALLBACK_ELIGIBLE,
                )
                self.assertTrue(is_fallback_eligible(message, kind=kind))

    def test_auth_and_config_fail_fast(self):
        fail_fast = [
            ("401 unauthorized", None),
            ("invalid api key", None),
            ("missing api key for provider", None),
            ("configuration error: bad endpoint", None),
            ("invalid model id", None),
            ("something", "auth"),
            ("something", "config"),
            ("unknown failure shape", None),
            ("", None),
        ]
        for message, kind in fail_fast:
            with self.subTest(message=message, kind=kind):
                self.assertEqual(
                    classify_failure(message, kind=kind),
                    FailureClass.FAIL_FAST,
                )
                self.assertFalse(is_fallback_eligible(message, kind=kind))


if __name__ == "__main__":
    unittest.main()
