# SPDX-License-Identifier: Apache-2.0
"""R23 bughunt: no resolved secrets in public/state projections; strict text settings.

Plan section: 6 (BYOK & provider config) and 4 (registry validation). The
public projection used to overlay raw placeholders only at the top level of
profile params/chat_template_kwargs and to look raw entries up by their
unresolved name, so nested placeholders and placeholder names leaked resolved
secret values into state.json. defaults/task text settings were also
stringified (booleans, lists, numbers) instead of failing closed.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_SRC = str(Path(__file__).resolve().parents[1])
if not sys.path or sys.path[0] != _SRC:
    sys.path.insert(0, _SRC)

from autopilot.core.errors import ConfigError
from autopilot.core.registry import parse_registry_mapping
from autopilot.providers.profiles import parse_profiles
from autopilot.providers.registry import ProviderRegistry, ProviderSpec


class SecretProjectionR23Tests(unittest.TestCase):
    def test_provider_name_placeholder_masks_resolved_base_url(self):
        registry = ProviderRegistry.from_config(
            {
                "providers": [
                    {
                        "name": "{env:PROVIDER_NAME}",
                        "base_url": "http://127.0.0.1:9000/v1?token={env:TOKEN}",
                        "api_key_env": "API_KEY",
                    }
                ]
            },
            env={"PROVIDER_NAME": "provider-a", "TOKEN": "TOKEN_IN_URL_777"},
        )
        public = registry.all()[0].to_public_dict()
        self.assertEqual(
            public["base_url"],
            "http://127.0.0.1:9000/v1?token={env:TOKEN}",
        )
        self.assertNotIn("TOKEN_IN_URL_777", str(public))

    def test_profile_nested_params_and_template_do_not_leak(self):
        secret = "NESTED_SECRET_987"
        profiles = parse_profiles(
            {
                "profiles": {
                    "profile-a": {
                        "model": "m",
                        "source": "test",
                        "scoped": True,
                        "params": {
                            "nested": {"tok": "{env:SECRET}"},
                            "tags": ["{env:SECRET}"],
                        },
                        "chat_template_kwargs": {
                            "nested2": {"a": "{env:SECRET}"}
                        },
                    }
                }
            },
            env={"SECRET": secret},
        )
        public = profiles["profile-a"].to_public_dict()
        self.assertEqual(
            public["params"],
            {"nested": {"tok": "{env:SECRET}"}, "tags": ["{env:SECRET}"]},
        )
        self.assertEqual(
            public["chat_template_kwargs"],
            {"nested2": {"a": "{env:SECRET}"}},
        )
        self.assertNotIn(secret, str(public))

    def test_list_profile_with_placeholder_name_masks_nested(self):
        secret = "LIST_SECRET_555"
        profiles = parse_profiles(
            {
                "profiles": [
                    {
                        "name": "{env:PROFILE_NAME}",
                        "model": "m",
                        "source": "test",
                        "scoped": True,
                        "params": {"nested": {"tok": "{env:SECRET}"}},
                    }
                ]
            },
            env={"PROFILE_NAME": "profile-x", "SECRET": secret},
        )
        self.assertIn("profile-x", profiles)
        public = profiles["profile-x"].to_public_dict()
        self.assertEqual(
            public["params"], {"nested": {"tok": "{env:SECRET}"}}
        )
        self.assertNotIn(secret, str(public))

    def test_non_string_compatibility_notes_rejected(self):
        with self.assertRaises(ConfigError):
            ProviderRegistry.from_config(
                {
                    "providers": [
                        {
                            "name": "p",
                            "base_url": "http://h/v1",
                            "compatibility_notes": {"details": "{env:SEC}"},
                        }
                    ]
                },
                env={"SEC": "NOTES_SECRET_321"},
            )

    def test_programmatic_non_string_compatibility_notes_rejected(self):
        with self.assertRaises(ConfigError):
            ProviderRegistry().register(
                ProviderSpec(
                    name="p",
                    compatibility_notes={"details": "not a string"},  # type: ignore[arg-type]
                )
            )


class RegistryTextValidationR23Tests(unittest.TestCase):
    def _reject(self, data: dict, expected_fragment: str) -> None:
        with self.assertRaises(ConfigError) as ctx:
            parse_registry_mapping(data)
        self.assertIn(expected_fragment, str(ctx.exception))

    def test_defaults_non_string_text_settings_rejected(self):
        self._reject(
            {"version": 2, "defaults": {"model": ["m1"]}, "tasks": [{"id": "a"}]},
            "defaults: model must be a string",
        )
        self._reject(
            {"version": 2, "defaults": {"repo": ["a"]}, "tasks": [{"id": "a"}]},
            "defaults: repo must be a string",
        )
        self._reject(
            {"version": 2, "defaults": {"branch": True}, "tasks": [{"id": "a"}]},
            "defaults: branch must be a string",
        )
        self._reject(
            {"version": 2, "defaults": {"harness": 7}, "tasks": [{"id": "a"}]},
            "defaults: harness must be a string",
        )

    def test_task_non_string_text_settings_rejected(self):
        self._reject(
            {"version": 2, "tasks": [{"id": "a", "repo": ["a", "b"]}]},
            "task a: repo must be a string",
        )
        self._reject(
            {"version": 2, "tasks": [{"id": "a", "model": ["m1", "m2"]}]},
            "task a: model must be a string",
        )
        self._reject(
            {"version": 2, "tasks": [{"id": "a", "branch": True}]},
            "task a: branch must be a string",
        )
        self._reject(
            {"version": 2, "tasks": [{"id": "a", "harness": 5}]},
            "task a: harness must be a string",
        )
        self._reject(
            {"version": 2, "tasks": [{"id": "a", "fallback_model": True}]},
            "task a: fallback_model must be a string",
        )

    def test_valid_string_settings_still_including_numeric_looking(self):
        registry = parse_registry_mapping(
            {
                "version": 2,
                "defaults": {
                    "model": "2024",
                    "repo": "123",
                    "branch": "main2",
                    "harness": "h2",
                    "fallback_model": "fb0",
                },
                "tasks": [{"id": "a"}],
            }
        )
        task = registry.tasks[0]
        self.assertEqual(task.model, "2024")
        self.assertEqual(task.repo, "123")
        self.assertEqual(task.branch, "main2")
        self.assertEqual(task.harness, "h2")
        self.assertEqual(task.fallback_model, "fb0")

    def test_stop_after_keeps_numeric_ids_and_rejects_container_and_bool(self):
        numeric = parse_registry_mapping(
            {"version": 2, "defaults": {"stop_after": 3}, "tasks": [{"id": "3"}]}
        )
        self.assertEqual(numeric.stop_after, "3")
        spaced = parse_registry_mapping(
            {
                "version": 2,
                "defaults": {"stop_after": "  t1  "},
                "tasks": [{"id": "t1"}],
            }
        )
        self.assertEqual(spaced.stop_after, "t1")
        for bad in ([1], {"task": "1"}, True, 1.5):
            with self.assertRaises(ConfigError):
                parse_registry_mapping(
                    {
                        "version": 2,
                        "defaults": {"stop_after": bad},
                        "tasks": [{"id": "a"}],
                    }
                )


if __name__ == "__main__":
    unittest.main()