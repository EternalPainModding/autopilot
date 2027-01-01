# SPDX-License-Identifier: Apache-2.0
"""Provider registry, model profile, harness stub, and supervision tests.

Plan section: 6 (BYOK/provider profiles), section 4 (harness abstraction),
section 7 (health/watchdog), and section 11 (adapter contracts).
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

from autopilot.core.errors import ConfigError
from autopilot.core.ledger import Ledger
from autopilot.core.models import Task
from autopilot.harness.adapter import HarnessStatus
from autopilot.harness.opencode import OpenCodeHarness
from autopilot.providers.profiles import (
    load_profiles,
    parse_profiles,
    resolve_profile,
)
from autopilot.providers.registry import ProviderRegistry, ProviderSpec, resolve_api_key
from autopilot.supervision.health import HealthStatus, evaluate_health
from autopilot.supervision.watchdog import WatchdogHooks


class ProviderRegistryTests(unittest.TestCase):
    def test_no_hardcoded_default_provider(self):
        self.assertEqual(ProviderRegistry().names(), [])

    def test_register_and_resolve_key_from_env_only(self):
        registry = ProviderRegistry()
        registry.register(
            ProviderSpec(
                name="provider-a",
                base_url="http://127.0.0.1:9000/v1",
                api_key_env="PROVIDER_A_KEY",
                default_model_profile="profile-a",
            )
        )
        self.assertEqual(registry.names(), ["provider-a"])
        self.assertEqual(
            registry.resolve_key("provider-a", {"PROVIDER_A_KEY": "secret-value"}),
            "secret-value",
        )
        self.assertIsNone(
            registry.resolve_key("provider-a", {}, required=False)
        )
        with self.assertRaises(ConfigError) as ctx:
            registry.resolve_key("provider-a", {})
        self.assertIn("PROVIDER_A_KEY", str(ctx.exception))
        self.assertNotIn("secret-value", json.dumps(registry.get("provider-a").to_public_dict()))

    def test_config_rejects_inline_secrets_and_bad_env_names(self):
        with self.assertRaises(ConfigError):
            ProviderRegistry.from_config(
                {
                    "providers": [
                        {"name": "provider-a", "api_key": "inline-secret"}
                    ]
                }
            )
        with self.assertRaises(ConfigError):
            ProviderRegistry.from_config(
                {
                    "providers": [
                        {"name": "provider-a", "api_key_env": "not a valid name"}
                    ]
                }
            )

    def test_config_loads_mapping_form(self):
        registry = ProviderRegistry.from_config(
            {
                "providers": {
                    "provider-a": {
                        "base_url": "http://127.0.0.1:9000/v1",
                        "api_key_env": "PROVIDER_A_KEY",
                        "capabilities": ["chat"],
                        "headers_env": {"X-Tenant": "PROVIDER_A_TENANT"},
                    }
                }
            }
        )
        spec = registry.get("provider-a")
        self.assertEqual(spec.base_url, "http://127.0.0.1:9000/v1")
        self.assertEqual(spec.capabilities, ("chat",))
        self.assertEqual(spec.headers_env, {"X-Tenant": "PROVIDER_A_TENANT"})

    def test_resolve_api_key_direct(self):
        spec = ProviderSpec(name="provider-a", api_key_env="PROVIDER_A_KEY")
        self.assertEqual(resolve_api_key(spec, {"PROVIDER_A_KEY": " k "}), "k")
        self.assertIsNone(resolve_api_key(ProviderSpec(name="local"), {}))


class ModelProfileTests(unittest.TestCase):
    def test_valid_profile_requires_source(self):
        profiles = parse_profiles(
            {
                "profiles": {
                    "profile-a": {
                        "model": "provider-a/model-a",
                        "source": "vendor documentation",
                        "params": {"temperature": 0.2},
                    }
                }
            }
        )
        profile = resolve_profile("profile-a", profiles)
        self.assertEqual(profile.model, "provider-a/model-a")
        self.assertEqual(profile.source, "vendor documentation")
        with self.assertRaises(ConfigError):
            parse_profiles({"profiles": {"bad": {"model": "m"}}})

    def test_chat_template_kwargs_require_scoped_profile(self):
        with self.assertRaises(ConfigError):
            parse_profiles(
                {
                    "profiles": {
                        "global": {
                            "model": "m",
                            "source": "user report",
                            "chat_template_kwargs": {"thinking": True},
                        }
                    }
                }
            )
        scoped = parse_profiles(
            {
                "profiles": {
                    "profile-a-variant": {
                        "model": "m",
                        "source": "user report",
                        "chat_template_kwargs": {"thinking": True},
                    }
                }
            }
        )
        self.assertTrue(scoped["profile-a-variant"].scoped)
        self.assertEqual(
            scoped["profile-a-variant"].chat_template_kwargs, {"thinking": True}
        )

    def test_unknown_settings_and_unknown_profile_error(self):
        with self.assertRaises(ConfigError):
            parse_profiles(
                {
                    "profiles": {
                        "profile-a": {
                            "model": "m",
                            "source": "provider metadata",
                            "mystery": 1,
                        }
                    }
                }
            )
        with self.assertRaises(ConfigError):
            resolve_profile("missing", {})

    def test_load_profiles_from_json_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "model_profiles.json"
            path.write_text(
                json.dumps(
                    {
                        "profiles": {
                            "profile-a": {
                                "model": "provider-a/model-a",
                                "source": "provider defaults",
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            profiles = load_profiles(path)
            self.assertIn("profile-a", profiles)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                load_profiles(Path(tmp) / "missing.json")


class HarnessContractTests(unittest.TestCase):
    def test_opencode_stub_contract(self):
        harness = OpenCodeHarness()
        self.assertEqual(harness.name, "opencode")
        self.assertEqual(harness.status(), HarnessStatus.IDLE)
        self.assertIsNone(harness.cost())
        self.assertEqual(harness.diff(), ())
        self.assertFalse(harness.result().completed)

        harness.start(Task(id="t1", prompt="do work"), Path("."))
        self.assertEqual(harness.status(), HarnessStatus.RUNNING)
        events = harness.poll_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].kind, "started")
        self.assertEqual(harness.poll_events(), [])

        result = harness.complete_stub(
            exit_code=0, changed_files=("a.py",), cost_usd=0.02
        )
        self.assertTrue(result.completed)
        self.assertEqual(result.changed_files, ("a.py",))
        self.assertEqual(harness.cost(), 0.02)
        self.assertEqual(harness.diff(), ("a.py",))
        self.assertEqual(harness.status(), HarnessStatus.COMPLETED)

    def test_opencode_stub_cancel_and_failure(self):
        harness = OpenCodeHarness()
        harness.start(Task(id="t1"), Path("."))
        harness.poll_events()
        harness.cancel()
        self.assertEqual(harness.status(), HarnessStatus.CANCELLED)
        self.assertEqual(harness.poll_events()[0].kind, "cancelled")

        failing = OpenCodeHarness()
        failing.start(Task(id="t2"), Path("."))
        result = failing.complete_stub(exit_code=1)
        self.assertFalse(result.completed)
        self.assertEqual(failing.status(), HarnessStatus.FAILED)
        self.assertIn("1", result.error or "")


class SupervisionTests(unittest.TestCase):
    def test_health_classification(self):
        self.assertEqual(evaluate_health({}).status, HealthStatus.IDLE)
        running = evaluate_health(
            {"tasks": [{"id": "t1", "state": "running"}]}
        )
        self.assertEqual(running.status, HealthStatus.RUNNING)
        self.assertEqual(evaluate_health({}, degraded=True).status, HealthStatus.DEGRADED)
        self.assertEqual(
            evaluate_health({}, ledger_ok=False).status, HealthStatus.DEGRADED
        )
        stopped = evaluate_health(
            {"tasks": [{"id": "t1", "state": "running"}]}, stop_requested=True
        )
        self.assertEqual(stopped.status, HealthStatus.STOPPED)
        self.assertFalse(stopped.ready)
        self.assertIn("stop_active", stopped.issues)
        self.assertEqual(set(stopped.to_dict()), {"status", "live", "ready", "detail", "issues"})

    def test_watchdog_check_quarantine_and_fix(self):
        with tempfile.TemporaryDirectory() as tmp:
            hooks = WatchdogHooks(Path(tmp))
            report = hooks.check()
            self.assertEqual(report.health, "idle")
            self.assertEqual(report.issues, ())

            state_path = Path(tmp) / "state.json"
            state_path.write_text("{broken", encoding="utf-8")
            report = hooks.check()
            self.assertIn("state_quarantined", report.issues)
            self.assertFalse(state_path.exists())

            fixed = hooks.fix()
            self.assertEqual(fixed.action, "none")  # already quarantined by check
            # Fresh corruption before fix triggers repair.
            state_path.write_text("{broken-again", encoding="utf-8")
            fixed = hooks.fix()
            self.assertEqual(fixed.action, "quarantined_state")
            self.assertTrue(json.loads(state_path.read_text(encoding="utf-8")))

    def test_watchdog_fix_rebuilds_state_from_ledger_after_corruption(self):
        # Regression: a corrupt state.json used to be replaced by
        # {"tasks": []}, even when ledger.jsonl still held the completed
        # transitions. The rebuild must restore the queue so the next run
        # resumes instead of redoing completed work.
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            hooks = WatchdogHooks(tmp_path)
            ledger = Ledger(tmp_path / "ledger.jsonl")
            ledger.append("start", task_id="a", attempt=1, model="stub/model")
            ledger.append("completed", task_id="a", model="stub/model")
            ledger.append(
                "task_transition",
                task_id="b",
                old_state="ready",
                new="ready",
                reason=None,
            )

            state_path = tmp_path / "state.json"
            state_path.write_text("{broken", encoding="utf-8")

            fixed = hooks.fix()

            self.assertEqual(fixed.action, "quarantined_state")
            self.assertTrue(fixed.healthy)
            self.assertIn("rebuilt", fixed.detail)
            rebuilt = json.loads(state_path.read_text(encoding="utf-8"))
            by_id = {entry["id"]: entry for entry in rebuilt["tasks"]}
            self.assertEqual(set(by_id), {"a", "b"})
            self.assertEqual(by_id["a"]["state"], "done")
            self.assertEqual(by_id["a"]["attempts"], 1)
            self.assertEqual(by_id["b"]["state"], "ready")
            # The corrupt bytes are preserved for manual inspection.
            self.assertTrue((tmp_path / "state.json.corrupt").exists())
            # A later check sees a healthy state and no quarantine issue.
            self.assertEqual(hooks.check().issues, ())

    def test_watchdog_respects_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            hooks = WatchdogHooks(Path(tmp))
            hooks.store.request_stop("operator stop")
            report = hooks.check()
            self.assertTrue(report.stopped)
            self.assertEqual(report.health, "stopped")
            fixed = hooks.fix()
            self.assertEqual(fixed.action, "none")
            self.assertTrue(fixed.stopped)
            self.assertTrue(hooks.store.stop_requested())

    def test_watchdog_loop(self):
        with tempfile.TemporaryDirectory() as tmp:
            hooks = WatchdogHooks(Path(tmp))
            reports = hooks.loop(2, 0.0)
            self.assertEqual(len(reports), 2)


if __name__ == "__main__":
    unittest.main()
