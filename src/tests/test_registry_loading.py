# SPDX-License-Identifier: Apache-2.0
"""Registry loading tests for tasks.yaml v2 (fields, defaults, boundaries).

Plan section: 4 (task registry format, defaults, stop_after boundary, endless)
and section 11 (registry loading tests).
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

_SRC = str(Path(__file__).resolve().parents[1])
if not sys.path or sys.path[0] != _SRC:
    sys.path.insert(0, _SRC)

from autopilot.cli.registry import load_registry, parse_registry
from autopilot.core.errors import ConfigError

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sample-tasks.yaml"


class RegistryLoadingTests(unittest.TestCase):
    def test_sample_fixture_fields_defaults_boundary_and_endless(self):
        registry = load_registry(FIXTURE)
        self.assertEqual(registry.version, 2)
        self.assertEqual(registry.stop_after, "t3")
        self.assertEqual(registry.defaults.retries, 0)
        self.assertTrue(registry.defaults.verify)
        self.assertFalse(registry.defaults.commit_required)
        self.assertEqual(registry.defaults.stall_seconds, 3600.0)
        self.assertEqual(registry.defaults.lease_seconds, 3600.0)
        self.assertEqual(registry.task_ids(), ["t1", "t2", "t3"])
        t1 = registry.get("t1")
        self.assertEqual(t1.title, "Stub task one")
        self.assertEqual(t1.repo, "src/tests/fixtures/demo-repo")
        self.assertEqual(t1.branch, "experimental")
        self.assertEqual(t1.model, "provider-a/model-a")
        self.assertEqual(
            t1.fallback_models, ("provider-a/model-b", "provider-b/model-c")
        )
        self.assertEqual(
            t1.model_chain,
            (
                "provider-a/model-a",
                "provider-a/model-b",
                "provider-b/model-c",
            ),
        )
        self.assertEqual(len(t1.verify_commands), 1)
        self.assertEqual(t1.retries, 0)
        self.assertTrue(t1.verify)
        self.assertFalse(t1.commit_required)
        self.assertEqual(registry.get("t2").deps, ("t1",))
        endless = registry.endless
        self.assertFalse(endless.enabled)
        self.assertEqual(endless.model, "provider-a/model-a")
        self.assertEqual(endless.max_consecutive_failures, 2)
        self.assertEqual(endless.sleep_seconds, 0.0)

    def test_defaults_are_applied_and_task_overrides_win(self):
        registry = parse_registry(
            {
                "version": 2,
                "defaults": {
                    "repo": "<your-repo>",
                    "branch": "experimental",
                    "model": "provider-a/model-a",
                    "fallback_model": "provider-a/model-b",
                    "retries": 2,
                    "verify": True,
                    "commit_required": True,
                    "stall_seconds": 120,
                    "lease_seconds": 60,
                },
                "tasks": [
                    {
                        "id": "a",
                        "title": "A",
                        "prompt": "do a",
                        "verify_commands": ["true"],
                    },
                    {
                        "id": "b",
                        "title": "B",
                        "deps": ["a"],
                        "retries": 0,
                        "commit_required": False,
                        "verify": False,
                        "fallback_model": "provider-a/model-b, provider-b/model-c",
                    },
                ],
            }
        )
        a = registry.get("a")
        self.assertEqual(a.repo, "<your-repo>")
        self.assertEqual(a.branch, "experimental")
        self.assertEqual(a.model, "provider-a/model-a")
        self.assertEqual(a.fallback_models, ("provider-a/model-b",))
        self.assertEqual(a.retries, 2)
        self.assertTrue(a.verify)
        self.assertTrue(a.commit_required)
        self.assertEqual(a.stall_seconds, 120.0)
        self.assertEqual(a.lease_seconds, 60.0)
        self.assertEqual(a.verify_commands, ("true",))
        b = registry.get("b")
        self.assertEqual(b.deps, ("a",))
        self.assertEqual(b.retries, 0)
        self.assertFalse(b.commit_required)
        self.assertFalse(b.verify)
        self.assertEqual(
            b.fallback_models, ("provider-a/model-b", "provider-b/model-c")
        )

    def test_stop_after_is_task_id_boundary_not_counter(self):
        registry = parse_registry(
            {
                "tasks": [
                    {"id": "a"},
                    {"id": "b"},
                    {"id": "c"},
                ],
                "stop_after": "b",
            }
        )
        self.assertEqual(registry.stop_after, "b")
        with self.assertRaises(ConfigError):
            parse_registry(
                {"tasks": [{"id": "a"}], "stop_after": "missing"}
            )
        # A per-task stop_after also names a boundary task id.
        task_boundary = parse_registry(
            {
                "tasks": [
                    {"id": "a"},
                    {"id": "b", "stop_after": "a"},
                ]
            }
        )
        self.assertEqual(task_boundary.stop_after, "a")

    def test_endless_block_validation_and_parsing(self):
        registry = parse_registry(
            {
                "tasks": [],
                "endless": {
                    "enabled": True,
                    "model": "provider-a/model-a",
                    "repos": [
                        ".",
                        {"repo": "<your-repo>", "branch": "experimental"},
                    ],
                    "max_consecutive_failures": 3,
                    "sleep_seconds": 2.5,
                    "effort": "high",
                },
            }
        )
        self.assertTrue(registry.endless.enabled)
        self.assertEqual(registry.endless.model, "provider-a/model-a")
        self.assertEqual(
            registry.endless.repos,
            ({"repo": "."}, {"repo": "<your-repo>", "branch": "experimental"}),
        )
        self.assertEqual(registry.endless.max_consecutive_failures, 3)
        self.assertEqual(registry.endless.sleep_seconds, 2.5)
        self.assertEqual(registry.endless.extra.get("effort"), "high")
        with self.assertRaises(ConfigError):
            parse_registry({"tasks": [], "endless": {"enabled": True}})
        with self.assertRaises(ConfigError):
            parse_registry(
                {
                    "tasks": [],
                    "endless": {
                        "enabled": True,
                        "model": "provider-a/model-a",
                        "max_consecutive_failures": 0,
                    },
                }
            )
        with self.assertRaises(ConfigError):
            parse_registry(
                {
                    "tasks": [],
                    "endless": {
                        "enabled": True,
                        "model": "provider-a/model-a",
                        "sleep_seconds": -1,
                    },
                }
            )

    def test_invalid_registry_shapes_are_config_errors(self):
        with self.assertRaises(ConfigError):
            parse_registry({"version": 1, "tasks": []})
        with self.assertRaises(ConfigError):
            parse_registry({"tasks": "not-a-list"})
        with self.assertRaises(ConfigError):
            parse_registry({"tasks": [{"id": "a"}, {"id": "a"}]})
        with self.assertRaises(ConfigError):
            parse_registry({"tasks": [{"id": "a", "retries": -1}]})
        with self.assertRaises(ConfigError):
            parse_registry({"tasks": [{"id": "a", "deps": "bad"}]})
        with self.assertRaises(ConfigError):
            parse_registry({"tasks": [{"id": "a", "deps": ["a"]}]})

    def test_yaml_file_loading_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.yaml"
            with self.assertRaises(ConfigError):
                load_registry(missing)
            bad = Path(tmp) / "bad.yaml"
            bad.write_text("tasks: [unclosed", encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_registry(bad)
            not_mapping = Path(tmp) / "list.yaml"
            not_mapping.write_text("- one\n- two\n", encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_registry(not_mapping)


if __name__ == "__main__":
    unittest.main()
