# SPDX-License-Identifier: Apache-2.0
"""Regression tests: stall/stop_after config semantics that used to be ignored.

Round 5/6 endless fixes: these settings were accepted (or even validated)
but silently dropped, so an operator asking for a stall policy or a boundary
got the default instead:

- endless-level ``stall_policy``/``stall_action``/``stall_seconds``/
  ``stall_windows`` (validated into ``EndlessConfig.extra`` but never read by
  ``resolve_round_spec``);
- repo-entry ``stall_action`` (promised in PRODUCT_QUICKSTART but ignored by
  ``resolve_round_spec``, and not validated at parse time);
- repo-entry ``stall_seconds``/``stall_windows`` (promised for repo entries
  but silently coerced to ``None`` on malformed values, so they fell back to
  the endless/defaults policy instead of failing closed);
- ``defaults.stall_action`` (parked in ``defaults.extra``, never read);
- ``defaults.stop_after`` (parked in ``defaults.extra``, never read).

Round 8 continued the same sweep for the other repo-entry keys honored by
``resolve_round_spec``: ``retries``, ``commit_required``, and
``verify_timeout_seconds`` were read but never validated at parse time, so
malformed values were silently coerced (``retries: "many"`` -> 0,
``retries: -2`` -> clamped to 0, ``commit_required: "banana"`` -> the
default, ``verify_timeout_seconds: true`` -> 1.0) instead of failing closed
like the same keys at task, defaults, and endless level.

Precedence now matches the rest of the registry: repo entry > endless level >
defaults, and for the boundary: top-level > task-level > defaults.

Plan section: 4 (registry format, defaults, stop_after boundary, endless).
"""

from __future__ import annotations

import copy
import math
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = str(Path(__file__).resolve().parents[1])
if not sys.path or sys.path[0] != _SRC:
    sys.path.insert(0, _SRC)

from autopilot.core.errors import ConfigError
from autopilot.core.queue import Queue
from autopilot.core.registry import parse_registry_mapping
from autopilot.supervisor.endless import resolve_round_spec

_WEIRD_VALUES = [
    None,
    True,
    False,
    0,
    -1,
    1.5,
    float("nan"),
    float("inf"),
    "",
    " ",
    "x",
    "wait",
    [],
    [1],
    {},
    {"a": 1},
]


def _endless_registry(**endless_extra: object) -> dict:
    data = {
        "version": 2,
        "tasks": [],
        "endless": {
            "enabled": True,
            "model": "provider-a/model-a",
            "repos": [{"repo": "."}],
            **endless_extra,
        },
    }
    return data


def _resolve(data: dict, *, round_number: int = 1, defaults: dict | None = None):
    if defaults is not None:
        data = copy.deepcopy(data)
        data["defaults"] = defaults
    registry = parse_registry_mapping(data)
    with tempfile.TemporaryDirectory() as tmp:
        spec = resolve_round_spec(
            registry.endless,
            round_number=round_number,
            state_dir=Path(tmp),
            defaults=registry.defaults,
        )
    return registry, spec


class DefaultsStallActionAliasTests(unittest.TestCase):
    def test_defaults_stall_action_aliases_stall_policy_for_tasks(self):
        registry = parse_registry_mapping(
            {
                "version": 2,
                "defaults": {"stall_action": "wait"},
                "tasks": [{"id": "a"}],
            }
        )
        self.assertEqual(registry.defaults.stall_policy, "wait")
        # Tasks inherit the aliased default through the merged stall_policy.
        self.assertEqual(registry.get("a").stall_policy, "wait")
        # The alias is consumed, not parked in defaults.extra.
        self.assertNotIn("stall_action", registry.defaults.extra)

    def test_defaults_stall_policy_wins_over_stall_action(self):
        registry = parse_registry_mapping(
            {
                "version": 2,
                "defaults": {"stall_policy": "end_run", "stall_action": "wait"},
                "tasks": [{"id": "a"}],
            }
        )
        self.assertEqual(registry.defaults.stall_policy, "end_run")

    def test_defaults_blank_stall_policy_falls_through_to_stall_action(self):
        registry = parse_registry_mapping(
            {
                "version": 2,
                "defaults": {"stall_policy": "  ", "stall_action": "wait"},
                "tasks": [{"id": "a"}],
            }
        )
        self.assertEqual(registry.defaults.stall_policy, "wait")

    def test_defaults_stall_action_invalid_rejected(self):
        with self.assertRaises(ConfigError) as ctx:
            parse_registry_mapping(
                {
                    "version": 2,
                    "defaults": {"stall_action": "bogus"},
                    "tasks": [{"id": "a"}],
                }
            )
        self.assertIn("stall_action", str(ctx.exception))


class DefaultsStopAfterTests(unittest.TestCase):
    def test_defaults_stop_after_applies_when_no_other_source(self):
        registry = parse_registry_mapping(
            {
                "version": 2,
                "defaults": {"stop_after": "b"},
                "tasks": [{"id": "a"}, {"id": "b"}],
            }
        )
        self.assertEqual(registry.stop_after, "b")
        self.assertEqual(registry.defaults.stop_after, "b")
        self.assertNotIn("stop_after", registry.defaults.extra)

    def test_top_level_stop_after_wins_over_defaults(self):
        registry = parse_registry_mapping(
            {
                "version": 2,
                "stop_after": "a",
                "defaults": {"stop_after": "b"},
                "tasks": [{"id": "a"}, {"id": "b"}],
            }
        )
        self.assertEqual(registry.stop_after, "a")

    def test_task_level_stop_after_wins_over_defaults(self):
        registry = parse_registry_mapping(
            {
                "version": 2,
                "defaults": {"stop_after": "b"},
                "tasks": [{"id": "a", "stop_after": "a"}, {"id": "b"}],
            }
        )
        self.assertEqual(registry.stop_after, "a")

    def test_defaults_stop_after_unknown_id_rejected(self):
        with self.assertRaises(ConfigError) as ctx:
            parse_registry_mapping(
                {
                    "version": 2,
                    "defaults": {"stop_after": "nope"},
                    "tasks": [{"id": "a"}],
                }
            )
        self.assertIn("nope", str(ctx.exception))

    def test_defaults_stop_after_blank_ignored(self):
        for blank in ("", "   ", None):
            with self.subTest(blank=blank):
                registry = parse_registry_mapping(
                    {
                        "version": 2,
                        "defaults": {"stop_after": blank},
                        "tasks": [{"id": "a"}],
                    }
                )
                self.assertIsNone(registry.stop_after)
                self.assertIsNone(registry.defaults.stop_after)

    def test_queue_from_registry_uses_defaults_stop_after(self):
        queue = Queue.from_registry(
            {
                "version": 2,
                "defaults": {"stop_after": "b"},
                "tasks": [{"id": "a"}, {"id": "b"}],
            }
        )
        self.assertEqual(queue.stop_after, "b")


class EndlessStallChainTests(unittest.TestCase):
    def test_endless_stall_policy_reaches_round_spec_and_task(self):
        registry, spec = _resolve(_endless_registry(stall_policy="wait"))
        self.assertEqual(spec.stall_policy, "wait")
        self.assertEqual(spec.to_task().stall_policy, "wait")
        # The setting stays visible in the endless snapshot projection.
        self.assertEqual(registry.endless.to_dict()["stall_policy"], "wait")

    def test_endless_stall_action_alias_reaches_round_spec(self):
        _, spec = _resolve(_endless_registry(stall_action="end_run"))
        self.assertEqual(spec.stall_policy, "end_run")

    def test_repo_entry_stall_policy_wins_over_endless(self):
        data = _endless_registry(stall_policy="wait")
        data["endless"]["repos"][0]["stall_policy"] = "end_run"
        _, spec = _resolve(data)
        self.assertEqual(spec.stall_policy, "end_run")

    def test_repo_entry_stall_action_reaches_round_spec(self):
        # PRODUCT_QUICKSTART promises repo entries accept stall_policy/stall_action;
        # only stall_policy was read, so repo-level stall_action silently fell
        # back to the endless-level policy.
        data = _endless_registry(stall_policy="wait")
        data["endless"]["repos"][0]["stall_action"] = "end_run"
        _, spec = _resolve(data)
        self.assertEqual(spec.stall_policy, "end_run")

    def test_repo_entry_stall_policy_beats_repo_stall_action(self):
        data = _endless_registry()
        entry = data["endless"]["repos"][0]
        entry["stall_action"] = "end_run"
        entry["stall_policy"] = "wait"
        _, spec = _resolve(data)
        self.assertEqual(spec.stall_policy, "wait")

    def test_repo_entry_stall_action_invalid_rejected_at_parse(self):
        # Same fail-closed rule as task-level stall_action: an invalid alias must
        # be a configuration error, not a silent fallback to a lower policy.
        data = _endless_registry()
        data["endless"]["repos"][0]["stall_action"] = "bogus"
        with self.assertRaises(ConfigError) as ctx:
            _resolve(data)
        self.assertIn("stall_action", str(ctx.exception))

    def test_endless_stall_policy_wins_over_defaults(self):
        _, spec = _resolve(
            _endless_registry(stall_policy="wait"),
            defaults={"stall_policy": "end_run"},
        )
        self.assertEqual(spec.stall_policy, "wait")

    def test_defaults_stall_policy_still_reaches_round_spec(self):
        _, spec = _resolve(_endless_registry(), defaults={"stall_policy": "wait"})
        self.assertEqual(spec.stall_policy, "wait")

    def test_endless_stall_seconds_and_windows_reach_spec(self):
        _, spec = _resolve(
            _endless_registry(stall_seconds=90, stall_windows=3)
        )
        self.assertEqual(spec.stall_seconds, 90.0)
        self.assertEqual(spec.stall_windows, 3)

    def test_repo_stall_seconds_wins_over_endless(self):
        data = _endless_registry(stall_seconds=90, stall_windows=3)
        data["endless"]["repos"][0]["stall_seconds"] = 5
        _, spec = _resolve(data)
        self.assertEqual(spec.stall_seconds, 5.0)
        self.assertEqual(spec.stall_windows, 3)

    def test_endless_stall_seconds_zero_is_honored_not_replaced(self):
        # 0 disables stall detection; it must not fall back to the 3600 default.
        _, spec = _resolve(_endless_registry(stall_seconds=0))
        self.assertEqual(spec.stall_seconds, 0.0)

    def test_endless_invalid_stall_seconds_rejected_at_parse(self):
        for bad in ("abc", " ", -5, -0.5, float("nan"), float("inf"), True, [], [1], {}, {"a": 1}):
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(ConfigError):
                    _resolve(_endless_registry(stall_seconds=bad))

    def test_endless_invalid_stall_windows_rejected_at_parse(self):
        for bad in (0, -1, 1.5, True, "x", [], [1], {}, {"a": 1}):
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(ConfigError):
                    _resolve(_endless_registry(stall_windows=bad))

    def test_endless_valid_string_numbers_accepted(self):
        # YAML sometimes yields quoted numbers; they behave like task-level ones.
        _, spec = _resolve(_endless_registry(stall_seconds="90", stall_windows="3"))
        self.assertEqual(spec.stall_seconds, 90.0)
        self.assertEqual(spec.stall_windows, 3)

    def test_endless_stall_policy_invalid_rejected(self):
        with self.assertRaises(ConfigError):
            _resolve(_endless_registry(stall_policy="bogus"))
        with self.assertRaises(ConfigError):
            _resolve(_endless_registry(stall_action="bogus"))

    def test_endless_stall_fuzz_never_raises_unhandled(self):
        for field in ("stall_seconds", "stall_windows", "stall_policy", "stall_action"):
            for value in _WEIRD_VALUES:
                with self.subTest(field=field, value=repr(value)):
                    try:
                        _resolve(_endless_registry(**{field: value}))
                    except ConfigError:
                        pass
                    except Exception as exc:  # pragma: no cover - failure detail
                        self.fail(
                            f"unhandled {exc.__class__.__name__} for "
                            f"endless {field}={value!r}: {exc}"
                        )

    def test_endless_round_spec_without_stall_settings_uses_defaults(self):
        # Regression guard: repos that set none of the new keys keep the
        # documented defaults (3600s window, policy None -> runner default).
        registry, spec = _resolve(_endless_registry())
        self.assertIsNone(spec.stall_policy)
        self.assertEqual(spec.stall_seconds, 3600.0)
        self.assertIsNone(spec.stall_windows)
        self.assertTrue(math.isfinite(spec.stall_seconds))


class EndlessRepoStallValidationTests(unittest.TestCase):
    def _repo_registry(self, **repo_extra):
        data = _endless_registry()
        data["endless"]["repos"][0].update(repo_extra)
        return data

    def test_repo_stall_seconds_malformed_rejected_at_parse(self):
        for bad in (
            "abc",
            " ",
            -5,
            -0.5,
            float("nan"),
            float("inf"),
            True,
            [],
            [1],
            {},
            {"a": 1},
        ):
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(ConfigError):
                    _resolve(self._repo_registry(stall_seconds=bad))

    def test_repo_stall_windows_malformed_rejected_at_parse(self):
        for bad in (0, -1, 1.5, True, "x", [], [1], {}, {"a": 1}):
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(ConfigError):
                    _resolve(self._repo_registry(stall_windows=bad))

    def test_repo_stall_seconds_zero_honored_not_replaced(self):
        # 0 disables repo-level detection; it must not fall back to the
        # endless/defaults window (regression: silent coercion to None).
        data = _endless_registry(stall_seconds=90)
        data["endless"]["repos"][0]["stall_seconds"] = 0
        _, spec = _resolve(data)
        self.assertEqual(spec.stall_seconds, 0.0)

    def test_repo_stall_windows_reaches_spec(self):
        data = _endless_registry(stall_seconds=90, stall_windows=3)
        data["endless"]["repos"][0]["stall_windows"] = 2
        _, spec = _resolve(data)
        self.assertEqual(spec.stall_seconds, 90.0)
        self.assertEqual(spec.stall_windows, 2)

    def test_repo_valid_string_numbers_accepted(self):
        _, spec = _resolve(
            self._repo_registry(stall_seconds="45", stall_windows="2")
        )
        self.assertEqual(spec.stall_seconds, 45.0)
        self.assertEqual(spec.stall_windows, 2)

    def test_invalid_repo_stall_values_raise_in_resolve_even_without_parse(self):
        # Defense in depth: a programmatic EndlessConfig must not silently fall
        # back to a lower-precedence stall setting on malformed repo values.
        registry = parse_registry_mapping(_endless_registry())
        registry.endless.repos[0]["stall_seconds"] = "bogus"
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                resolve_round_spec(
                    registry.endless,
                    round_number=1,
                    state_dir=Path(tmp),
                    defaults=registry.defaults,
                )


class EndlessRepoPolicyValidationTests(unittest.TestCase):
    """Repo entries honor retries/commit_required/verify_timeout_seconds.

    These keys were read by ``resolve_round_spec`` but never validated at
    parse time, so malformed values were silently coerced (``retries:
    "many"`` -> 0, ``retries: -2`` -> clamped to 0, ``commit_required:
    "banana"`` -> the default, ``verify_timeout_seconds: true`` -> 1.0)
    instead of failing closed like the same keys at task, defaults, and
    endless level. Explicit ``null`` keeps falling through to the
    endless/defaults setting.
    """

    def _repo_registry(self, **repo_extra):
        data = _endless_registry()
        data["endless"]["repos"][0].update(repo_extra)
        return data

    def test_repo_retries_malformed_rejected_at_parse(self):
        for bad in ("many", " ", "", -1, -2, 1.5, True, [], [1], {}, {"a": 1}):
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(ConfigError):
                    _resolve(
                        self._repo_registry(retries=bad),
                        defaults={"retries": 3},
                    )

    def test_repo_retries_valid_values_reach_spec(self):
        _, spec = _resolve(
            self._repo_registry(retries="2"), defaults={"retries": 3}
        )
        self.assertEqual(spec.retries, 2)
        # 0 disables retries; it must not fall back to the defaults budget.
        _, spec = _resolve(self._repo_registry(retries=0), defaults={"retries": 3})
        self.assertEqual(spec.retries, 0)
        # Explicit null keeps falling through to the defaults budget.
        _, spec = _resolve(
            self._repo_registry(retries=None), defaults={"retries": 3}
        )
        self.assertEqual(spec.retries, 3)

    def test_repo_commit_required_malformed_rejected_at_parse(self):
        for bad in ("banana", "x", [], [1], {}, {"a": 1}):
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(ConfigError):
                    _resolve(self._repo_registry(commit_required=bad))

    def test_repo_commit_required_valid_values_reach_spec(self):
        _, spec = _resolve(self._repo_registry(commit_required="yes"))
        self.assertTrue(spec.commit_required)
        _, spec = _resolve(self._repo_registry(commit_required="off"))
        self.assertFalse(spec.commit_required)
        _, spec = _resolve(self._repo_registry(commit_required=1))
        self.assertTrue(spec.commit_required)
        _, spec = _resolve(self._repo_registry(commit_required=0))
        self.assertFalse(spec.commit_required)
        # Explicit null keeps falling through to the defaults setting.
        _, spec = _resolve(
            self._repo_registry(commit_required=None),
            defaults={"commit_required": True},
        )
        self.assertTrue(spec.commit_required)

    def test_repo_verify_timeout_malformed_rejected_at_parse(self):
        for bad in (
            True,
            False,
            0,
            -1,
            "abc",
            "",
            float("nan"),
            float("inf"),
            [],
            {},
        ):
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(ConfigError):
                    _resolve(self._repo_registry(verify_timeout_seconds=bad))

    def test_repo_verify_timeout_valid_values_reach_spec(self):
        _, spec = _resolve(
            self._repo_registry(verify_timeout_seconds="12"),
            defaults={"verify_timeout_seconds": 30},
        )
        self.assertEqual(spec.verify_timeout_seconds, 12.0)
        # Explicit null keeps falling through to the defaults budget.
        _, spec = _resolve(
            self._repo_registry(verify_timeout_seconds=None),
            defaults={"verify_timeout_seconds": 30},
        )
        self.assertEqual(spec.verify_timeout_seconds, 30.0)

    def test_programmatic_bad_repo_policy_values_raise_in_resolve(self):
        # Defense in depth: a programmatic EndlessConfig must not silently
        # coerce malformed repo policy values either.
        for field, bad in (
            ("retries", "many"),
            ("retries", -2),
            ("commit_required", "banana"),
            ("verify_timeout_seconds", True),
            ("verify_timeout_seconds", float("inf")),
        ):
            registry = parse_registry_mapping(_endless_registry())
            registry.endless.repos[0][field] = bad
            with self.subTest(field=field, bad=repr(bad)):
                with tempfile.TemporaryDirectory() as tmp:
                    with self.assertRaises(ConfigError):
                        resolve_round_spec(
                            registry.endless,
                            round_number=1,
                            state_dir=Path(tmp),
                            defaults=registry.defaults,
                        )


if __name__ == "__main__":
    unittest.main()
