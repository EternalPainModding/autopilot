# SPDX-License-Identifier: Apache-2.0
"""End-to-end supervision tests against live headless runs.

Plan section: 7 (supervision wiring, PID-safe restart, STOP/cost/stall controls)
and WS-12 (E2E supervision test: live run, controls against live state,
watchdog check/fix, fresh ledger event and delivered alert).
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

_SRC = str(Path(__file__).resolve().parents[1])
if not sys.path or sys.path[0] != _SRC:
    sys.path.insert(0, _SRC)

from autopilot.core.ledger import Ledger
from autopilot.core.process import PID_FILENAME, pid_entry_alive, read_pid_file
from autopilot.core.state import StateStore

REPO_ROOT = Path(__file__).resolve().parents[2]
HAS_TEXTUAL = importlib.util.find_spec("textual") is not None


def _env(state_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    src = str(REPO_ROOT / "src")
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src}:{existing}" if existing else src
    env["AUTOPILOT_HOME"] = str(state_dir)
    return env


def _run_cli(
    args: list[str],
    state_dir: Path,
    *,
    timeout: float = 20.0,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "autopilot.cli.main", *args],
        cwd=str(REPO_ROOT),
        env=_env(state_dir),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _spawn_run(
    tasks: Path, state_dir: Path
) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [
            sys.executable,
            "-m",
            "autopilot.cli.main",
            "run",
            "--tasks",
            str(tasks),
            "--state-dir",
            str(state_dir),
        ],
        cwd=str(REPO_ROOT),
        env=_env(state_dir),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )


def _wait_for(predicate, *, timeout: float = 8.0, interval: float = 0.03) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if predicate():
                return True
        except (OSError, ValueError, json.JSONDecodeError):
            pass
        time.sleep(interval)
    return False


def _state(state_dir: Path) -> dict:
    return json.loads((state_dir / "state.json").read_text(encoding="utf-8"))


def _ledger_events(state_dir: Path) -> list[dict]:
    return Ledger(state_dir / "ledger.jsonl").read_all()


def _write_delay_tasks(
    path: Path,
    repo: Path,
    *,
    delay: float = 0.7,
    retries: int = 0,
) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "version: 2\n"
        "defaults:\n"
        f"  repo: {repo}\n"
        "  branch: experimental\n"
        "  model: provider-a/model-a\n"
        "  harness: stub\n"
        "  commit_required: false\n"
        "  verify: false\n"
        f"  retries: {retries}\n"
        "  stall_seconds: 30\n"
        "tasks:\n"
        "  - id: t1\n"
        "    title: First live task\n"
        "    prompt: one\n"
        f"    stub_delay_seconds: {delay}\n"
        "  - id: t2\n"
        "    title: Second live task\n"
        "    prompt: two\n"
        f"    stub_delay_seconds: {delay}\n",
        encoding="utf-8",
    )


def _write_stall_tasks(path: Path, repo: Path, *, delay: float = 5.0) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "version: 2\n"
        "defaults:\n"
        f"  repo: {repo}\n"
        "  branch: experimental\n"
        "  model: provider-a/model-a\n"
        "  harness: stub\n"
        "  commit_required: false\n"
        "  verify: false\n"
        "  retries: 0\n"
        "tasks:\n"
        "  - id: t1\n"
        "    title: Stalling task\n"
        "    prompt: stall\n"
        "    stall_seconds: 0.15\n"
        "    stall_policy: end_run\n"
        f"    stub_delay_seconds: {delay}\n",
        encoding="utf-8",
    )


def _kill_group(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            proc.kill()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
    if proc.stdout is not None:
        try:
            proc.stdout.close()
        except OSError:
            pass


class LiveControlE2ETests(unittest.TestCase):
    def test_stop_control_live_run_ends_gracefully(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            tasks = root / "tasks.yaml"
            _write_delay_tasks(tasks, root / "repo", delay=0.6)
            proc = _spawn_run(tasks, state_dir)
            try:
                self.assertTrue(
                    _wait_for(
                        lambda: _state(state_dir).get("current_task") == "t1"
                        and _state(state_dir).get("running") is True
                    ),
                    "live run never reached t1",
                )
                result = _run_cli(
                    ["stop", "--state-dir", str(state_dir), "--reason", "live-stop"],
                    state_dir,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue((state_dir / "STOP").exists())
                code = proc.wait(timeout=8)
                self.assertEqual(code, 4, proc.stdout.read() if proc.stdout else "")
            finally:
                _kill_group(proc)
            state = _state(state_dir)
            by_id = {task["id"]: task for task in state["tasks"]}
            self.assertEqual(state["status"], "stopped")
            self.assertEqual(state["stop_reason"], "live-stop")
            self.assertEqual(by_id["t1"]["state"], "done")
            self.assertEqual(by_id["t2"]["state"], "stopped")
            stops = [
                event
                for event in _ledger_events(state_dir)
                if event.get("kind") == "stop"
            ]
            self.assertTrue(any(event.get("reason") == "live-stop" for event in stops))

    def test_cost_brake_live_run_blocks_further_paid_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            tasks = root / "tasks.yaml"
            _write_delay_tasks(tasks, root / "repo", delay=0.6)
            proc = _spawn_run(tasks, state_dir)
            try:
                self.assertTrue(
                    _wait_for(
                        lambda: _state(state_dir).get("current_task") == "t1"
                    ),
                    "live run never reached t1",
                )
                result = _run_cli(
                    [
                        "cost-brake",
                        "--state-dir",
                        str(state_dir),
                        "--reason",
                        "burn",
                    ],
                    state_dir,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(
                    "cost_brake:burn",
                    (state_dir / "STOP").read_text(encoding="utf-8"),
                )
                code = proc.wait(timeout=8)
                self.assertEqual(code, 3, proc.stdout.read() if proc.stdout else "")
            finally:
                _kill_group(proc)
            state = _state(state_dir)
            by_id = {task["id"]: task for task in state["tasks"]}
            self.assertEqual(state["status"], "cost_stopped")
            self.assertEqual(state["stop_reason"], "cost_brake:burn")
            self.assertEqual(by_id["t1"]["state"], "done")
            self.assertEqual(by_id["t2"]["state"], "stopped")
            events = _ledger_events(state_dir)
            starts = [e for e in events if e.get("kind") == "start"]
            self.assertEqual([e.get("task_id") for e in starts], ["t1"])
            self.assertIn("cost_stop", [e.get("kind") for e in events])
            alerts = [
                json.loads(line)
                for line in (state_dir / "alerts.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
                if line.strip()
            ]
            self.assertIn("cost_cap", [item["event"] for item in alerts])

    def test_restart_stalled_requeues_task_from_live_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            tasks = root / "tasks.yaml"
            _write_stall_tasks(tasks, root / "repo", delay=5.0)
            proc = _spawn_run(tasks, state_dir)
            try:
                code = proc.wait(timeout=8)
                self.assertEqual(code, 5, proc.stdout.read() if proc.stdout else "")
            finally:
                _kill_group(proc)
            state = _state(state_dir)
            self.assertEqual(state["status"], "stalled")
            self.assertEqual(state["stop_reason"], "stall:t1")
            self.assertTrue(state["tasks"][0]["last_error"].startswith("harness_failed:stall"))
            alerts = [
                json.loads(line)
                for line in (state_dir / "alerts.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
                if line.strip()
            ]
            self.assertIn("stall", [item["event"] for item in alerts])

            result = _run_cli(
                ["restart-stalled", "--state-dir", str(state_dir), "--reason", "retry"],
                state_dir,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            state = _state(state_dir)
            self.assertEqual(state["status"], "ready")
            self.assertIsNone(state["stop_reason"])
            self.assertEqual(state["tasks"][0]["state"], "ready")
            events = _ledger_events(state_dir)
            self.assertIn("stall_restart", [e.get("kind") for e in events])

    def test_watchdog_check_and_fix_restarts_killed_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            tasks = root / "tasks.yaml"
            repo = root / "repo"
            _write_delay_tasks(tasks, repo, delay=2.5, retries=1)
            # Keep only t1 so restart is deterministic.
            text = tasks.read_text(encoding="utf-8")
            tasks.write_text(text.split("  - id: t2", 1)[0], encoding="utf-8")
            proc = _spawn_run(tasks, state_dir)
            new_pid: int | None = None
            try:
                self.assertTrue(
                    _wait_for(
                        lambda: _state(state_dir).get("current_task") == "t1"
                        and read_pid_file(state_dir / PID_FILENAME) is not None
                    ),
                    "live run never wrote pid file",
                )
                env = _env(state_dir)
                check = subprocess.run(
                    [
                        "bash",
                        str(REPO_ROOT / "bin" / "autopilot-watchdog.sh"),
                        "--check",
                        "--state-dir",
                        str(state_dir),
                        "--log-file",
                        str(state_dir / "logs" / "watchdog.log"),
                    ],
                    cwd=str(REPO_ROOT),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
                self.assertIn("health=running", check.stdout)
                self.assertIn("healthy=True", check.stdout)
                old_entry = read_pid_file(state_dir / PID_FILENAME)
                self.assertIsNotNone(old_entry)
                old_pid = int(old_entry["pid"])
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=5)
                self.assertTrue(
                    _wait_for(lambda: not pid_entry_alive(old_entry)),
                    "killed supervisor still reported alive",
                )
                stale = subprocess.run(
                    [
                        "bash",
                        str(REPO_ROOT / "bin" / "autopilot-watchdog.sh"),
                        "--check",
                        "--state-dir",
                        str(state_dir),
                    ],
                    cwd=str(REPO_ROOT),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                self.assertEqual(stale.returncode, 1, stale.stdout + stale.stderr)
                self.assertIn("health=degraded", stale.stdout)
                self.assertIn("stale_supervisor_pid", stale.stdout)
                fixed = subprocess.run(
                    [
                        "bash",
                        str(REPO_ROOT / "bin" / "autopilot-watchdog.sh"),
                        "--fix",
                        "--state-dir",
                        str(state_dir),
                        "--tasks",
                        str(tasks),
                        "--startup-wait",
                        "1.0",
                    ],
                    cwd=str(REPO_ROOT),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                self.assertEqual(fixed.returncode, 0, fixed.stdout + fixed.stderr)
                self.assertIn("action=restarted", fixed.stdout)
                self.assertTrue(
                    _wait_for(
                        lambda: (entry := read_pid_file(state_dir / PID_FILENAME))
                        is not None
                        and int(entry["pid"]) != old_pid
                        and pid_entry_alive(entry)
                    ),
                    "watchdog restart did not produce a live new leader",
                )
                new_entry = read_pid_file(state_dir / PID_FILENAME)
                assert new_entry is not None
                new_pid = int(new_entry["pid"])
                events = _ledger_events(state_dir)
                kinds = [event.get("kind") for event in events]
                self.assertIn("watchdog_restart", kinds)
                self.assertIn("stale_lease_recovered", kinds)
                self.assertIn("watchdog_stale_pid_cleared", kinds)
                alerts = [
                    json.loads(line)
                    for line in (state_dir / "alerts.jsonl")
                    .read_text(encoding="utf-8")
                    .splitlines()
                    if line.strip()
                ]
                self.assertIn("crash", [item["event"] for item in alerts])
            finally:
                _kill_group(proc)
                if new_pid is not None:
                    try:
                        os.killpg(new_pid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError, OSError):
                        pass

    def test_watchdog_fix_does_not_spend_exhausted_retry_budget(self):
        # Regression: after a SIGKILL the active task still holds a valid
        # lease, and recovery requeued it even when the crashed attempt had
        # already spent the task's retry budget. With retries: 0 the task must
        # be blocked instead of starting a second paid attempt.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            tasks = root / "tasks.yaml"
            repo = root / "repo"
            _write_delay_tasks(tasks, repo, delay=2.5)
            # Keep only t1 so restart is deterministic; retries stays 0 so
            # the single crashed attempt has exhausted the budget.
            text = tasks.read_text(encoding="utf-8")
            tasks.write_text(text.split("  - id: t2", 1)[0], encoding="utf-8")
            proc = _spawn_run(tasks, state_dir)
            old_pid: int | None = None
            new_pid: int | None = None
            try:
                self.assertTrue(
                    _wait_for(
                        lambda: _state(state_dir).get("current_task") == "t1"
                        and read_pid_file(state_dir / PID_FILENAME) is not None
                    ),
                    "live run never wrote pid file",
                )
                old_entry = read_pid_file(state_dir / PID_FILENAME)
                self.assertIsNotNone(old_entry)
                old_pid = int(old_entry["pid"])
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=5)
                self.assertTrue(
                    _wait_for(lambda: not pid_entry_alive(old_entry)),
                    "killed supervisor still reported alive",
                )
                fixed = subprocess.run(
                    [
                        "bash",
                        str(REPO_ROOT / "bin" / "autopilot-watchdog.sh"),
                        "--fix",
                        "--state-dir",
                        str(state_dir),
                        "--tasks",
                        str(tasks),
                        "--startup-wait",
                        "1.0",
                    ],
                    cwd=str(REPO_ROOT),
                    env=_env(state_dir),
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                self.assertEqual(fixed.returncode, 0, fixed.stdout + fixed.stderr)
                state = _state(state_dir)
                task = next(
                    item for item in state["tasks"] if item["id"] == "t1"
                )
                self.assertEqual(task["state"], "blocked")
                self.assertEqual(task["last_error"], "retries_exhausted")
                self.assertEqual(task["attempts"], 1)
                starts = [
                    event
                    for event in _ledger_events(state_dir)
                    if event.get("kind") == "start"
                    and event.get("task_id") == "t1"
                ]
                self.assertEqual(len(starts), 1)
                # A restart may still be spawned, but it must not run the
                # exhausted task; reap it so no leaked process remains.
                entry = read_pid_file(state_dir / PID_FILENAME)
                if entry is not None:
                    try:
                        candidate = int(entry["pid"])
                    except (TypeError, ValueError):
                        candidate = None
                    if (
                        candidate is not None
                        and candidate != old_pid
                        and pid_entry_alive(entry)
                    ):
                        new_pid = candidate
            finally:
                _kill_group(proc)
                if new_pid is not None:
                    try:
                        os.killpg(new_pid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError, OSError):
                        pass

    def test_duplicate_supervisor_refuses_duplicate_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            tasks = root / "tasks.yaml"
            _write_delay_tasks(tasks, root / "repo", delay=2.0)
            text = tasks.read_text(encoding="utf-8")
            tasks.write_text(text.split("  - id: t2", 1)[0], encoding="utf-8")
            first = _spawn_run(tasks, state_dir)
            try:
                self.assertTrue(
                    _wait_for(
                        lambda: _state(state_dir).get("current_task") == "t1"
                        and read_pid_file(state_dir / PID_FILENAME) is not None
                    ),
                    "first supervisor never started",
                )
                second = _run_cli(
                    ["run", "--tasks", str(tasks), "--state-dir", str(state_dir)],
                    state_dir,
                    timeout=10,
                )
                self.assertEqual(second.returncode, 5, second.stdout + second.stderr)
                self.assertIsNone(first.poll())
                kinds = [event.get("kind") for event in _ledger_events(state_dir)]
                self.assertIn("supervisor_duplicate_refused", kinds)
            finally:
                _kill_group(first)


@unittest.skipUnless(HAS_TEXTUAL, "textual is not installed")
class LiveTuiControlE2ETests(unittest.TestCase):
    def test_tui_cost_brake_against_live_run(self):
        from autopilot.cli.controls import OperatorControls
        from autopilot.tui import build_app

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            tasks = root / "tasks.yaml"
            _write_delay_tasks(tasks, root / "repo", delay=0.6)
            proc = _spawn_run(tasks, state_dir)
            try:
                self.assertTrue(
                    _wait_for(
                        lambda: _state(state_dir).get("current_task") == "t1"
                    ),
                    "live run never reached t1",
                )

                async def press_brake():
                    app = build_app(
                        state_dir,
                        refresh_s=0,
                        controller=OperatorControls(state_dir),
                    )
                    async with app.run_test(size=(120, 40)) as pilot:
                        await pilot.pause()
                        await pilot.press("b")
                        await pilot.pause()

                asyncio.run(press_brake())
                self.assertTrue((state_dir / "STOP").exists())
                state = _state(state_dir)
                self.assertEqual(state["status"], "cost_stopped")
                code = proc.wait(timeout=8)
                self.assertEqual(code, 3, proc.stdout.read() if proc.stdout else "")
            finally:
                _kill_group(proc)

    def test_tui_restart_stalled_against_live_run_state(self):
        from autopilot.cli.controls import OperatorControls
        from autopilot.tui import build_app

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            tasks = root / "tasks.yaml"
            _write_stall_tasks(tasks, root / "repo", delay=5.0)
            proc = _spawn_run(tasks, state_dir)
            try:
                code = proc.wait(timeout=8)
                self.assertEqual(code, 5, proc.stdout.read() if proc.stdout else "")
            finally:
                _kill_group(proc)
            self.assertEqual(_state(state_dir)["status"], "stalled")

            async def press_restart():
                app = build_app(
                    state_dir,
                    refresh_s=0,
                    controller=OperatorControls(state_dir),
                )
                async with app.run_test(size=(120, 40)) as pilot:
                    await pilot.pause()
                    await pilot.press("r")
                    await pilot.pause()

            asyncio.run(press_restart())
            state = _state(state_dir)
            self.assertEqual(state["tasks"][0]["state"], "ready")
            self.assertEqual(state["status"], "ready")
            kinds = [event.get("kind") for event in _ledger_events(state_dir)]
            self.assertIn("stall_restart", kinds)


if __name__ == "__main__":
    unittest.main()
