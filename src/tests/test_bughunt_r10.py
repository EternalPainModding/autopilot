# SPDX-License-Identifier: Apache-2.0
"""Regression tests for R10 bughunt round 1 (core, supervision, TUI parity)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_SRC = str(Path(__file__).resolve().parents[1])
if not sys.path or sys.path[0] != _SRC:
    sys.path.insert(0, _SRC)

from autopilot.cli.controls import OperatorControls, apply_stop
from autopilot.cli.headless_summary import summarize_state_dir
from autopilot.cli.registry import load_registry, parse_registry
from autopilot.core.errors import ConfigError, PolicyError
from autopilot.core.ledger import Ledger, cost_summary
from autopilot.core.models import (
    DEFAULT_VERIFY_TIMEOUT_SECONDS,
    Task,
    TaskState,
)
from autopilot.core.policy import Policy
from autopilot.core.queue import Queue
from autopilot.core.registry import parse_registry_mapping
from autopilot.core.state import (
    StateStore,
    health_snapshot,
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
from autopilot.harness.opencode import OpenCodeHarness
from autopilot.providers.config import load_provider_registry
from autopilot.providers.profiles import load_profiles
from autopilot.providers.registry import ProviderRegistry
from autopilot.supervision.alerts import AlertManager
from autopilot.supervision.config import (
    load_supervision_config,
    parse_supervision_config,
)
from autopilot.supervision.watchdog import WatchdogHooks
from autopilot.supervisor import RunOutcome, Supervisor
from autopilot.supervisor.runner import _verify_budget_seconds
from autopilot.supervisor.commit import commit_verified_work
from autopilot.supervisor.endless import resolve_round_spec
from autopilot.tui import View, item_count, load_projection, render_detail, render_view
from autopilot.tui.config import load_tui_config


class _StaticHarness(HarnessAdapter):
    name = "static"

    def __init__(self, result: HarnessResult) -> None:
        self._result = result
        self._status = HarnessStatus.IDLE
        self._events: list[HarnessEvent] = []

    def start(self, task, workspace):
        self._status = (
            HarnessStatus.COMPLETED
            if self._result.completed
            else HarnessStatus.FAILED
        )
        self._events.append(HarnessEvent(kind="started", message="started"))

    def estimate_cost(self, task, model=None):
        return 0.0

    def poll_events(self):
        events, self._events = self._events, []
        return events

    def status(self):
        return self._status

    def cost(self):
        return self._result.cost_usd

    def diff(self):
        return self._result.changed_files

    def result(self):
        return self._result

    def cancel(self):
        self._status = HarnessStatus.CANCELLED


def _make_supervisor(
    tmp: Path,
    tasks: list[Task],
    *,
    factory,
    policy: Policy | None = None,
    registry=None,
    max_tasks: int | None = None,
):
    repo = tmp / "repo"
    repo.mkdir(exist_ok=True)
    for task in tasks:
        if task.repo is None:
            task.repo = str(repo)
        if task.verify is None and not task.verify_commands:
            task.verify = False
    state_dir = tmp / "state"
    store = StateStore(state_dir)
    ledger = Ledger(store.ledger_path)
    queue = Queue(tasks, ledger=ledger)
    supervisor = Supervisor(
        queue,
        store,
        ledger,
        policy or Policy(state_dir=state_dir),
        registry=registry,
        harness_factory=factory,
        poll_interval_s=0.01,
        max_tasks=max_tasks,
    )
    return supervisor, queue, store, ledger


class CoreBughuntTests(unittest.TestCase):
    def test_queue_retry_clears_last_error_like_ledger_rebuild(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Ledger(Path(tmp) / "ledger.jsonl")
            queue = Queue([Task(id="t1", retries=1)], ledger=ledger)
            queue.refresh_ready()
            queue.claim("t1")
            queue.start("t1")
            task = queue.fail("t1", "boom")
            self.assertEqual(task.state, TaskState.READY)
            self.assertIsNone(task.last_error)

    def test_queue_dependency_cycle_blocks_instead_of_hanging_pending(self):
        queue = Queue(
            [Task(id="a", deps=("b",)), Task(id="b", deps=("a",))]
        )
        queue.refresh_ready()
        for task_id in ("a", "b"):
            task = queue.get(task_id)
            self.assertEqual(task.state, TaskState.BLOCKED)
            self.assertIn("dependency_cycle", task.last_error or "")

    def test_registry_cycles_and_invalid_types_are_config_errors(self):
        with self.assertRaises(ConfigError):
            parse_registry(
                {
                    "tasks": [
                        {"id": "a", "deps": ["b"]},
                        {"id": "b", "deps": ["a"]},
                    ]
                }
            )
        with self.assertRaises(ConfigError):
            parse_registry({"defaults": {"retries": "bad"}, "tasks": []})
        with self.assertRaises(ConfigError):
            parse_registry({"defaults": {"retries": 1.5}, "tasks": []})
        with self.assertRaises(ConfigError):
            parse_registry({"version": 2.5, "tasks": []})
        with self.assertRaises(ConfigError):
            parse_registry(
                {"defaults": {"stall_seconds": float("nan")}, "tasks": []}
            )
        registry = parse_registry(
            {
                "defaults": {"commit_required": "false"},
                "tasks": [
                    {"id": "a", "commit_required": "false", "deps": [None]}
                ],
            }
        )
        self.assertFalse(registry.defaults.commit_required)
        task = registry.get("a")
        self.assertFalse(task.commit_required)
        self.assertEqual(task.deps, ())

    def test_sanitize_state_clears_stale_current_task(self):
        state, report = sanitize_state(
            {
                "current_task": "t1",
                "running": True,
                "tasks": [
                    {
                        "id": "t1",
                        "state": "running",
                        "lease_expires_at": 1.0,
                    }
                ],
            },
            lease_ttl_s=10.0,
            now=100.0,
        )
        self.assertIsNone(state["current_task"])
        self.assertEqual(state["tasks"][0]["state"], "ready")
        self.assertIn("current_task_cleared", report.issues)
        self.assertEqual(health_snapshot(state)["status"], "idle")

    def test_rebuild_state_handles_corrupt_attempts(self):
        state = rebuild_state_from_ledger(
            [{"kind": "start", "task_id": "t1", "attempt": 2}],
            base_state={"tasks": [{"id": "t1", "attempts": "bad"}]},
        )
        self.assertEqual(state["tasks"][0]["attempts"], 2)

    def test_stall_status_ignores_install_word_in_last_error(self):
        stall = stall_status(
            {
                "tasks": [
                    {
                        "id": "t1",
                        "state": "failed",
                        "last_error": "harness_failed:install failed",
                    }
                ]
            },
            [],
        )
        self.assertFalse(stall["detected"])

    def test_cost_summary_handles_malformed_amounts(self):
        summary = cost_summary(
            [
                {
                    "kind": "cost",
                    "amount_usd": "not-a-number",
                    "cost_kind": "reported",
                },
                {"kind": "cost", "amount_usd": None, "cost_kind": "reported"},
                {"kind": "cost", "amount_usd": 0.2, "cost_kind": "estimate"},
                {
                    "kind": "cost",
                    "amount_usd": float("nan"),
                    "cost_kind": "reported",
                },
            ]
        )
        self.assertEqual(summary["unknown_count"], 3)
        self.assertEqual(summary["estimated_usd"], 0.2)
        self.assertEqual(summary["reported_usd"], 0.0)

    def test_policy_rejects_nonfinite_cost_and_missing_branch(self):
        with self.assertRaises(PolicyError):
            Policy.from_env({"AUTOPILOT_MAX_TASK_COST_USD": "nan"})
        policy = Policy(max_task_cost_usd=1.0)
        with self.assertRaises(PolicyError):
            policy.check_cost("t1", float("nan"))
        with self.assertRaises(PolicyError):
            policy.check_cost("t1", 0.5, float("inf"))
        enabled = Policy(allow_push=True)
        self.assertFalse(enabled.push_allowed(None))
        self.assertEqual(enabled.push_denial_reason(None), "missing_branch")

    def test_policy_env_flags_accept_common_boolean_spellings(self):
        policy = Policy.from_env(
            {
                "AUTOPILOT_REQUIRE_VERIFY": "false",
                "AUTOPILOT_ALLOW_PUSH": "true",
                "AUTOPILOT_ALLOW_PROTECTED_PUSH": "yes",
            }
        )
        self.assertFalse(policy.require_verification)
        self.assertTrue(policy.allow_push)
        self.assertTrue(policy.allow_protected_push)

    def test_rebuild_stop_event_overrides_stale_base_status(self):
        state = rebuild_state_from_ledger(
            [{"kind": "stop", "reason": "stop_after:t2"}],
            base_state={"status": "running", "tasks": []},
        )
        self.assertEqual(state["status"], "stopped_after_boundary")
        cost_state = rebuild_state_from_ledger(
            [{"kind": "stop", "reason": "cost_brake:burn"}],
            base_state={"status": "running", "tasks": []},
        )
        self.assertEqual(cost_state["status"], "cost_stopped")

    def test_restore_state_enforces_dependency_invariants(self):
        queue = Queue(
            [
                Task(id="dep", retries=0),
                Task(id="blocked", deps=("dep",)),
                Task(id="waiting", deps=("active",)),
                Task(id="active"),
            ]
        )
        queue.restore_state(
            [
                {"id": "dep", "state": "blocked"},
                {"id": "blocked", "state": "ready"},
                {"id": "waiting", "state": "ready"},
                {"id": "active", "state": "running"},
            ]
        )
        self.assertEqual(queue.get("blocked").state, TaskState.BLOCKED)
        self.assertIn("dependency_failed:dep", queue.get("blocked").last_error or "")
        self.assertEqual(queue.get("waiting").state, TaskState.PENDING)


class SupervisionBughuntTests(unittest.TestCase):
    def test_alerts_corrupt_state_and_malformed_webhook_are_safe(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            (state_dir / "alerts-state.json").write_text(
                json.dumps(
                    {
                        "duplicates": "bad",
                        "rate_limited": [],
                        "delivered": {"x": 1},
                    }
                ),
                encoding="utf-8",
            )
            manager = AlertManager(
                state_dir, webhook="not-a-valid-url", env={}
            )
            delivery = manager.emit(
                "crash", "boom", ts="2026-01-01T00:00:00+00:00"
            )
            self.assertTrue(delivery.delivered)
            self.assertTrue(
                any(error.startswith("webhook:") for error in delivery.errors)
            )
            state = json.loads(
                (state_dir / "alerts-state.json").read_text(encoding="utf-8")
            )
            self.assertEqual(state["delivered"], 1)

    def test_alerts_dedupe_window_zero_and_mixed_timestamps(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            manager = AlertManager(
                state_dir, dedupe_window_seconds=0, env={}
            )
            first = manager.emit(
                "stall", "one", ts="2026-01-01T00:00:00+00:00"
            )
            second = manager.emit(
                "stall", "two", ts="2026-01-01T00:00:01+00:00"
            )
            self.assertTrue(first.delivered)
            self.assertTrue(second.delivered)
            self.assertFalse(second.deduped)

            mixed_dir = Path(tmp) / "mixed"
            mixed = AlertManager(
                mixed_dir, dedupe_window_seconds=300, env={}
            )
            mixed.emit("stall", "one", ts="2026-01-01T00:00:00+00:00")
            mixed_result = mixed.emit(
                "stall", "two", ts="2026-01-01T00:00:01"
            )
            self.assertTrue(mixed_result.delivered)

    def test_watchdog_does_not_restart_terminal_state_with_queued_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            hooks = WatchdogHooks(state_dir, env={})
            state = {
                "status": "stopped_after_boundary",
                "tasks": [{"id": "b", "state": "pending"}],
            }
            tasks_file = state_dir / "tasks.yaml"
            self.assertFalse(hooks._needs_restart(state, tasks_file))
            self.assertFalse(
                hooks._needs_restart(
                    {"status": "cost_stopped", "tasks": [{"id": "a", "state": "ready"}]},
                    tasks_file,
                )
            )

    def test_watchdog_corrupt_state_and_dead_pgid_are_repaired(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            state_dir.mkdir(parents=True, exist_ok=True)
            (state_dir / "watchdog-state.json").write_text(
                json.dumps({"consecutive_failures": "bad"}),
                encoding="utf-8",
            )
            hooks = WatchdogHooks(state_dir, env={})
            hooks.check()

            StateStore(state_dir).save(
                {
                    "status": "completed",
                    "running": False,
                    "active_pgid": 9999999,
                    "tasks": [{"id": "t1", "state": "done"}],
                }
            )
            hooks = WatchdogHooks(
                state_dir, env={}, log_file=state_dir / "wd.log"
            )
            hooks.fix()
            state = json.loads(
                (state_dir / "state.json").read_text(encoding="utf-8")
            )
            self.assertIsNone(state["active_pgid"])

    def test_supervisor_verify_with_zero_stall_seconds_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            task = Task(
                id="t1",
                model="provider-a/model-a",
                commit_required=False,
                stall_seconds=0.0,
                verify_commands=('python3 -c "print(1)"',),
            )
            supervisor, queue, _store, _ledger = _make_supervisor(
                Path(tmp),
                [task],
                factory=lambda _task: OpenCodeHarness(auto_complete=True),
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.COMPLETED)
            self.assertEqual(queue.get("t1").state, TaskState.DONE)

    def test_supervisor_slow_verify_survives_small_stall_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            task = Task(
                id="t1",
                model="provider-a/model-a",
                commit_required=False,
                stall_seconds=1.0,
                verify_commands=("sleep 3",),
            )
            supervisor, queue, _store, _ledger = _make_supervisor(
                Path(tmp),
                [task],
                factory=lambda _task: OpenCodeHarness(auto_complete=True),
            )
            started = time.monotonic()
            report = supervisor.run()
            elapsed = time.monotonic() - started
            self.assertEqual(report.outcome, RunOutcome.COMPLETED)
            self.assertEqual(queue.get("t1").state, TaskState.DONE)
            self.assertGreaterEqual(elapsed, 2.5)

    def test_supervisor_verify_budget_is_bounded_ver_stall_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            task = Task(
                id="t1",
                model="provider-a/model-a",
                commit_required=False,
                stall_seconds=0.0,
                verify_timeout_seconds=1.0,
                verify_commands=("sleep 6",),
            )
            supervisor, queue, _store, _ledger = _make_supervisor(
                Path(tmp),
                [task],
                factory=lambda _task: OpenCodeHarness(auto_complete=True),
            )
            started = time.monotonic()
            report = supervisor.run()
            elapsed = time.monotonic() - started
            self.assertEqual(report.outcome, RunOutcome.PARTIAL_FAILURE)
            self.assertEqual(queue.get("t1").state, TaskState.FAILED)
            self.assertIn("verify_timeout", queue.get("t1").last_error or "")
            self.assertLess(elapsed, 4.0)

    def test_supervisor_empty_verify_still_fails_closed_with_small_stall_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            task = Task(
                id="t1",
                model="provider-a/model-a",
                commit_required=False,
                stall_seconds=1.0,
                verify=True,
                verify_commands=(),
            )
            supervisor, queue, _store, _ledger = _make_supervisor(
                Path(tmp),
                [task],
                factory=lambda _task: OpenCodeHarness(auto_complete=True),
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.PARTIAL_FAILURE)
            self.assertEqual(queue.get("t1").state, TaskState.FAILED)
            self.assertIn(
                "verify_commands_missing",
                queue.get("t1").last_error or "",
            )

    def test_verify_budget_helper_falls_back_for_invalid_values(self):
        task = Task(id="t1")
        self.assertEqual(
            _verify_budget_seconds(task, None),
            DEFAULT_VERIFY_TIMEOUT_SECONDS,
        )
        task.verify_timeout_seconds = 0
        self.assertEqual(
            _verify_budget_seconds(task, None),
            DEFAULT_VERIFY_TIMEOUT_SECONDS,
        )
        task.verify_timeout_seconds = float("nan")
        self.assertEqual(
            _verify_budget_seconds(task, None),
            DEFAULT_VERIFY_TIMEOUT_SECONDS,
        )
        task.verify_timeout_seconds = 7.5
        self.assertEqual(_verify_budget_seconds(task, None), 7.5)

        class _Defaults:
            verify_timeout_seconds = 90

        task.verify_timeout_seconds = None
        self.assertEqual(_verify_budget_seconds(task, _Defaults()), 90.0)

    def test_endless_zero_max_tasks_budget_does_not_run_rounds(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            registry = parse_registry_mapping(
                {
                    "version": 2,
                    "defaults": {
                        "repo": str(repo),
                        "branch": "experimental",
                        "model": "provider-a/model-a",
                        "commit_required": False,
                        "verify": False,
                        "stall_seconds": 60,
                    },
                    "tasks": [
                        {"id": "batch", "title": "batch", "prompt": "do"}
                    ],
                    "endless": {
                        "enabled": True,
                        "model": "provider-a/model-a",
                        "repos": [{"repo": str(repo)}],
                        "max_rounds": 0,
                        "max_consecutive_failures": 1,
                        "sleep_seconds": 0,
                    },
                }
            )
            state_dir = root / "state"
            store = StateStore(state_dir)
            ledger = Ledger(store.ledger_path)
            queue = Queue(registry.tasks, ledger=ledger)
            supervisor = Supervisor(
                queue,
                store,
                ledger,
                Policy(state_dir=state_dir),
                registry=registry,
                harness_factory=lambda task: _StaticHarness(
                    HarnessResult(completed=not task.id.startswith("endless-"))
                ),
                poll_interval_s=0.01,
                max_tasks=1,
            )
            report = supervisor.run()
            self.assertEqual(report.endless.get("rounds"), 0)
            self.assertEqual([task.id for task in queue.tasks()], ["batch"])
            kinds = [event["kind"] for event in ledger.read_all()]
            self.assertNotIn("endless_round_start", kinds)

    def test_supervisor_cost_cap_accumulates_across_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            task = Task(
                id="t1",
                model="provider-a/model-a",
                fallback_model="provider-a/model-b",
                commit_required=False,
                retries=0,
            )
            supervisor, queue, _store, ledger = _make_supervisor(
                Path(tmp),
                [task],
                policy=Policy(max_task_cost_usd=0.10, state_dir=state_dir),
                factory=lambda _task: _StaticHarness(
                    HarnessResult(
                        completed=False,
                        exit_code=1,
                        error="timeout",
                        error_kind="timeout",
                        cost_usd=0.06,
                    )
                ),
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.COST_STOPPED)
            self.assertEqual(queue.get("t1").state, TaskState.BLOCKED)
            self.assertEqual(
                queue.get("t1").last_error, "cost_cap_exceeded"
            )
            cost_events = [
                e for e in ledger.read_all() if e.get("kind") == "cost"
            ]
            self.assertEqual(len(cost_events), 2)

    def test_supervisor_factory_error_marks_task_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            task = Task(
                id="t1",
                model="provider-a/model-a",
                commit_required=False,
            )

            def broken_factory(_task):
                raise ConfigError("harness factory exploded")

            supervisor, queue, _store, _ledger = _make_supervisor(
                Path(tmp), [task], factory=broken_factory
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.PARTIAL_FAILURE)
            self.assertEqual(queue.get("t1").state, TaskState.FAILED)

    def test_supervisor_non_numeric_cost_is_contained(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            task = Task(
                id="t1",
                model="provider-a/model-a",
                commit_required=False,
            )
            supervisor, queue, _store, _ledger = _make_supervisor(
                Path(tmp),
                [task],
                policy=Policy(max_task_cost_usd=1.0, state_dir=state_dir),
                factory=lambda _task: _StaticHarness(
                    HarnessResult(
                        completed=True,
                        exit_code=0,
                        cost_usd="not-a-number",  # type: ignore[arg-type]
                    )
                ),
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.COMPLETED)
            self.assertEqual(queue.get("t1").state, TaskState.DONE)

    def test_commit_empty_repo_harness_commit_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            subprocess.run(
                ["git", "init", "-q", "-b", "experimental"], cwd=repo, check=True
            )
            subprocess.run(
                ["git", "config", "user.name", "Test User"],
                cwd=repo,
                check=True,
            )
            subprocess.run(
                ["git", "config", "user.email", "test@example.invalid"],
                cwd=repo,
                check=True,
            )
            (repo / "change.txt").write_text("done\n", encoding="utf-8")
            subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
            subprocess.run(
                ["git", "commit", "-q", "-m", "agent commit"],
                cwd=repo,
                check=True,
            )
            result = commit_verified_work(
                Task(id="t1", commit_required=True),
                repo,
                base_head=None,
            )
            self.assertTrue(result.commit_present)
            self.assertFalse(result.created)
            self.assertEqual(result.reason, "harness_commit_detected")

    def test_endless_round_spec_inherits_defaults_retries_and_skips_null_commands(
        self,
    ):
        registry = parse_registry(
            {
                "version": 2,
                "defaults": {
                    "retries": 2,
                    "verify_commands": ["true"],
                },
                "tasks": [],
                "endless": {
                    "enabled": True,
                    "model": "provider-a/model-a",
                    "repos": [
                        {
                            "repo": ".",
                            "verify_commands": [None, "echo hi"],
                        }
                    ],
                    "max_rounds": 1,
                },
            }
        )
        with tempfile.TemporaryDirectory() as tmp:
            spec = resolve_round_spec(
                registry.endless,
                round_number=1,
                state_dir=Path(tmp),
                defaults=registry.defaults,
            )
        self.assertEqual(spec.retries, 2)
        self.assertEqual(spec.verify_commands, ("echo hi",))

    def test_registry_verify_timeout_seconds_defaults_and_task_override(self):
        registry = parse_registry_mapping(
            {
                "version": 2,
                "defaults": {
                    "repo": ".",
                    "verify_timeout_seconds": 25,
                },
                "tasks": [
                    {
                        "id": "t1",
                        "verify_commands": ["true"],
                        "verify_timeout_seconds": 3,
                    },
                    {"id": "t2", "verify_commands": ["true"]},
                ],
            }
        )
        self.assertEqual(registry.defaults.verify_timeout_seconds, 25.0)
        self.assertEqual(registry.tasks[0].verify_timeout_seconds, 3.0)
        self.assertEqual(registry.tasks[1].verify_timeout_seconds, 25.0)

    def test_registry_rejects_nonpositive_verify_timeout_seconds(self):
        with self.assertRaises(ConfigError):
            parse_registry_mapping(
                {
                    "version": 2,
                    "tasks": [
                        {
                            "id": "t1",
                            "verify_commands": ["true"],
                            "verify_timeout_seconds": 0,
                        }
                    ],
                }
            )

    def test_endless_round_spec_carries_verify_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            registry = parse_registry_mapping(
                {
                    "version": 2,
                    "defaults": {
                        "repo": ".",
                        "verify_timeout_seconds": 30,
                    },
                    "tasks": [],
                    "endless": {
                        "enabled": True,
                        "model": "provider-a/model-a",
                        "repos": [
                            {
                                "repo": ".",
                                "verify_commands": ["true"],
                            },
                            {
                                "repo": ".",
                                "verify_commands": ["true"],
                                "verify_timeout_seconds": 12,
                            },
                        ],
                        "max_rounds": 2,
                    },
                }
            )
            first = resolve_round_spec(
                registry.endless,
                round_number=1,
                state_dir=Path(tmp),
                defaults=registry.defaults,
            )
            second = resolve_round_spec(
                registry.endless,
                round_number=2,
                state_dir=Path(tmp),
                defaults=registry.defaults,
            )
        self.assertEqual(first.verify_timeout_seconds, 30.0)
        self.assertEqual(second.verify_timeout_seconds, 12.0)
        self.assertEqual(first.to_task().verify_timeout_seconds, 30.0)

    def test_cli_controls_stop_works_with_invalid_cost_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            with mock.patch.dict(
                os.environ,
                {"AUTOPILOT_MAX_TASK_COST_USD": "not-a-number"},
                clear=False,
            ):
                result = apply_stop(state_dir, "manual")
                self.assertTrue(result.ok)
                controls = OperatorControls(state_dir)
                self.assertTrue(controls.stop("manual again").ok)


class ParityAndTuiBughuntTests(unittest.TestCase):
    def test_tui_config_reads_canonical_watchdog_interval(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            (state_dir / "supervision.json").write_text(
                json.dumps(
                    {
                        "version": 1,
                        "watchdog": {"interval_seconds": 17},
                    }
                ),
                encoding="utf-8",
            )
            config = load_tui_config(state_dir, env={})
            self.assertEqual(config["watchdog"]["interval_seconds"], 17.0)

    def test_corrupt_state_and_ledger_do_not_crash_projections(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save(
                {
                    "tasks": [
                        {"id": "t1", "state": "running", "attempts": "bad"}
                    ]
                }
            )
            (state_dir / "alerts-state.json").write_text(
                json.dumps(
                    {
                        "delivered": "bad",
                        "duplicates": [],
                        "rate_limited": {},
                    }
                ),
                encoding="utf-8",
            )
            with (state_dir / "ledger.jsonl").open("a", encoding="utf-8") as handle:
                handle.write(
                    json.dumps(
                        {
                            "kind": "cost",
                            "task_id": "t1",
                            "amount_usd": "bad",
                            "cost_kind": "reported",
                        }
                    )
                    + "\n"
                )
            projection = load_projection(state_dir, env={})
            summary = summarize_state_dir(state_dir)
            self.assertEqual(projection.to_summary(), summary)
            self.assertEqual(summary["tasks"][0]["attempts"], 0)
            self.assertEqual(summary["cost"]["unknown_count"], 1)

    def test_tui_detail_for_empty_queue_and_ledger_does_not_show_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            projection = load_projection(state_dir, env={})
            queue_detail = render_detail(View.QUEUE, projection)
            ledger_detail = render_detail(View.LEDGER, projection)
            for detail in (queue_detail, ledger_detail):
                self.assertIn("Nothing selected", detail)
                self.assertNotIn('"supervisor_status"', detail)

    def test_tui_ledger_selection_uses_visible_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            store = StateStore(state_dir)
            ledger = Ledger(store.ledger_path)
            for index in range(1, 61):
                ledger.append(f"event-{index:02d}")
            projection = load_projection(state_dir, env={})
            self.assertEqual(item_count(View.LEDGER, projection), 50)
            detail = render_detail(View.LEDGER, projection, selection=0)
            self.assertIn('"kind": "event-11"', detail)
            self.assertNotIn('"kind": "event-01"', detail)
            view = render_view(View.LEDGER, projection, selection=0)
            self.assertTrue(
                any(line.lstrip().startswith("> 11") for line in view.splitlines())
            )

    def test_provider_and_config_type_errors_are_config_errors(self):
        with self.assertRaises(ConfigError):
            ProviderRegistry.from_config(
                {"providers": [{"name": "p", "timeout_s": "nope"}]}
            )
        with self.assertRaises(ConfigError):
            ProviderRegistry.from_config(
                {"providers": [{"name": "p", "api_key_env": 123}]}
            )
        with self.assertRaises(ConfigError):
            ProviderRegistry.from_config(
                {"providers": [{"name": "p", "API_KEY": "secret"}]}
            )
        registry = ProviderRegistry.from_config(
            {"providers": [{"name": "p", "capabilities": "chat"}]}
        )
        self.assertEqual(registry.get("p").capabilities, ("chat",))
        with self.assertRaises(ConfigError):
            parse_supervision_config(
                {
                    "version": 1,
                    "watchdog": {"interval_seconds": float("nan")},
                }
            )
        with self.assertRaises(ConfigError):
            parse_supervision_config({"version": 1.0})

    def test_invalid_utf8_config_files_raise_config_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad = root / "bad"
            bad.write_bytes(b"\xff\xfe\x00")
            with self.assertRaises(ConfigError):
                load_provider_registry(bad)
            with self.assertRaises(ConfigError):
                load_profiles(bad)
            with self.assertRaises(ConfigError):
                load_registry(bad)
            with self.assertRaises(ConfigError):
                load_supervision_config(bad)


if __name__ == "__main__":
    unittest.main()
