# SPDX-License-Identifier: Apache-2.0
"""Watchdog, health endpoint, PID-safety, and orphan cleanup tests.

Plan section: 7 (health endpoint, PID-safe restart semantics, duplicate leader
refusal, orphan cleanup, STOP respected, bounded restart failures) and WS-12.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path

_SRC = str(Path(__file__).resolve().parents[1])
if not sys.path or sys.path[0] != _SRC:
    sys.path.insert(0, _SRC)

from autopilot.core.ledger import Ledger
from autopilot.core.process import (
    LeaderLock,
    PID_FILENAME,
    clear_pid_file,
    pid_entry_alive,
    process_alive,
    process_group_alive,
    process_start_ticks,
    read_pid_file,
    supervisor_leader_alive,
    supervisor_lock_held,
    write_pid_file,
)
from autopilot.core.state import StateStore
from autopilot.supervision.health import (
    health_endpoint_smoke,
    health_payload,
)
from autopilot.supervision.watchdog import WatchdogHooks, main as watchdog_main


class HealthEndpointTests(unittest.TestCase):
    def test_health_payload_reports_supervisor_task_stop_and_stall(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save(
                {
                    "status": "running",
                    "running": True,
                    "current_task": "t1",
                    "tasks": [{"id": "t1", "state": "running"}],
                    "stop_reason": None,
                }
            )
            Ledger(StateStore(state_dir).ledger_path).append(
                "stall_detected", task_id="t1", policy="wait", window_s=5
            )
            write_pid_file(
                state_dir / PID_FILENAME,
                {
                    "pid": os.getpid(),
                    "start_ticks": process_start_ticks(os.getpid()),
                },
            )
            payload = health_payload(state_dir)
            self.assertEqual(payload["status"], "running")
            self.assertEqual(payload["current_task"], "t1")
            self.assertTrue(payload["supervisor"]["leader_alive"])
            self.assertTrue(payload["stall"]["detected"])
            self.assertEqual(payload["stall"]["task_id"], "t1")
            self.assertEqual(payload["stop_reason"], "")

            StateStore(state_dir).request_stop("operator pause")
            stopped = health_payload(state_dir)
            self.assertEqual(stopped["status"], "stopped")
            self.assertFalse(stopped["ready"])
            self.assertTrue(stopped["stop_requested"])
            self.assertEqual(stopped["stop_reason"], "operator pause")
            self.assertIn("stop_active", stopped["issues"])

    def test_health_payload_state_stop_reason_wins_over_stop_file(self):
        # A persisted state reason always wins; only an empty state reason
        # falls back to the STOP file reason (pins the precedence the
        # health stop_reason resolution implements).
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).request_stop("file reason")
            StateStore(state_dir).save(
                {
                    "status": "running",
                    "running": True,
                    "current_task": "t1",
                    "tasks": [{"id": "t1", "state": "running"}],
                    "stop_reason": "state reason",
                }
            )
            payload = health_payload(state_dir)
            self.assertTrue(payload["stop_requested"])
            self.assertEqual(payload["stop_reason"], "state reason")

    def test_health_endpoint_smoke_loopback(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save({"status": "idle", "tasks": []})
            payload = health_endpoint_smoke(state_dir)
            self.assertEqual(payload["status"], "idle")
            for key in (
                "supervisor",
                "current_task",
                "stop_reason",
                "stall",
                "live",
                "ready",
            ):
                self.assertIn(key, payload)

    def test_health_payload_flags_stale_pid_and_missing_supervisor(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save(
                {
                    "status": "running",
                    "running": True,
                    "current_task": "t1",
                    "tasks": [{"id": "t1", "state": "running"}],
                }
            )
            write_pid_file(
                state_dir / PID_FILENAME,
                {"pid": 9999999, "start_ticks": 1},
            )
            payload = health_payload(state_dir)
            self.assertEqual(payload["status"], "degraded")
            self.assertIn("stale_supervisor_pid", payload["issues"])


class ProcessSafetyTests(unittest.TestCase):
    def test_leader_lock_prevents_duplicate_and_stale_pid_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            first = LeaderLock(state_dir)
            second = LeaderLock(state_dir)
            self.assertTrue(first.acquire())
            try:
                self.assertFalse(second.acquire())
            finally:
                first.release()
            self.assertTrue(second.acquire())
            second.release()

            ticks = process_start_ticks(os.getpid())
            self.assertTrue(process_alive(os.getpid(), start_ticks=ticks))
            self.assertFalse(
                process_alive(os.getpid(), start_ticks=(ticks or 0) + 12345)
            )
            pid_path = state_dir / PID_FILENAME
            write_pid_file(
                pid_path,
                {"pid": 9999999, "start_ticks": 1},
            )
            entry = read_pid_file(pid_path)
            self.assertIsNotNone(entry)
            self.assertFalse(pid_entry_alive(entry))
            self.assertTrue(clear_pid_file(pid_path))
            self.assertIsNone(read_pid_file(pid_path))

    def test_unverifiable_pid_is_not_leader_unless_lock_held(self):
        # A live PID without start ticks cannot be tied to a process, so it
        # must not mask a dead supervisor. The leader lock remains a valid
        # positive proof when it is held.
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            (state_dir / PID_FILENAME).write_text(
                json.dumps({"pid": os.getpid(), "started_at": "legacy"}),
                encoding="utf-8",
            )
            entry = read_pid_file(state_dir / PID_FILENAME)
            self.assertIsNotNone(entry)
            self.assertFalse(pid_entry_alive(entry))
            self.assertFalse(supervisor_leader_alive(entry, state_dir))

            lock = LeaderLock(state_dir)
            self.assertTrue(lock.acquire())
            try:
                self.assertTrue(supervisor_leader_alive(entry, state_dir))
            finally:
                lock.release()

            # With real start ticks the same live process is a verified leader.
            write_pid_file(
                state_dir / PID_FILENAME,
                {"pid": os.getpid(), "start_ticks": process_start_ticks(os.getpid())},
            )
            entry = read_pid_file(state_dir / PID_FILENAME)
            self.assertIsNotNone(entry)
            self.assertTrue(supervisor_leader_alive(entry, state_dir))

    def test_fix_clears_unverified_live_pid_without_restarting(self):
        # A live PID without usable identity must not be treated as the running
        # leader: fix should clear the untrusted entry instead of no-op'ing.
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save(
                {"status": "idle", "running": False, "tasks": []}
            )
            (state_dir / PID_FILENAME).write_text(
                json.dumps({"pid": os.getpid(), "started_at": "legacy"}),
                encoding="utf-8",
            )
            hooks = WatchdogHooks(state_dir, tasks_path=None)
            before = hooks.check()
            self.assertEqual(before.health, "degraded")
            self.assertIn("supervisor_pid_identity_unverified", before.issues)
            report = hooks.fix()
            self.assertEqual(report.action, "none")
            self.assertFalse((state_dir / PID_FILENAME).exists())
            after = hooks.check()
            self.assertEqual(after.health, "idle")
            self.assertEqual(after.issues, ())

    def test_fix_skips_cleanup_and_requeue_when_leader_lock_held(self):
        # A live leader is authoritative even when the PID entry is dead: its
        # active_pgid must not be killed and its unexpired lease must not be
        # requeued (that would duplicate running work).
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            child = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                start_new_session=True,
            )
            try:
                time.sleep(0.05)
                self.assertTrue(process_group_alive(child.pid))
                now = time.time()
                StateStore(state_dir).save(
                    {
                        "status": "running",
                        "running": True,
                        "current_task": "t1",
                        "active_pgid": child.pid,
                        "tasks": [
                            {
                                "id": "t1",
                                "state": "running",
                                "lease_owner": "supervisor",
                                "leased_at": now,
                                "lease_expires_at": now + 3600,
                            }
                        ],
                    }
                )
                (state_dir / PID_FILENAME).write_text(
                    json.dumps({"pid": 9999999, "start_ticks": 1}),
                    encoding="utf-8",
                )
                lock = LeaderLock(state_dir)
                self.assertTrue(lock.acquire())
                try:
                    hooks = WatchdogHooks(state_dir, tasks_path=None)
                    report = hooks.fix()
                    self.assertEqual(report.action, "none")
                    self.assertTrue(process_group_alive(child.pid))
                    task = StateStore(state_dir).load()["tasks"][0]
                    self.assertEqual(task["state"], "running")
                    self.assertIsNotNone(task.get("lease_expires_at"))
                finally:
                    lock.release()
            finally:
                child.kill()
                child.wait(timeout=5)

    def test_fix_noop_when_lock_held_and_pid_entry_missing(self):
        # The supervisor exports its PID file only after acquiring the leader
        # lock, so a fix() running in that window -- or after the PID file is
        # deleted while the supervisor runs -- must report a clean no-op
        # instead of crashing on the missing PID entry.
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save(
                {"status": "running", "running": True, "tasks": []}
            )
            lock = LeaderLock(state_dir)
            self.assertTrue(lock.acquire())
            try:
                hooks = WatchdogHooks(state_dir, tasks_path=None)
                report = hooks.fix()
                self.assertEqual(report.action, "none")
                self.assertEqual(report.detail, "supervisor already running")
                self.assertIsNone(report.pid)
                # check() agrees: the held lock is positive proof of a leader,
                # so no leader-related issue may be reported.
                check = hooks.check()
                self.assertFalse(check.stopped)
                self.assertNotIn("supervisor_not_running", check.issues)
                self.assertNotIn("stale_supervisor_pid", check.issues)
            finally:
                lock.release()

    def test_orphan_process_group_is_cleaned_and_alerted(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            child = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                start_new_session=True,
            )
            try:
                time.sleep(0.05)
                self.assertTrue(process_group_alive(child.pid))
                StateStore(state_dir).save(
                    {
                        "status": "completed",
                        "running": False,
                        "active_pgid": child.pid,
                        "tasks": [{"id": "t1", "state": "done"}],
                    }
                )
                hooks = WatchdogHooks(state_dir, log_file=state_dir / "wd.log")
                report = hooks.fix()
                self.assertEqual(report.action, "orphan_cleaned")
                self.assertFalse(process_group_alive(child.pid))
                state = json.loads(
                    (state_dir / "state.json").read_text(encoding="utf-8")
                )
                self.assertIsNone(state["active_pgid"])
                kinds = [e["kind"] for e in Ledger(state_dir / "ledger.jsonl").read_all()]
                self.assertIn("orphan_process_cleaned", kinds)
                alerts = [
                    json.loads(line)
                    for line in (state_dir / "alerts.jsonl")
                    .read_text(encoding="utf-8")
                    .splitlines()
                    if line.strip()
                ]
                self.assertIn("orphan_process", [item["event"] for item in alerts])
            finally:
                if child.poll() is None:
                    child.kill()
                child.wait(timeout=5)

    def test_fix_failure_is_visible_and_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            StateStore(state_dir).save(
                {
                    "status": "running",
                    "running": True,
                    "current_task": "t1",
                    "tasks": [{"id": "t1", "state": "running"}],
                }
            )
            tasks = Path(tmp) / "tasks.yaml"
            tasks.write_text(
                "version: 2\nstop_after: nope\ntasks:\n  - id: t1\n",
                encoding="utf-8",
            )
            hooks = WatchdogHooks(
                state_dir,
                tasks_path=tasks,
                log_file=state_dir / "logs" / "watchdog.log",
                startup_wait_s=2.0,
                max_consecutive_failures=1,
            )
            report = hooks.fix()
            self.assertEqual(report.action, "restart_failed")
            self.assertFalse(report.healthy)
            self.assertIn("restart_failed", report.issues)
            wd_state = json.loads(
                (state_dir / "watchdog-state.json").read_text(encoding="utf-8")
            )
            self.assertEqual(wd_state["consecutive_failures"], 1)
            kinds = [e["kind"] for e in Ledger(state_dir / "ledger.jsonl").read_all()]
            self.assertIn("watchdog_restart_failed", kinds)
            alerts = [
                json.loads(line)
                for line in (state_dir / "alerts.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
                if line.strip()
            ]
            self.assertIn("crash", [item["event"] for item in alerts])

            suppressed = hooks.fix()
            self.assertEqual(suppressed.action, "restart_suppressed")
            self.assertFalse(suppressed.healthy)
            self.assertIn("restart_limit_reached", suppressed.issues)

    def test_watchdog_cli_check_reports_json_and_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save({"status": "idle", "tasks": []})
            out = io.StringIO()
            with redirect_stdout(out):
                code = watchdog_main(
                    ["--check", "--state-dir", str(state_dir), "--json"]
                )
            self.assertEqual(code, 0)
            payload = json.loads(out.getvalue())
            self.assertEqual(payload["health"], "idle")
            self.assertTrue(payload["healthy"])

            StateStore(state_dir).request_stop("stop now")
            out = io.StringIO()
            with redirect_stdout(out):
                code = watchdog_main(["--fix", "--state-dir", str(state_dir)])
            self.assertEqual(code, 0)
            self.assertIn("stopped=True", out.getvalue())


if __name__ == "__main__":
    unittest.main()
