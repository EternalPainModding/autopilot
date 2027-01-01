# SPDX-License-Identifier: Apache-2.0
"""Alerting tests: dedupe, delivery, redaction, failure visibility, triggers.

Plan section: 7 (alerting dedupe/rate-limit/destinations, no secrets) and
WS-6 (cost-burn, stall, crash, phase-end alerts; delivery failure visible).
"""

from __future__ import annotations

import io
import json
import shlex
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

_SRC = str(Path(__file__).resolve().parents[1])
if not sys.path or sys.path[0] != _SRC:
    sys.path.insert(0, _SRC)

from autopilot.core.ledger import Ledger
from autopilot.supervision.alerts import (
    AlertManager,
    emit_alerts_from_ledger,
    emit_phase_end_alert,
)


class AlertDedupeAndDeliveryTests(unittest.TestCase):
    def test_dedupe_by_timestamp_and_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            manager = AlertManager(state_dir)
            ts = "2026-01-01T00:00:00+00:00"
            first = manager.emit("stall", "first", ts=ts, task_id="t1")
            second = manager.emit("stall", "duplicate", ts=ts, task_id="t1")
            self.assertTrue(first.delivered)
            self.assertIn("file", first.destinations)
            self.assertFalse(second.delivered)
            self.assertTrue(second.deduped)
            other_event = manager.emit("cost_cap", "other", ts=ts)
            other_ts = manager.emit("stall", "later", ts="2026-01-01T00:00:01+00:00")
            self.assertTrue(other_event.delivered)
            self.assertTrue(other_ts.delivered)
            lines = [
                json.loads(line)
                for line in (state_dir / "alerts.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
                if line.strip()
            ]
            self.assertEqual(len(lines), 3)
            self.assertEqual([item["event"] for item in lines], ["stall", "cost_cap", "stall"])
            self.assertEqual(lines[0]["dedupe_key"], f"{ts}|stall")
            state = json.loads(
                (state_dir / "alerts-state.json").read_text(encoding="utf-8")
            )
            self.assertEqual(state["duplicates"], 1)

    def test_stdout_redaction_and_command_delivery(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            out_file = state_dir / "delivered.json"
            command = f"cat > {shlex.quote(str(out_file))}"
            manager = AlertManager(
                state_dir,
                stdout=True,
                command=command,
                env={},
            )
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                delivery = manager.emit(
                    "cost_cap",
                    "token=sk-1234567890secret api_key=topsecret",
                    ts="2026-01-01T00:00:00+00:00",
                    data={"api_key": "inline-secret", "note": "ok"},
                )
            self.assertTrue(delivery.delivered)
            self.assertIn("stdout", delivery.destinations)
            self.assertIn("command", delivery.destinations)
            self.assertIn("file", delivery.destinations)
            self.assertTrue(out_file.exists())
            delivered = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertEqual(delivered["event"], "cost_cap")
            self.assertEqual(delivered["data"]["api_key"], "[REDACTED]")
            log_text = (state_dir / "alerts.jsonl").read_text(encoding="utf-8")
            self.assertNotIn("sk-1234567890secret", log_text)
            self.assertNotIn("inline-secret", log_text)
            self.assertNotIn("sk-1234567890secret", stdout.getvalue())
            self.assertNotIn("topsecret", stdout.getvalue())
            self.assertIn("[REDACTED]", log_text)

    def test_delivery_failure_is_visible_and_webhook_hook(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            manager = AlertManager(
                state_dir,
                command="exit 7",
                webhook="http://127.0.0.1:1/unreachable",
                webhook_timeout_s=0.2,
                env={},
            )
            delivery = manager.emit(
                "crash",
                "supervisor restart failed",
                ts="2026-01-01T00:00:00+00:00",
            )
            self.assertTrue(delivery.delivered)  # file still delivered
            self.assertTrue(any(err.startswith("command:") for err in delivery.errors))
            self.assertTrue(any(err.startswith("webhook:") for err in delivery.errors))
            record = json.loads(
                (state_dir / "alerts.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()[0]
            )
            self.assertTrue(record["delivery_errors"])
            state = json.loads(
                (state_dir / "alerts-state.json").read_text(encoding="utf-8")
            )
            self.assertEqual(len(state["delivery_failures"]), 1)
            self.assertEqual(state["delivery_failures"][0]["event"], "crash")

    def test_rate_limit_visible(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            manager = AlertManager(state_dir, max_per_minute=1, env={})
            ts = "2026-01-01T00:00:00+00:00"
            first = manager.emit("stall", "one", ts=ts)
            second = manager.emit("cost_cap", "two", ts=ts)
            self.assertTrue(first.delivered)
            self.assertFalse(second.delivered)
            self.assertTrue(second.rate_limited)
            state = json.loads(
                (state_dir / "alerts-state.json").read_text(encoding="utf-8")
            )
            self.assertEqual(state["rate_limited"], 1)

    def test_ledger_backfill_fires_stall_cost_and_phase_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            ledger = Ledger(state_dir / "ledger.jsonl")
            ledger.append("stall_detected", task_id="t1", policy="end_run", window_s=1)
            ledger.append("cost_stop", task_id="t1", reason="cap exceeded")
            ledger.append("endless_phase_end", reason="max_consecutive_failures", rounds=2)
            first = emit_alerts_from_ledger(state_dir)
            self.assertEqual(
                sorted(item.event for item in first),
                ["cost_cap", "phase_end", "stall"],
            )
            second = emit_alerts_from_ledger(state_dir)
            self.assertTrue(all(item.deduped for item in second))
            events = [
                json.loads(line)["event"]
                for line in (state_dir / "alerts.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
                if line.strip()
            ]
            self.assertEqual(sorted(events), ["cost_cap", "phase_end", "stall"])

    def test_phase_end_alert_direct(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            delivery = emit_phase_end_alert(
                state_dir,
                outcome="completed",
                stop_reason=None,
                cost={"reported_usd": 0.0},
            )
            self.assertEqual(delivery.event, "phase_end")
            self.assertTrue(delivery.delivered)


if __name__ == "__main__":
    unittest.main()
