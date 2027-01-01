# SPDX-License-Identifier: Apache-2.0
"""R17 bughunt round 4: adversarial fuzzing + R16 residual fixes.

Plan section: 4 (registry/state/ledger/STOP/cost), 5 (boundaries),
6 (provider config), 7 (supervision/health/alerting), 10 (operations),
11 (tests). Covers the R16 open findings and the R17 fuzz-sweep.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

_SRC = str(Path(__file__).resolve().parents[1])
if not sys.path or sys.path[0] != _SRC:
    sys.path.insert(0, _SRC)

from autopilot.cli.controls import record_stop_effect
from autopilot.cli.headless_summary import summarize_state_dir
from autopilot.cli.main import main
from autopilot.cli.registry import load_registry
from autopilot.core.errors import ConfigError
from autopilot.core.ledger import Ledger, cost_summary
from autopilot.core.models import Task
from autopilot.core.policy import Policy
from autopilot.core.process import PID_FILENAME, read_pid_file, write_pid_file
from autopilot.core.registry import parse_registry_mapping
from autopilot.core.state import (
    StateStore,
    health_snapshot,
    rebuild_state_from_ledger,
    sanitize_state,
    stall_status,
)
from autopilot.providers.config import load_provider_registry
from autopilot.providers.profiles import load_profiles, parse_profiles
from autopilot.providers.registry import ProviderRegistry, ProviderSpec
from autopilot.supervision import health as health_module
from autopilot.supervision.alerts import AlertManager, emit_alerts_from_ledger
from autopilot.supervision.config import (
    load_supervision_config,
    parse_supervision_config,
)
from autopilot.supervision.health import health_payload
from autopilot.supervisor.commit import commit_verified_work
from autopilot.tui import load_projection
from autopilot.tui.config import TuiConfigError, load_tui_config

REPO_ROOT = Path(__file__).resolve().parents[2]

_WEIRD_VALUES = [
    None,
    True,
    False,
    0,
    -1,
    1,
    1.5,
    float("nan"),
    float("inf"),
    -float("inf"),
    2**100,
    "",
    " ",
    "x",
    "💥" * 100,
    [],
    [None],
    {},
    {"a": 1},
]


class RegistryFuzzR17Tests(unittest.TestCase):
    def test_registry_mapping_fuzz_never_raises_unhandled(self):
        cases: list[dict] = []
        base = {"version": 2, "tasks": [{"id": "a"}]}
        for field in ("version", "tasks", "defaults", "stop_after", "endless"):
            for value in _WEIRD_VALUES:
                data = dict(base)
                data[field] = value
                cases.append(data)
        for field in (
            "id",
            "title",
            "repo",
            "branch",
            "prompt",
            "model",
            "fallback_model",
            "deps",
            "verify_commands",
            "retries",
            "verify",
            "commit_required",
            "harness",
            "stop_after",
            "stall_seconds",
            "stall_policy",
            "stall_windows",
            "lease_seconds",
        ):
            for value in _WEIRD_VALUES:
                cases.append(
                    {"version": 2, "tasks": [{"id": "a", field: value}]}
                )
        for field in (
            "enabled",
            "model",
            "repos",
            "max_consecutive_failures",
            "sleep_seconds",
            "themes",
            "snapshot_before_start",
            "check_progress",
            "max_rounds",
            "harness",
            "verify_commands",
            "commit_required",
            "verify",
            "retries",
            "stall_policy",
            "stall_action",
        ):
            for value in _WEIRD_VALUES:
                cases.append(
                    {
                        "version": 2,
                        "tasks": [{"id": "a"}],
                        "endless": {field: value},
                    }
                )
        for data in cases:
            try:
                parse_registry_mapping(data)
            except ConfigError:
                pass
            except Exception as exc:  # pragma: no cover - failure detail
                self.fail(
                    f"unhandled {exc.__class__.__name__} for {data!r}: {exc}"
                )

    def test_registry_unicode_special_and_boundary_values(self):
        huge_title = "T" * 20000
        registry = parse_registry_mapping(
            {
                "version": 2,
                "tasks": [
                    {
                        "id": "t-💥-001",
                        "title": huge_title + "\n\t\"'`$;|&<>",
                        "prompt": "ünïcödé 🔥 " * 500,
                        "model": "provider-ä/model-✨",
                        "fallback_model": "a/b, c/d",
                        "retries": sys.maxsize,
                        "stall_seconds": 0,
                        "lease_seconds": 0,
                    },
                    {"id": "t2", "retries": 0, "stall_seconds": 2**60},
                ],
            }
        )
        first = registry.get("t-💥-001")
        self.assertEqual(first.title, huge_title + "\n\t\"'`$;|&<>")
        self.assertEqual(first.retries, sys.maxsize)
        self.assertEqual(first.stall_seconds, 0.0)
        self.assertEqual(first.lease_seconds, 0.0)
        self.assertEqual(registry.get("t2").retries, 0)
        for value in (-1, -2**60, float("nan"), float("inf"), "bad"):
            with self.subTest(value=value):
                with self.assertRaises(ConfigError):
                    parse_registry_mapping(
                        {
                            "version": 2,
                            "tasks": [{"id": "a", "retries": value}],
                        }
                    )
        with self.assertRaises(ConfigError):
            parse_registry_mapping(
                {
                    "version": 2,
                    "tasks": [{"id": "a"}],
                    "endless": {"max_consecutive_failures": None},
                }
            )

    def test_yaml_extremes_and_unicode_are_config_errors_or_parse(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases = {
                "empty": "",
                "null": "null\n",
                "list": "- a\n",
                "scalar": "5\n",
                "broken": "tasks: [\n",
                "deep": "[" * 1000 + "]" * 1000,
                "hugeint": (
                    "version: 2\ntasks:\n  - id: a\n    retries: "
                    + "9" * 100000
                    + "\n"
                ),
                "nan": (
                    "version: 2\ntasks:\n  - id: a\n"
                    "    stall_seconds: .nan\n"
                ),
                "inf": (
                    "version: 2\ntasks:\n  - id: a\n"
                    "    lease_seconds: .inf\n"
                ),
            }
            for name, content in cases.items():
                path = root / f"{name}.yaml"
                path.write_text(content, encoding="utf-8")
                with self.subTest(name=name):
                    try:
                        load_registry(path)
                    except ConfigError:
                        pass
                    except Exception as exc:  # pragma: no cover
                        self.fail(
                            f"unhandled {exc.__class__.__name__} for {name}: {exc}"
                        )
            unicode_path = root / "unicode.yaml"
            unicode_path.write_text(
                'version: 2\ntasks:\n  - id: "t-💥"\n'
                '    title: "ünïcödé \\"quotes\\" 🚀"\n'
                '    prompt: "' + "x" * 50000 + '"\n'
                '    model: "provider-ä/model-✨"\n',
                encoding="utf-8",
            )
            parsed = load_registry(unicode_path)
            task = parsed.get("t-💥")
            self.assertIn("ünïcödé", task.title)
            self.assertEqual(task.model, "provider-ä/model-✨")
            self.assertEqual(len(task.prompt), 50000)

    def test_cli_rejects_deep_and_huge_yaml_without_traceback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            for name, content in (
                ("deep.yaml", "[" * 1000 + "]" * 1000),
                (
                    "huge.yaml",
                    "version: 2\ntasks:\n  - id: a\n    retries: "
                    + "9" * 100000
                    + "\n",
                ),
            ):
                path = root / name
                path.write_text(content, encoding="utf-8")
                out = io.StringIO()
                err = io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = main(
                        [
                            "run",
                            "--dry-run",
                            "--tasks",
                            str(path),
                            "--state-dir",
                            str(state_dir),
                        ]
                    )
                self.assertEqual(code, 2)
                self.assertNotIn("Traceback", err.getvalue())


class LedgerStateFuzzR17Tests(unittest.TestCase):
    def test_ledger_malformed_extreme_lines_never_crash(self):
        bad_lines = [
            "",
            " ",
            "{",
            "[]",
            "null",
            "123",
            '"str"',
            '{"kind":',
            '{"kind":null}',
            '{"kind":1}',
            '{"kind":"cost","amount_usd":NaN}',
            '{"kind":"cost","amount_usd":Infinity}',
            '{"kind":"cost","amount_usd":-Infinity}',
            '{"kind":"cost","amount_usd":"x"}',
            '{"kind":"start","attempt":1e400}',
            '{"kind":"stall_detected","task_id":123,"window_s":NaN}',
            "\x00\xff",
            '{"a":' + "1" * 100000 + "}",
            "[" * 2000 + "]" * 2000,
            '{"kind":"note","blob":"' + "x" * 200000 + '"}',
            '{"kind":"cost","task_id":"t1","amount_usd":0.25,"cost_kind":"reported"}',
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.jsonl"
            path.write_text("\n".join(bad_lines), encoding="utf-8")
            events = Ledger(path).read_all()
            kinds = [event.get("kind") for event in events]
            self.assertIn("cost", kinds)
            # No exception from projections over adversarial events.
            cost_summary(events)
            stall_status({}, events)
            health_snapshot({}, events)

    def test_ledger_read_tail_is_bounded_and_handles_partial_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.jsonl"
            ledger = Ledger(path)
            with path.open("w", encoding="utf-8") as handle:
                for index in range(100):
                    handle.write(
                        json.dumps(
                            {
                                "kind": "note",
                                "index": index,
                                "pad": "p" * 200,
                            }
                        )
                        + "\n"
                    )
            tail = ledger.read_tail(max_bytes=1200, max_events=10)
            self.assertLessEqual(len(tail), 10)
            self.assertTrue(tail)
            self.assertEqual(tail[-1]["index"], 99)
            self.assertTrue(all(item["index"] >= 90 for item in tail))
            self.assertEqual(ledger.read_tail(max_bytes=0), [])
            self.assertEqual(ledger.read_tail(max_events=0), [])

    def test_state_malformed_json_including_huge_int_and_deep_never_crashes(self):
        huge = '{"x":' + "1" * 100000 + "}"
        deep = "[" * 2000 + "]" * 2000
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for label, content in (
                ("huge", huge),
                ("deep", deep),
                ("bad", "{bad"),
                ("list", "[]"),
                ("null", "null"),
            ):
                state_dir = root / label
                state_dir.mkdir()
                (state_dir / "state.json").write_text(content, encoding="utf-8")
                store = StateStore(state_dir)
                with self.subTest(label=label):
                    self.assertEqual(store.read_state(), {})
                    projection = load_projection(state_dir, env={})
                    self.assertTrue(projection.state_error)
                    summarize_state_dir(state_dir)
                    payload = health_payload(state_dir)
                    self.assertEqual(payload["status"], "degraded")
                    self.assertIn("state_unreadable", payload["issues"])
                    self.assertEqual(store.load(), {})
                    self.assertTrue(
                        any(state_dir.glob("state.json.corrupt*"))
                    )

    def test_state_fuzz_cases_never_raise(self):
        cases = [
            None,
            {},
            [],
            5,
            "x",
            {"tasks": None},
            {"tasks": 5},
            {"tasks": {}},
            {"tasks": {"a": {"state": "running"}}},
            {"tasks": [None, 5, "x", [], {}]},
            {"tasks": [{"id": "a", "state": "bogus", "attempts": -5}]},
            {
                "tasks": [
                    {
                        "id": "a",
                        "state": "running",
                        "leased_at": float("nan"),
                        "lease_expires_at": float("inf"),
                    }
                ]
            },
            {"running": True, "current_task": 5},
            {"tasks": [{"id": "a", "state": "running", "leased_at": "x"}]},
            {"tasks": [{"id": "a", "state": "ready", "attempts": 2**200}]},
        ]
        for case in cases:
            with self.subTest(case=repr(case)[:80]):
                sanitize_state(case, lease_ttl_s=10.0, now=100.0)
                rebuild_state_from_ledger(
                    [
                        {"kind": "start", "task_id": "a", "attempt": value}
                        for value in _WEIRD_VALUES
                    ],
                    base_state=case if isinstance(case, dict) else None,
                )
                stall_status(
                    case if isinstance(case, dict) else {},
                    [
                        {"kind": "stall_detected", "task_id": value}
                        for value in _WEIRD_VALUES
                    ],
                )
                health_snapshot(
                    case if isinstance(case, dict) else {},
                    [
                        {"kind": "cost", "amount_usd": value}
                        for value in _WEIRD_VALUES
                    ],
                )

    def test_malformed_alerts_and_watchdog_state_are_tolerated(self):
        huge = '{"x":' + "1" * 100000 + "}"
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            (state_dir / "alerts-state.json").write_text(
                huge, encoding="utf-8"
            )
            (state_dir / "watchdog-state.json").write_text(
                huge, encoding="utf-8"
            )
            StateStore(state_dir).save({"status": "idle", "tasks": []})
            load_projection(state_dir, env={})
            AlertManager(state_dir, env={})._load_state()
            from autopilot.supervision.watchdog import WatchdogHooks

            WatchdogHooks(state_dir, env={})._load_watchdog_state()


class ConfigFuzzR17Tests(unittest.TestCase):
    def test_json_config_loaders_reject_extreme_files_gracefully(self):
        huge = '{"x":' + "1" * 100000 + "}"
        deep = "[" * 2000 + "]" * 2000
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for label, content in (("huge", huge), ("deep", deep)):
                for name, loader in (
                    ("supervision", lambda p: load_supervision_config(p, env={})),
                    ("providers", lambda p: load_provider_registry(p, env={})),
                    ("profiles", lambda p: load_profiles(p, env={})),
                ):
                    path = root / f"{name}-{label}.json"
                    path.write_text(content, encoding="utf-8")
                    with self.subTest(name=name, label=label):
                        try:
                            loader(path)
                        except ConfigError:
                            pass
                        except Exception as exc:  # pragma: no cover
                            self.fail(
                                f"unhandled {exc.__class__.__name__}: {exc}"
                            )

    def test_supervision_provider_profile_mapping_fuzz(self):
        for data in (
            None,
            {},
            [],
            {"version": 1},
            {"version": True},
            {"version": 1, "health": {"port": True}},
            {"version": 1, "health": {"port": 1.5}},
            {"version": 1, "health": {"host": []}},
            {"version": 1, "watchdog": {"interval_seconds": float("nan")}},
            {"version": 1, "alerts": {"webhook": {}}},
            {1: "x"},
            {"version": 1, "unknown": 1},
        ):
            try:
                parse_supervision_config(data, env={})
            except ConfigError:
                pass
            except Exception as exc:  # pragma: no cover
                self.fail(f"supervision {data!r}: {exc.__class__.__name__}: {exc}")

        for data in (
            None,
            {},
            [],
            {"providers": None},
            {"providers": 5},
            {"providers": [None]},
            {"providers": [{"name": "a", "base_url": 123}]},
            {"providers": [{"name": "a", "timeout_s": float("inf")}]},
            {"providers": [{"name": "a", "capabilities": [{"x": 1}]}]},
            {"providers": [{"name": "a", "headers_env": []}]},
            {"providers": [{"name": ""}]},
            {"providers": [{"name": " "}]},
            {"providers": [{"name": "a", "api_key_env": " A "}]},
        ):
            try:
                ProviderRegistry.from_config(data, env={})
            except ConfigError:
                pass
            except Exception as exc:  # pragma: no cover
                self.fail(f"providers {data!r}: {exc.__class__.__name__}: {exc}")

        for data in (
            None,
            {},
            [],
            {"profiles": None},
            {"profiles": []},
            {"profiles": [None]},
            {"profiles": [{"name": "p"}]},
            {"profiles": {"p": {"model": "m", "source": "s", "params": []}}},
            {"profiles": {"p": {"model": "m", "source": "s", "fallback": 5}}},
            {"profiles": {"p": {"model": "m", "source": "s", "variant": 5}}},
            {"profiles": {"p": {"model": "m", "source": "s", "scoped": 1}}},
        ):
            try:
                parse_profiles(data, env={})
            except ConfigError:
                pass
            except Exception as exc:  # pragma: no cover
                self.fail(f"profiles {data!r}: {exc.__class__.__name__}: {exc}")


class ResidualFixesR17Tests(unittest.TestCase):
    def test_git_commit_times_out_and_kills_hanging_hook(self):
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
            hooks = repo / ".git" / "hooks"
            hook = hooks / "pre-commit"
            hook.write_text("#!/bin/sh\nsleep 5\n", encoding="utf-8")
            hook.chmod(0o755)
            (repo / "file.txt").write_text("change\n", encoding="utf-8")
            from autopilot.supervisor import commit as commit_module

            started = time.monotonic()
            with mock.patch.object(commit_module, "GIT_TIMEOUT_S", 0.3):
                result = commit_verified_work(
                    Task(id="t1", title="timeout", commit_required=True),
                    repo,
                )
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 3.0)
            self.assertFalse(result.commit_present)
            self.assertTrue(result.reason.startswith("git_commit_failed:"))
            self.assertIn("timed out", result.reason)

    def test_tui_config_corrupt_or_missing_explicit_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            (state_dir / "supervision.json").write_text(
                "{bad", encoding="utf-8"
            )
            with self.assertRaises(TuiConfigError):
                load_tui_config(state_dir, env={})
            with self.assertRaises(TuiConfigError):
                load_projection(state_dir, env={})
            with self.assertRaises(TuiConfigError):
                load_tui_config(
                    state_dir,
                    config_path=state_dir / "missing.json",
                    env={},
                )
            # Valid partial config still works and reports its real source.
            (state_dir / "supervision.json").write_text(
                json.dumps({"tui": {"banner": True}}), encoding="utf-8"
            )
            config = load_tui_config(state_dir, env={})
            self.assertTrue(config["tui"]["banner"])
            self.assertEqual(
                config["source"], str(state_dir / "supervision.json")
            )

    def test_write_pid_file_concurrent_writers_are_atomic(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / PID_FILENAME

            def writer(index: int) -> None:
                for attempt in range(10):
                    write_pid_file(
                        path,
                        {
                            "pid": os.getpid(),
                            "pgid": os.getpgrp(),
                            "writer": index,
                            "attempt": attempt,
                        },
                    )

            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(writer, range(8)))
            parsed = read_pid_file(path)
            self.assertIsNotNone(parsed)
            self.assertEqual(parsed.get("pid"), os.getpid())
            self.assertIn("writer", parsed)
            leftovers = list(Path(tmp).glob(f"{PID_FILENAME}.*.tmp"))
            self.assertEqual(leftovers, [])

    def test_gate_state_assert_runs_in_isolation(self):
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(
                [
                    "check",
                    "--only",
                    "state-assert",
                    "--root",
                    str(REPO_ROOT),
                ]
            )
        output = out.getvalue() + err.getvalue()
        self.assertEqual(code, 0, output)
        self.assertIn("OK   state-assert", output)
        self.assertIn("GATE: ALL GREEN", output)

    def test_health_payload_uses_bounded_ledger_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            StateStore(state_dir).save({"status": "idle", "tasks": []})
            ledger_path = state_dir / "ledger.jsonl"
            with ledger_path.open("w", encoding="utf-8") as handle:
                pad = "x" * 700
                for index in range(3000):
                    handle.write(
                        json.dumps(
                            {"kind": "note", "index": index, "pad": pad}
                        )
                        + "\n"
                    )
                handle.write(
                    json.dumps(
                        {
                            "kind": "cost",
                            "task_id": "recent",
                            "amount_usd": 0.5,
                            "cost_kind": "reported",
                            "ts": "2027-01-01T00:00:00+00:00",
                        }
                    )
                    + "\n"
                )
                handle.write(
                    json.dumps(
                        {
                            "kind": "stall_detected",
                            "task_id": "recent",
                            "policy": "wait",
                            "ts": "2027-01-01T00:00:00+00:00",
                        }
                    )
                    + "\n"
                )
            self.assertGreater(
                ledger_path.stat().st_size,
                health_module.HEALTH_LEDGER_MAX_BYTES,
            )
            with mock.patch.object(
                Ledger,
                "read_all",
                side_effect=AssertionError("unbounded ledger read"),
            ):
                payload = health_payload(state_dir)
            self.assertTrue(payload["stall"]["detected"])
            self.assertEqual(payload["stall"]["task_id"], "recent")
            self.assertEqual(payload["cost"]["reported_usd"], 0.5)

    def test_state_writes_serialize_and_preserve_stop_control(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            store = StateStore(state_dir)
            store.save(
                {
                    "status": "running",
                    "running": True,
                    "tasks": [{"id": "t1", "state": "running"}],
                }
            )
            store.request_stop("operator stop")
            barrier = threading.Barrier(6)
            errors: list[Exception] = []

            def stop_writer() -> None:
                try:
                    barrier.wait(timeout=5)
                    for index in range(30):
                        record_stop_effect(
                            store,
                            Ledger(store.ledger_path),
                            f"operator stop {index}",
                        )
                except Exception as exc:  # pragma: no cover
                    errors.append(exc)

            def supervisor_writer(index: int) -> None:
                try:
                    barrier.wait(timeout=5)
                    for attempt in range(30):
                        store.save(
                            {
                                "status": "running",
                                "running": True,
                                "current_task": f"t{index}",
                                "stop_reason": None,
                                "tasks": [
                                    {
                                        "id": f"t{index}",
                                        "state": "running",
                                        "attempts": attempt,
                                    }
                                ],
                            },
                            preserve_control=True,
                        )
                except Exception as exc:  # pragma: no cover
                    errors.append(exc)

            threads = [
                threading.Thread(target=stop_writer),
                *[
                    threading.Thread(target=supervisor_writer, args=(i,))
                    for i in range(5)
                ],
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)
            self.assertEqual(errors, [])
            final = json.loads(
                (state_dir / "state.json").read_text(encoding="utf-8")
            )
            self.assertTrue(str(final.get("stop_reason") or "").startswith("operator stop"))
            self.assertEqual(final.get("status"), "stopped")

    def test_legacy_ledger_backfill_without_ts_dedupes_persistently(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            ledger_path = state_dir / "ledger.jsonl"
            ledger_path.write_text(
                json.dumps({"kind": "stall_detected", "task_id": "legacy"})
                + "\n"
                + json.dumps(
                    {"kind": "cost_stop", "task_id": "legacy", "ts": "bad"}
                )
                + "\n",
                encoding="utf-8",
            )
            first_manager = AlertManager(
                state_dir, dedupe_window_seconds=0, env={}
            )
            first = emit_alerts_from_ledger(
                state_dir, manager=first_manager
            )
            self.assertEqual(len(first), 2)
            self.assertTrue(all(item.delivered for item in first))
            # A fresh manager with a zero dedupe window must still dedupe the
            # same legacy events via stable content-hash keys.
            second_manager = AlertManager(
                state_dir, dedupe_window_seconds=0, env={}
            )
            second = emit_alerts_from_ledger(
                state_dir, manager=second_manager
            )
            self.assertEqual(len(second), 2)
            self.assertTrue(all(item.deduped for item in second))
            lines = [
                line
                for line in (state_dir / "alerts.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
                if line.strip()
            ]
            self.assertEqual(len(lines), 2)

    def test_provider_config_rejects_unknown_fields_and_bad_base_url(self):
        for key in ("base-url", "apiKeyEnv", "mystery"):
            with self.subTest(key=key):
                with self.assertRaises(ConfigError):
                    ProviderRegistry.from_config(
                        {"providers": [{"name": "p", key: "http://127.0.0.1:1"}]}
                    )
        with self.assertRaises(ConfigError):
            ProviderRegistry.from_config({"provider": []})
        for url in (
            "ftp://example.com/v1",
            "javascript:alert(1)",
            "file:///tmp/socket",
            "http://",
            "http:///path",
            "http://user:pass@example.com/v1",
            "http://example.com/ bad",
            "http://example.com/\nevil",
            "not-a-url",
        ):
            with self.subTest(url=url):
                with self.assertRaises(ConfigError):
                    ProviderRegistry.from_config(
                        {"providers": [{"name": "p", "base_url": url}]}
                    )
                with self.assertRaises(ConfigError):
                    ProviderRegistry().register(
                        ProviderSpec(name="p", base_url=url)
                    )
        for url in ("", "http://127.0.0.1:1", "https://example.com/v1"):
            registry = ProviderRegistry.from_config(
                {"providers": [{"name": "p", "base_url": url}]}
            )
            self.assertEqual(registry.get("p").base_url, url)

    def test_policy_cost_boundaries(self):
        policy = Policy(max_task_cost_usd=1.0)
        policy.check_cost("t1", 0.0, 0.0)
        policy.check_cost("t1", 1.0, 0.0)
        for estimate, spent in (
            (1.01, 0.0),
            (0.5, 0.6),
            (-1.0, 0.0),
            (float("nan"), 0.0),
            (float("inf"), 0.0),
            (True, 0.0),
        ):
            with self.subTest(estimate=estimate, spent=spent):
                with self.assertRaises(Exception):
                    policy.check_cost("t1", estimate, spent)
        policy.check_cost("t1", None, 0.0)
        strict = Policy(max_task_cost_usd=1.0, require_cost_estimate=True)
        with self.assertRaises(Exception):
            strict.check_cost("t1", None, 0.0)
        huge_policy = Policy(max_task_cost_usd=float(sys.maxsize))
        huge_policy.check_cost("t1", 1.0, 0.0)


if __name__ == "__main__":
    unittest.main()
