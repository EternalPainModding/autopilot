# SPDX-License-Identifier: Apache-2.0
"""R28 regression: health must not publish an unverified/foreign supervisor pid.

Plan section: 7 (health endpoint) and section 9 (fail closed). The supervisor
pid file carries the leader PID plus start ticks; missing/wrong ticks mean the
entry may name a recycled foreign process. The held leader lock is still a
valid liveness proof, but only a tick-verified entry may be reported as
``supervisor.pid``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path

_SRC = str(Path(__file__).resolve().parents[1])
if not sys.path or sys.path[0] != _SRC:
    sys.path.insert(0, _SRC)

from autopilot.core.process import (
    LOCK_FILENAME,
    PID_FILENAME,
    process_start_ticks,
    write_pid_file,
)
from autopilot.core.state import StateStore
from autopilot.supervision.health import health_payload


def _running_state() -> dict:
    return {
        "status": "running",
        "running": True,
        "current_task": "t1",
        "tasks": [{"id": "t1", "state": "running"}],
    }


@contextmanager
def _locked_leader(state_dir: Path):
    """Hold the supervisor leader lock in a child and wait until it is held.

    ``flock`` is per open file description, so the lock must be owned by a
    separate process to exercise the lock fallback``supervisor_lock_held``.
    """
    code = (
        "import fcntl, os, sys, time\n"
        "fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o644)\n"
        "fcntl.flock(fd, fcntl.LOCK_EX)\n"
        "print('locked', flush=True)\n"
        "time.sleep(60)\n"
    )
    holder = subprocess.Popen(
        [sys.executable, "-c", code, str(state_dir / LOCK_FILENAME)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert holder.stdout is not None
    try:
        holder.stdout.readline()  # blocks until the child holds the lock
        yield holder
    finally:
        holder.terminate()
        try:
            holder.wait(timeout=5)
        except subprocess.TimeoutExpired:
            holder.kill()
            holder.wait(timeout=5)
        for stream in (holder.stdout, holder.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass


@contextmanager
def _live_foreign_pid():
    """A live PID with no valid identity (nothing to tie it to the leader)."""
    child = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "print('ready', flush=True)\nimport time\ntime.sleep(60)\n",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    assert child.stdout is not None
    try:
        child.stdout.readline()  # blocks until the interpreter is ready
        yield child
    finally:
        child.terminate()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=5)
        for stream in (child.stdout, child.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass


class SupervisorPidIdentityTests(unittest.TestCase):
    def test_locked_leader_unverified_foreign_pid_is_not_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save(_running_state())
            with _live_foreign_pid() as foreign, _locked_leader(state_dir):
                # Simulates a stale/rewritten pid file that dropped the
                # start_ticks identity while the real leader holds the lock.
                (state_dir / PID_FILENAME).write_text(
                    json.dumps(
                        {
                            "pid": foreign.pid,
                            "started_at": "legacy",
                            "pgid": foreign.pid,
                        }
                    ),
                    encoding="utf-8",
                )
                payload = health_payload(state_dir)
                self.assertTrue(payload["supervisor"]["leader_alive"])
                # The lock proves liveness, but the unverifiable entry must
                # not be published as the supervisor identity.
                self.assertIsNone(payload["supervisor"]["pid"])
                self.assertIn(
                    "supervisor_pid_identity_unverified", payload["issues"]
                )
                # The leader is still alive, so this should not look like a
                # dead supervisor/restart condition.
                self.assertEqual(payload["status"], "running")
                self.assertTrue(payload["ready"])

    def test_locked_leader_stale_pid_file_reports_no_pid(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save(_running_state())
            with _locked_leader(state_dir):
                (state_dir / PID_FILENAME).write_text(
                    json.dumps({"pid": 9999999, "start_ticks": 1}),
                    encoding="utf-8",
                )
                payload = health_payload(state_dir)
                self.assertTrue(payload["supervisor"]["leader_alive"])
                self.assertIsNone(payload["supervisor"]["pid"])
                self.assertEqual(payload["issues"], [])
                self.assertEqual(payload["status"], "running")

    def test_unverified_foreign_pid_without_lock_is_degraded(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save(_running_state())
            with _live_foreign_pid() as foreign:
                (state_dir / PID_FILENAME).write_text(
                    json.dumps({"pid": foreign.pid, "started_at": "legacy"}),
                    encoding="utf-8",
                )
                payload = health_payload(state_dir)
                self.assertFalse(payload["supervisor"]["leader_alive"])
                self.assertIsNone(payload["supervisor"]["pid"])
                self.assertIn(
                    "supervisor_pid_identity_unverified", payload["issues"]
                )
                self.assertEqual(payload["status"], "degraded")
                self.assertFalse(payload["ready"])

    def test_tick_verified_pid_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save(_running_state())
            with _locked_leader(state_dir) as holder:
                write_pid_file(
                    state_dir / PID_FILENAME,
                    {
                        "pid": holder.pid,
                        "start_ticks": process_start_ticks(holder.pid),
                    },
                )
                payload = health_payload(state_dir)
                self.assertTrue(payload["supervisor"]["leader_alive"])
                self.assertEqual(payload["supervisor"]["pid"], holder.pid)
                self.assertEqual(payload["issues"], [])