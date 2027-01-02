# SPDX-License-Identifier: Apache-2.0
"""R16 bughunt round 3: edge cases, regressions, concurrency, redaction.

Plan section: 4 (STOP/cost/recovery), 5 (module boundaries), 6 (secrets),
7 (supervision/health/alerting), 10 (operations/install), 11 (tests).
"""

from __future__ import annotations

import fcntl
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

_SRC = str(Path(__file__).resolve().parents[1])
if not sys.path or sys.path[0] != _SRC:
    sys.path.insert(0, _SRC)

from autopilot.cli.controls import apply_cost_brake, apply_restart_stalled, apply_stop
from autopilot.cli.main import main
from autopilot.core.errors import ConfigError, PolicyError
from autopilot.core.ledger import REDACTED, Ledger, redact, redact_text
from autopilot.core.models import Task, TaskState
from autopilot.core.policy import Policy
from autopilot.core.queue import Queue
from autopilot.core.registry import parse_registry_mapping
from autopilot.core.state import (
    StateStore,
    rebuild_state_from_ledger,
    sanitize_state,
    stall_status,
)
from autopilot.harness.adapter import (
    HarnessAdapter,
    HarnessEvent,
    HarnessResult,
    HarnessStatus,
)
from autopilot.harness.opencode import _resolve_placeholders
from autopilot.harness.redact import redact_text as harness_redact_text
from autopilot.providers.config import load_provider_registry
from autopilot.providers.placeholders import resolve_env_placeholders
from autopilot.providers.profiles import parse_profiles
from autopilot.providers.registry import ProviderRegistry
from autopilot.supervision.alerts import AlertManager
from autopilot.supervision.config import parse_supervision_config
from autopilot.supervision.health import (
    create_health_server,
    health_payload,
    resolve_health_bind,
    serve_health,
)
from autopilot.supervision.watchdog import WatchdogHooks, main as watchdog_main
from autopilot.supervisor import RunOutcome, Supervisor
from autopilot.supervisor.commit import commit_verified_work, pre_task_snapshot
from autopilot.tui import load_projection

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sample-tasks.yaml"


def _run_main(argv: list[str], state_dir: Path, extra_env: dict[str, str] | None = None):
    out = io.StringIO()
    err = io.StringIO()
    env = {
        "AUTOPILOT_HOME": str(state_dir),
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
    }
    if extra_env:
        env.update(extra_env)
    with mock.patch.dict(os.environ, env, clear=True):
        with redirect_stdout(out), redirect_stderr(err):
            code = main(argv)
    return code, out.getvalue(), err.getvalue()


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout


def _init_repo(root: Path, *, branch: str = "experimental") -> Path:
    repo = root / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", branch)
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.invalid")
    return repo


class LedgerRedactionR16Tests(unittest.TestCase):
    def _secrets(self) -> list[str]:
        return [
            "sk-proj-" + "abcdefghijklmnop",
            "ghp_" + "abcdefghijklmnopqrstuvwx",
            "github_pat_" + "11ABCDEFG0123456789_abcdefghijklmnop",
            "AKIA" + "IOSFODNN7EXAMPLE",
            "nvapi-" + "abcdefghijklmnopqrstuvwxyz0123456789",
            "hf_" + "abcdefghijklmnopqrstuvwxyz012345",
            "eyJhbGciOiJIUzI1NiJ9."
            + "eyJzdWIiOiIxMjM0NTY3ODkwIn0."
            + "abcdefghijklmnopqrstuvwxyz",
            "xoxb-" + "123456789012-abcdefghijklmnop",
            "AIza" + "SyA1234567890abcdefghijklmnopqrstuv",
            "-----BEGIN PRIVATE KEY-----\n"
            "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n"
            "-----END PRIVATE KEY-----",
            "https://user:" + "supersecret" + "@example.com/path",
            "OPENAI_API_KEY=" + "sk-" + "abcdefghijklmnop1234",
            "api-key=" + "topsecretvalue",
        ]

    def test_ledger_append_scrubs_adversarial_secret_shapes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.jsonl"
            ledger = Ledger(path)
            for secret in self._secrets():
                ledger.append(
                    "harness_event",
                    task_id="t1",
                    message=secret,
                    data={"nested": {"list": [secret]}},
                )
            event = ledger.append(
                "note",
                note="x" * 600,
                api_key="inline-secret",
                api_key_env="PROVIDER_KEY",
                **{"api-key": "hyphen-secret", "privateKey": "camel-secret"},
            )
            text = path.read_text(encoding="utf-8")
            for secret in self._secrets():
                marker = secret.split("\n", 1)[0]
                self.assertNotIn(marker, text)
                self.assertNotIn(secret, text)
            for leaked in ("inline-secret", "hyphen-secret", "camel-secret"):
                self.assertNotIn(leaked, text)
            self.assertIn(REDACTED, text)
            self.assertEqual(len(event["note"]), 600)
            self.assertEqual(event["api_key"], REDACTED)
            self.assertEqual(event["api_key_env"], "PROVIDER_KEY")
            self.assertEqual(event["api-key"], REDACTED)
            self.assertEqual(event["privateKey"], REDACTED)

    def test_redact_text_and_harness_redaction_cover_extended_shapes(self):
        for secret in self._secrets():
            with self.subTest(secret=secret[:16]):
                self.assertNotIn(secret.split("\n", 1)[0], redact_text(secret))
                self.assertNotIn(
                    secret.split("\n", 1)[0], harness_redact_text(secret)
                )
        self.assertEqual(redact({"x-api-key": "v"})["x-api-key"], REDACTED)
        self.assertEqual(redact({"api_key_env": "NAME"})["api_key_env"], "NAME")
        self.assertEqual(redact({"input_tokens": 5})["input_tokens"], 5)


class ConfigR16Tests(unittest.TestCase):
    def test_supervision_tui_accessibility_keys_and_host_validation(self):
        config = parse_supervision_config(
            {
                "version": 1,
                "tui": {"banner": True, "high_contrast": True, "ascii": True},
            }
        )
        self.assertTrue(config.tui.high_contrast)
        self.assertTrue(config.tui.ascii)
        self.assertEqual(config.tui.to_dict()["ascii"], True)
        for host in ("bad host", "http://127.0.0.1", "127.0.0.1\nevil", "a/b"):
            with self.subTest(host=host):
                with self.assertRaises(ConfigError):
                    parse_supervision_config({"version": 1, "health": {"host": host}})
        self.assertEqual(
            parse_supervision_config(
                {"version": 1, "health": {"host": "::1", "port": 18765}}
            ).health.host,
            "::1",
        )
        with self.assertRaises(ConfigError):
            resolve_health_bind(env={"AUTOPILOT_HEALTH_HOST": "bad host"})
        with self.assertRaises(ConfigError):
            resolve_health_bind(env={"AUTOPILOT_HEALTH_HOST": "127.0.0.1"}, port=True)

    def test_placeholders_fail_closed_on_malformed_and_whitespace(self):
        for text in ("x {env:123} y", "x {env:} y", "x {env:FOO y"):
            with self.subTest(text=text):
                with self.assertRaises(ConfigError):
                    resolve_env_placeholders(text, {})
                with self.assertRaises(ConfigError):
                    _resolve_placeholders(text, {}, context="harness")
        with self.assertRaises(ConfigError):
            resolve_env_placeholders("x {env:FOO} y", {"FOO": "   "})
        with self.assertRaises(ConfigError):
            parse_supervision_config(
                {"version": 1, "alerts": {"log_file": "{env:UNCLOSED"}},
                env={},
            )
        self.assertEqual(
            resolve_env_placeholders("a {env:FOO} b {env:FOO}", {"FOO": "v"}),
            "a v b v",
        )

    def test_profiles_reject_bad_scoped_source_and_notes(self):
        base = {"model": "provider-a/model-a", "source": "user report"}
        with self.assertRaises(ConfigError):
            parse_profiles(
                {
                    "profiles": {
                        "p": {
                            **base,
                            "scoped": "false",
                            "chat_template_kwargs": {"x": 1},
                        }
                    }
                }
            )
        with self.assertRaises(ConfigError):
            parse_profiles({"profiles": {"p": {"model": "m", "source": 123}}})
        with self.assertRaises(ConfigError):
            parse_profiles(
                {"profiles": {"p": {**base, "notes": 5}}}
            )
        parsed = parse_profiles(
            {"profiles": {"p": {**base, "variant": "thinking"}}}
        )
        self.assertTrue(parsed["p"].scoped)

    def test_provider_config_rejects_root_and_variant_secret_keys(self):
        with self.assertRaises(ConfigError):
            ProviderRegistry.from_config(
                {"providers": [], "api_key": "secret-value"}
            )
        for key in ("api-key", "privateKey", "private-key", "access_key"):
            with self.subTest(key=key):
                with self.assertRaises(ConfigError):
                    ProviderRegistry.from_config(
                        {"providers": [{"name": "provider-a", key: "secret"}]}
                    )
        registry = ProviderRegistry.from_config(
            {"providers": [{"name": "provider-a", "api_key_env": "PROVIDER_A_KEY"}]}
        )
        self.assertEqual(registry.get("provider-a").api_key_env, "PROVIDER_A_KEY")

    def test_registry_rejects_nonfinite_endless_sleep_and_bad_stall_policy(self):
        for value in (float("nan"), float("inf"), -1):
            with self.subTest(value=value):
                with self.assertRaises(ConfigError):
                    parse_registry_mapping(
                        {
                            "version": 2,
                            "endless": {"enabled": False, "sleep_seconds": value},
                            "tasks": [],
                        }
                    )
        with self.assertRaises(ConfigError):
            parse_registry_mapping(
                {
                    "version": 2,
                    "defaults": {"stall_policy": "bogus"},
                    "tasks": [{"id": "a"}],
                }
            )
        with self.assertRaises(ConfigError):
            parse_registry_mapping(
                {
                    "version": 2,
                    "tasks": [{"id": "a", "stall_action": "bogus"}],
                }
            )
        with self.assertRaises(PolicyError):
            Policy.from_env({"AUTOPILOT_STALL_POLICY": "bogus"})
        parsed = parse_registry_mapping(
            {
                "version": 2,
                "defaults": {"stall_policy": "wait"},
                "tasks": [{"id": "a"}],
            }
        )
        self.assertEqual(parsed.tasks[0].stall_policy, "wait")


class StateRecoveryR16Tests(unittest.TestCase):
    def test_sanitize_partial_state_clears_running_and_handles_infinity(self):
        cleaned, report = sanitize_state({"running": True, "status": "running"})
        self.assertFalse(cleaned["running"])
        self.assertIn("running_flag_cleared", report.issues)

        cleaned, report = sanitize_state(
            {
                "tasks": [
                    {"id": "a", "state": "ready", "attempts": float("inf")},
                    {
                        "id": "b",
                        "state": "running",
                        "lease_expires_at": float("nan"),
                    },
                ]
            },
            lease_ttl_s=10.0,
            now=100.0,
        )
        by_id = {task["id"]: task for task in cleaned["tasks"]}
        self.assertEqual(by_id["a"]["attempts"], 0)
        self.assertIn("invalid_attempts:a", report.issues)
        self.assertEqual(by_id["b"]["state"], "ready")
        self.assertIn("stale_lease:b", report.issues)

    def test_load_infinity_attempts_does_not_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(Path(tmp))
            store.ensure_dir()
            store.state_path.write_text(
                '{"tasks":[{"id":"a","state":"ready","attempts":Infinity}]}',
                encoding="utf-8",
            )
            loaded = store.load()
            self.assertEqual(loaded["tasks"][0]["attempts"], 0)

    def test_rebuild_quarantines_corrupt_state_and_survives_infinity_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            store = StateStore(state_dir)
            store.state_path.write_text("{corrupt", encoding="utf-8")
            Ledger(store.ledger_path).append("completed", task_id="t1")
            rebuilt = store.rebuild_from_ledger()
            self.assertEqual(rebuilt["tasks"][0]["state"], "done")
            self.assertIsNotNone(store.recovered_from)
            self.assertTrue(store.recovered_from.exists())
            self.assertEqual(
                store.recovered_from.read_text(encoding="utf-8"), "{corrupt"
            )
            state = rebuild_state_from_ledger(
                [{"kind": "start", "task_id": "t1", "attempt": float("inf")}]
            )
            self.assertEqual(state["tasks"][0]["attempts"], 0)

    def test_wait_stall_projection_clears_after_completion(self):
        events = [
            {"kind": "stall_detected", "task_id": "t1", "policy": "wait"},
            {"kind": "stall_action", "task_id": "t1", "policy": "wait"},
            {"kind": "stall_wait", "task_id": "t1", "empty_windows": 1},
            {"kind": "completed", "task_id": "t1"},
        ]
        state = {"tasks": [{"id": "t1", "state": "done"}]}
        stall = stall_status(state, events)
        self.assertFalse(stall["detected"])
        self.assertIsNone(stall["task_id"])
        # Endless stall still active while no resolving event follows.
        active = stall_status(
            {"tasks": [{"id": "t1", "state": "running"}]},
            [{"kind": "stall_detected", "task_id": "t1", "policy": "wait"}],
        )
        self.assertTrue(active["detected"])

    def test_restart_stalled_refuses_completed_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save(
                {
                    "status": "stalled",
                    "stop_reason": "stall:t1",
                    "tasks": [{"id": "t1", "state": "done"}],
                }
            )
            Ledger(state_dir / "ledger.jsonl").append(
                "stall_detected", task_id="t1", policy="end_run"
            )
            result = apply_restart_stalled(state_dir, "retry")
            self.assertFalse(result.ok)
            self.assertIn("not stalled", result.message)
            state = json.loads(
                (state_dir / "state.json").read_text(encoding="utf-8")
            )
            self.assertEqual(state["tasks"][0]["state"], "done")


class _TickHarness(HarnessAdapter):
    name = "tick"

    def __init__(self, complete_after: int) -> None:
        self.complete_after = complete_after
        self.calls = 0
        self._status = HarnessStatus.IDLE
        self._events: list[HarnessEvent] = []

    def start(self, task, workspace):
        self._status = HarnessStatus.RUNNING
        self._events.append(HarnessEvent(kind="started", message="started"))

    def poll_events(self):
        events, self._events = self._events, []
        return events

    def status(self):
        if self._status is HarnessStatus.RUNNING:
            self.calls += 1
            if self.calls >= self.complete_after:
                self._status = HarnessStatus.COMPLETED
        return self._status

    def cost(self):
        return None

    def diff(self):
        return ()

    def result(self):
        return HarnessResult(
            completed=self._status is HarnessStatus.COMPLETED,
            exit_code=0 if self._status is HarnessStatus.COMPLETED else None,
        )

    def cancel(self):
        if self._status is HarnessStatus.RUNNING:
            self._status = HarnessStatus.CANCELLED


class SupervisorRegressionR16Tests(unittest.TestCase):
    def test_wait_stall_completion_clears_projection_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            task = Task(
                id="t1",
                repo=str(repo),
                model="provider-a/model-a",
                commit_required=False,
                verify=False,
                stall_seconds=0.02,
                stall_policy="wait",
            )
            state_dir = root / "state"
            store = StateStore(state_dir)
            ledger = Ledger(store.ledger_path)
            queue = Queue([task], ledger=ledger)
            harness = _TickHarness(complete_after=6)
            supervisor = Supervisor(
                queue,
                store,
                ledger,
                Policy(state_dir=state_dir),
                harness_factory=lambda _task: harness,
                poll_interval_s=0.01,
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.COMPLETED)
            state = store.read_state()
            self.assertFalse(stall_status(state, ledger.read_all())["detected"])

    def test_stop_during_verify_finishes_active_task_then_stops(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            state_dir = root / "state"
            stop_path = state_dir / "STOP"
            verify = (
                f"{sys.executable} -c "
                f"\"import pathlib; pathlib.Path({str(stop_path)!r})"
                f".write_text('verify-stop')\""
            )
            tasks = [
                Task(
                    id="t1",
                    repo=str(repo),
                    model="provider-a/model-a",
                    commit_required=False,
                    verify_commands=(verify,),
                ),
                Task(
                    id="t2",
                    repo=str(repo),
                    model="provider-a/model-a",
                    commit_required=False,
                ),
            ]
            store = StateStore(state_dir)
            ledger = Ledger(store.ledger_path)
            queue = Queue(tasks, ledger=ledger)
            supervisor = Supervisor(
                queue,
                store,
                ledger,
                Policy(state_dir=state_dir),
                harness_factory=lambda _task: _TickHarness(1),
                poll_interval_s=0.01,
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.STOPPED)
            self.assertEqual(report.stop_reason, "verify-stop")
            self.assertEqual(queue.get("t1").state, TaskState.DONE)
            self.assertEqual(queue.get("t2").state, TaskState.STOPPED)
            state = store.read_state()
            self.assertEqual(state["status"], "stopped")
            self.assertEqual(state["stop_reason"], "verify-stop")


class CliEdgeR16Tests(unittest.TestCase):
    def test_negative_max_tasks_is_config_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            code, out, err = _run_main(
                [
                    "run",
                    "--dry-run",
                    "--tasks",
                    str(FIXTURE),
                    "--state-dir",
                    str(state_dir),
                    "--max-tasks",
                    "-1",
                ],
                state_dir,
            )
            self.assertEqual(code, 2)
            self.assertIn("--max-tasks", err)
            self.assertFalse(state_dir.exists())

    def test_state_dir_path_is_file_returns_clean_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            blocker = root / "not-a-dir"
            blocker.write_text("x", encoding="utf-8")
            code, _out, err = _run_main(
                [
                    "run",
                    "--tasks",
                    str(FIXTURE),
                    "--state-dir",
                    str(blocker),
                ],
                blocker,
            )
            self.assertEqual(code, 5)
            self.assertNotIn("Traceback", err)
            code, _out, err = _run_main(
                ["stop", "--state-dir", str(blocker)], blocker
            )
            self.assertEqual(code, 5)
            self.assertNotIn("Traceback", err)

    def test_controls_quarantine_corrupt_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for action in ("stop", "cost-brake"):
                state_dir = root / action
                state_dir.mkdir()
                (state_dir / "state.json").write_text(
                    "{corrupt", encoding="utf-8"
                )
                code, out, err = _run_main(
                    [action, "--state-dir", str(state_dir)], state_dir
                )
                self.assertEqual(code, 0, err)
                self.assertTrue((state_dir / "state.json.corrupt").exists())
                self.assertEqual(
                    (state_dir / "state.json.corrupt").read_text(
                        encoding="utf-8"
                    ),
                    "{corrupt",
                )
                state = json.loads(
                    (state_dir / "state.json").read_text(encoding="utf-8")
                )
                self.assertFalse(state["running"])
                self.assertTrue((state_dir / "STOP").exists())
                kinds = [
                    event["kind"]
                    for event in Ledger(state_dir / "ledger.jsonl").read_all()
                ]
                self.assertIn("state_recovered", kinds)

    def test_check_empty_only_and_missing_root_are_config_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            code, _out, err = _run_main(
                ["check", "--only", ","], state_dir
            )
            self.assertEqual(code, 2)
            self.assertIn("no gate steps", err)
            code, _out, err = _run_main(
                [
                    "check",
                    "--only",
                    "import",
                    "--root",
                    str(Path(tmp) / "missing-root"),
                ],
                state_dir,
            )
            self.assertEqual(code, 2)
            self.assertIn("not a directory", err)

    def test_health_serve_reports_bind_error_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            holder = socket.socket()
            holder.bind(("127.0.0.1", 0))
            holder.listen(1)
            port = holder.getsockname()[1]
            try:
                with self.assertRaises(ConfigError):
                    serve_health(
                        state_dir,
                        host="127.0.0.1",
                        port=port,
                        env={},
                    )
                code, _out, err = _run_main(
                    [
                        "health",
                        "--serve",
                        "--state-dir",
                        str(state_dir),
                        "--host",
                        "127.0.0.1",
                        "--port",
                        str(port),
                    ],
                    state_dir,
                )
                self.assertEqual(code, 2)
                self.assertIn("cannot bind health endpoint", err)
                self.assertNotIn("Traceback", err)
            finally:
                holder.close()


class HealthR16Tests(unittest.TestCase):
    def test_corrupt_state_is_degraded(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            (state_dir / "state.json").write_text("{bad", encoding="utf-8")
            payload = health_payload(state_dir)
            self.assertEqual(payload["status"], "degraded")
            self.assertFalse(payload["ready"])
            self.assertIn("state_unreadable", payload["issues"])

    def test_endpoint_handles_bad_methods_queries_and_concurrency(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save({"status": "idle", "tasks": []})
            server = create_health_server(state_dir, host="127.0.0.1", port=0)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                host, port = server.server_address[:2]
                base = f"http://{host}:{port}"
                with urllib.request.urlopen(
                    f"{base}/health?probe=1", timeout=3
                ) as response:
                    self.assertEqual(response.status, 200)
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(f"{base}/missing", timeout=3)
                try:
                    self.assertEqual(ctx.exception.code, 404)
                    self.assertEqual(
                        json.loads(ctx.exception.read().decode())["error"],
                        "not_found",
                    )
                finally:
                    ctx.exception.close()
                request = urllib.request.Request(
                    f"{base}/health", data=b"{}", method="POST"
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(request, timeout=3)
                try:
                    self.assertEqual(ctx.exception.code, 405)
                    self.assertEqual(
                        json.loads(ctx.exception.read().decode())["error"],
                        "method_not_allowed",
                    )
                finally:
                    ctx.exception.close()
                results: list[int] = []
                errors: list[Exception] = []

                def fetch() -> None:
                    try:
                        with urllib.request.urlopen(
                            f"{base}/health", timeout=3
                        ) as response:
                            results.append(response.status)
                    except Exception as exc:  # pragma: no cover
                        errors.append(exc)

                workers = [threading.Thread(target=fetch) for _ in range(8)]
                for worker in workers:
                    worker.start()
                for worker in workers:
                    worker.join(timeout=5)
                self.assertEqual(errors, [])
                self.assertEqual(results, [200] * 8)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)


class AlertsR16Tests(unittest.TestCase):
    def test_rate_limit_window_boundary_and_malformed_timestamp(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = AlertManager(
                Path(tmp), max_per_minute=1, env={}
            )
            first = manager.emit(
                "stall", "one", ts="2026-01-01T00:00:00+00:00"
            )
            self.assertTrue(first.delivered)
            at_59 = manager.emit(
                "stall", "two", ts="2026-01-01T00:00:59+00:00"
            )
            self.assertTrue(at_59.rate_limited)
            at_60 = manager.emit(
                "stall", "three", ts="2026-01-01T00:01:00+00:00"
            )
            self.assertTrue(at_60.delivered)

            bad_dir = Path(tmp) / "bad-ts"
            limited = AlertManager(bad_dir, max_per_minute=1, env={})
            self.assertTrue(limited.emit("stall", "a", ts="not-a-time").delivered)
            self.assertTrue(
                limited.emit("stall", "b", ts="not-a-time").rate_limited
            )

    def test_concurrent_emits_dedupe_atomically(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            manager = AlertManager(state_dir, env={})
            ts = "2026-01-01T00:00:00+00:00"
            barrier = threading.Barrier(2)
            results = []

            def worker() -> None:
                barrier.wait(timeout=5)
                results.append(manager.emit("stall", "same", ts=ts))

            threads = [threading.Thread(target=worker) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=5)
            self.assertEqual(sum(1 for item in results if item.delivered), 1)
            self.assertEqual(sum(1 for item in results if item.deduped), 1)
            lines = [
                line
                for line in (state_dir / "alerts.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
                if line.strip()
            ]
            self.assertEqual(len(lines), 1)
            state = json.loads(
                (state_dir / "alerts-state.json").read_text(encoding="utf-8")
            )
            self.assertEqual(state["duplicates"], 1)

    def test_file_delivery_failure_is_visible(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            blocked = state_dir / "alerts.jsonl"
            blocked.mkdir()
            manager = AlertManager(state_dir, env={})
            delivery = manager.emit(
                "crash", "boom", ts="2026-01-01T00:00:00+00:00"
            )
            self.assertFalse(delivery.delivered)
            self.assertTrue(
                any(err.startswith("file:") for err in delivery.errors)
            )
            state = json.loads(
                (state_dir / "alerts-state.json").read_text(encoding="utf-8")
            )
            self.assertEqual(state["delivery_failures"][-1]["event"], "crash")


class WatchdogR16Tests(unittest.TestCase):
    def test_fix_is_skipped_when_parallel_watchdog_holds_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save(
                {
                    "status": "running",
                    "running": True,
                    "tasks": [{"id": "t1", "state": "running"}],
                }
            )
            handle = (state_dir / "watchdog.lock").open("a+", encoding="utf-8")
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                hooks = WatchdogHooks(
                    state_dir, env={}, log_file=state_dir / "wd.log"
                )
                report = hooks.fix()
                self.assertEqual(report.action, "none")
                self.assertIn("another watchdog fix is running", report.detail)
                self.assertIn("watchdog_busy", report.issues)
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                handle.close()

    def test_bad_supervision_config_and_negative_iterations_exit_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad = root / "bad.json"
            bad.write_text("{bad", encoding="utf-8")
            out = io.StringIO()
            err = io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = watchdog_main(
                    [
                        "--check",
                        "--state-dir",
                        str(root / "state"),
                        "--supervision-config",
                        str(bad),
                    ]
                )
            self.assertEqual(code, 2)
            self.assertIn("configuration error", err.getvalue())
            err = io.StringIO()
            with redirect_stderr(err):
                code = watchdog_main(
                    [
                        "--loop",
                        "--iterations",
                        "-1",
                        "--state-dir",
                        str(root / "state"),
                    ]
                )
            self.assertEqual(code, 2)
            self.assertIn("--iterations", err.getvalue())

    def test_fix_noop_when_supervisor_alive(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save(
                {
                    "status": "running",
                    "running": True,
                    "tasks": [{"id": "t1", "state": "running"}],
                }
            )
            from autopilot.core.process import PID_FILENAME, write_pid_file

            write_pid_file(
                state_dir / PID_FILENAME,
                {
                    "pid": os.getpid(),
                    "pgid": os.getpgrp(),
                },
            )
            hooks = WatchdogHooks(
                state_dir, env={}, log_file=state_dir / "wd.log"
            )
            report = hooks.fix()
            self.assertEqual(report.action, "none")
            self.assertEqual(report.detail, "supervisor already running")


class InstallUninstallR16Tests(unittest.TestCase):
    def test_install_missing_python_and_non_venv_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = dict(os.environ)
            env["PYTHON"] = str(root / "missing-python")
            env["AUTOPILOT_VENV"] = str(root / "venv")
            env["AUTOPILOT_HOME"] = str(root / "home")
            result = subprocess.run(
                ["bash", str(REPO_ROOT / "src" / "install.sh")],
                cwd=str(REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            self.assertEqual(result.returncode, 2)
            self.assertIn("python3 is required", result.stderr)

            fake = root / "not-a-venv"
            (fake / "bin").mkdir(parents=True)
            (fake / "bin" / "python").write_text(
                "#!/bin/sh\nexit 0\n", encoding="utf-8"
            )
            (fake / "bin" / "python").chmod(0o755)
            env["PYTHON"] = sys.executable
            env["AUTOPILOT_VENV"] = str(fake)
            result = subprocess.run(
                ["bash", str(REPO_ROOT / "src" / "install.sh")],
                cwd=str(REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            self.assertEqual(result.returncode, 2)
            self.assertIn("non-virtualenv", result.stderr)

    def test_install_reuses_existing_venv_and_preserves_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            venv = root / "venv"
            (venv / "bin").mkdir(parents=True)
            (venv / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
            fake_python = venv / "bin" / "python"
            fake_python.write_text(
                "#!/usr/bin/env bash\n"
                "if [[ \"$1\" == \"-m\" && \"$2\" == \"pip\" && \"$3\" == \"--version\" ]]; then\n"
                "  echo 'pip 99.0'\n"
                "  exit 0\n"
                "fi\n"
                "if [[ \"$1\" == \"-m\" && \"$2\" == \"pip\" ]]; then\n"
                "  exit 0\n"
                "fi\n"
                "exit 0\n",
                encoding="utf-8",
            )
            fake_python.chmod(0o755)
            fake_cli = venv / "bin" / "autopilot"
            fake_cli.write_text(
                "#!/usr/bin/env bash\n"
                f"export PYTHONPATH={str(REPO_ROOT / 'src')!r}\n"
                f"exec {str(sys.executable)!r} -m autopilot.cli.main \"$@\"\n",
                encoding="utf-8",
            )
            fake_cli.chmod(0o755)
            state_dir = root / "state"
            state_dir.mkdir()
            (state_dir / "state.json").write_text(
                '{"status":"idle"}\n', encoding="utf-8"
            )
            (state_dir / "STOP").write_text("keep\n", encoding="utf-8")
            env = dict(os.environ)
            env["PYTHON"] = sys.executable
            env["AUTOPILOT_VENV"] = str(venv)
            env["AUTOPILOT_HOME"] = str(state_dir)
            env["HOME"] = str(root / "userhome")
            result = subprocess.run(
                ["bash", str(REPO_ROOT / "src" / "install.sh")],
                cwd=str(REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("using existing virtualenv", result.stdout)
            self.assertIn("post-install check ok", result.stdout)
            self.assertTrue((state_dir / "logs").is_dir())
            self.assertEqual(
                (state_dir / "state.json").read_text(encoding="utf-8"),
                '{"status":"idle"}\n',
            )
            self.assertEqual(
                (state_dir / "STOP").read_text(encoding="utf-8"), "keep\n"
            )

    def test_uninstall_refuses_root_home_and_ancestor_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            (repo / "src").mkdir(parents=True)
            script = repo / "src" / "uninstall.sh"
            script.write_text(
                (REPO_ROOT / "src" / "uninstall.sh").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            units = root / "units"
            units.mkdir()
            sentinel = root / "keep.txt"
            sentinel.write_text("safe", encoding="utf-8")
            userhome = root / "userhome"
            userhome.mkdir()
            home_sentinel = userhome / "keep.txt"
            home_sentinel.write_text("safe", encoding="utf-8")
            env = dict(os.environ)
            env["HOME"] = str(userhome)
            for target in (str(root), str(userhome), "/"):
                with self.subTest(target=target):
                    result = subprocess.run(
                        [
                            "bash",
                            str(script),
                            "--dry-run",
                            "--venv",
                            target,
                            "--unit-dir",
                            str(units),
                        ],
                        cwd=str(repo),
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=15,
                        check=False,
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("refusing dangerous", result.stderr)
            self.assertTrue(sentinel.exists())
            self.assertTrue(home_sentinel.exists())


class TuiConfigR16Tests(unittest.TestCase):
    def test_tui_projection_reads_high_contrast_and_ascii_from_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            (state_dir / "supervision.json").write_text(
                json.dumps(
                    {
                        "version": 1,
                        "tui": {
                            "banner": True,
                            "high_contrast": True,
                            "ascii": True,
                        },
                    }
                ),
                encoding="utf-8",
            )
            config = parse_supervision_config(
                json.loads(
                    (state_dir / "supervision.json").read_text(encoding="utf-8")
                )
            )
            self.assertTrue(config.tui.high_contrast)
            projection = load_projection(state_dir, env={})
            self.assertTrue(projection.banner_enabled)
            self.assertTrue(projection.high_contrast)
            self.assertTrue(projection.ascii_mode)


class HarnessCommitLeftoversTests(unittest.TestCase):
    def test_commits_task_deliverables_left_after_harness_commit(self):
        # Regression: any HEAD move was treated as a complete task commit, so
        # an agent that ran `git commit -am` and left a new deliverable
        # untracked had that deliverable dropped and the task reported done.
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp))
            _git(repo, "commit", "--allow-empty", "-q", "-m", "base")
            head_before = _git(repo, "rev-parse", "HEAD").strip()
            (repo / "keep.txt").write_text("preexisting untracked\n", encoding="utf-8")
            snapshot = pre_task_snapshot(repo)

            (repo / "tracked.txt").write_text("harness tracked\n", encoding="utf-8")
            _git(repo, "add", "tracked.txt")
            _git(repo, "commit", "-q", "-m", "agent partial commit")
            harness_head = _git(repo, "rev-parse", "HEAD").strip()
            (repo / "delivery.txt").write_text("task deliverable\n", encoding="utf-8")

            result = commit_verified_work(
                Task(id="t1", commit_required=True),
                repo,
                base_head=head_before,
                pre_snapshot=snapshot,
            )
            self.assertTrue(result.commit_present, result.reason)
            self.assertTrue(result.created)
            self.assertEqual(result.reason, "committed")
            self.assertEqual(_git(repo, "rev-parse", "HEAD~1").strip(), harness_head)
            tracked = _git(repo, "ls-tree", "-r", "--name-only", "HEAD").split()
            self.assertIn("delivery.txt", tracked)
            self.assertIn("tracked.txt", tracked)
            self.assertNotIn("keep.txt", tracked)
            self.assertTrue((repo / "keep.txt").exists())
            self.assertEqual(_git(repo, "show", "HEAD:delivery.txt"), "task deliverable\n")

    def test_clean_harness_commit_still_reports_harness_commit_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp))
            _git(repo, "commit", "--allow-empty", "-q", "-m", "base")
            head_before = _git(repo, "rev-parse", "HEAD").strip()
            snapshot = pre_task_snapshot(repo)
            (repo / "tracked.txt").write_text("harness tracked\n", encoding="utf-8")
            _git(repo, "add", "tracked.txt")
            _git(repo, "commit", "-q", "-m", "agent commit")

            result = commit_verified_work(
                Task(id="t1", commit_required=True),
                repo,
                base_head=head_before,
                pre_snapshot=snapshot,
            )
            self.assertTrue(result.commit_present)
            self.assertFalse(result.created)
            self.assertEqual(result.reason, "harness_commit_detected")


class PreexistingStagedRenameModeTests(unittest.TestCase):
    def test_commits_mode_change_on_preexisting_staged_rename_destination(self):
        # Regression: the rename status hides a mode-only change on the
        # destination once it is staged, so the task's chmod looked like no
        # task-owned change and the executable bit never reached HEAD.  The
        # index-vs-HEAD mode delta must be part of the fingerprint baseline.
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp))
            (repo / "old.txt").write_text("old\n", encoding="utf-8")
            _git(repo, "add", "old.txt")
            _git(repo, "commit", "-q", "-m", "base")
            _git(repo, "mv", "old.txt", "new.txt")
            head_before = _git(repo, "rev-parse", "HEAD").strip()
            snapshot = pre_task_snapshot(repo)

            (repo / "new.txt").write_text("old\n", encoding="utf-8")
            os.chmod(repo / "new.txt", 0o755)
            _git(repo, "add", "new.txt")

            result = commit_verified_work(
                Task(id="t1", commit_required=True),
                repo,
                base_head=head_before,
                pre_snapshot=snapshot,
            )
            self.assertTrue(result.commit_present, result.reason)
            self.assertTrue(result.created)
            self.assertEqual(result.reason, "committed")
            self.assertEqual(
                _git(repo, "ls-tree", "HEAD", "new.txt").split()[0],
                "100755",
            )
            self.assertNotIn(
                "old.txt",
                _git(repo, "ls-tree", "-r", "--name-only", "HEAD").split(),
            )
            self.assertEqual(_git(repo, "status", "--porcelain"), "")


if __name__ == "__main__":
    unittest.main()
