# SPDX-License-Identifier: Apache-2.0
"""Provider registry/model-profile loading, env placeholders, model chains.

Plan section: 6 (BYOK provider ecosystem, env-only secrets, placeholders) and
section 4 (model profiles with source attribution, per-task fallback chains).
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
from autopilot.providers.config import (
    load_model_profiles_file,
    load_provider_registry,
    provider_statuses,
)
from autopilot.providers.profiles import build_model_chain, parse_profiles
from autopilot.providers.registry import ProviderRegistry


class ProviderWiringTests(unittest.TestCase):
    def test_registry_load_resolves_env_placeholders_and_statuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "providers.json"
            path.write_text(
                json.dumps(
                    {
                        "providers": [
                            {
                                "name": "provider-a",
                                "base_url": "http://{env:PROVIDER_HOST}:9000/v1",
                                "api_key_env": "PROVIDER_A_KEY",
                                "default_model_profile": "profile-a",
                            },
                            {
                                "name": "local-b",
                                "base_url": "http://127.0.0.1:11434/v1",
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )
            env = {"PROVIDER_HOST": "127.0.0.1", "PROVIDER_A_KEY": "secret-value"}
            registry = load_provider_registry(path, env=env)
            self.assertEqual(
                registry.get("provider-a").base_url, "http://127.0.0.1:9000/v1"
            )
            rows = {row["name"]: row for row in provider_statuses(registry, env=env)}
            self.assertEqual(rows["provider-a"]["status"], "configured")
            self.assertEqual(rows["local-b"]["status"], "no_key_required")
            self.assertNotIn("secret-value", json.dumps(rows))
            self.assertNotIn(
                "secret-value",
                json.dumps(registry.get("provider-a").to_public_dict()),
            )
            missing = {
                row["name"]: row for row in provider_statuses(registry, env={})
            }
            self.assertEqual(missing["provider-a"]["status"], "missing_key")

    def test_missing_placeholder_env_is_config_error_without_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "providers.json"
            path.write_text(
                json.dumps(
                    {
                        "providers": [
                            {
                                "name": "provider-a",
                                "base_url": "http://{env:UNSET_HOST}/v1",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError) as ctx:
                load_provider_registry(path, env={})
            self.assertIn("UNSET_HOST", str(ctx.exception))

    def test_inline_secret_still_rejected_with_placeholders(self):
        with self.assertRaises(ConfigError):
            ProviderRegistry.from_config(
                {
                    "providers": [
                        {
                            "name": "provider-a",
                            "api_key": "{env:PROVIDER_A_KEY}",
                        }
                    ]
                },
                env={"PROVIDER_A_KEY": "secret-value"},
            )

    def test_model_profiles_load_resolves_placeholders_and_chain(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "model_profiles.json"
            path.write_text(
                json.dumps(
                    {
                        "profiles": {
                            "profile-a": {
                                "model": "provider-a/model-a",
                                "source": "vendor documentation",
                                "provider": "provider-a",
                                "notes": "verified on {env:PROFILE_HOST}",
                                "fallback": ["provider-a/model-b"],
                            },
                            "profile-b": {
                                "model": "provider-b/model-c",
                                "source": "provider metadata",
                            },
                        }
                    }
                ),
                encoding="utf-8",
            )
            profiles = load_model_profiles_file(
                path, env={"PROFILE_HOST": "local"}
            )
            self.assertEqual(profiles["profile-a"].notes, "verified on local")
            self.assertEqual(profiles["profile-a"].source, "vendor documentation")
            self.assertEqual(profiles["profile-a"].fallback, ("provider-a/model-b",))
            chain = build_model_chain(
                "profile-a", "profile-b, provider-a/model-b", profiles
            )
            self.assertEqual(
                [choice.model for choice in chain],
                [
                    "provider-a/model-a",
                    "provider-a/model-b",
                    "provider-b/model-c",
                ],
            )
            self.assertEqual(chain[0].profile, "profile-a")
            self.assertEqual(chain[0].source, "vendor documentation")
            self.assertEqual(chain[2].source, "provider metadata")
            self.assertEqual(chain[1].source, "task registry")

    def test_profile_source_attribution_still_required(self):
        with self.assertRaises(ConfigError):
            parse_profiles(
                {
                    "profiles": {
                        "bad": {
                            "model": "provider-a/model-a",
                            "notes": "{env:NOTE}",
                        }
                    }
                },
                env={"NOTE": "x"},
            )
        with self.assertRaises(ConfigError):
            parse_profiles(
                {
                    "profiles": {
                        "bad": {
                            "model": "provider-a/model-a",
                            "source": "user report",
                            "notes": "{env:MISSING_NOTE}",
                        }
                    }
                },
                env={},
            )


if __name__ == "__main__":
    unittest.main()
