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

Round 10 finished the sweep for the remaining documented repo-entry overrides:
``verify_commands``, ``harness``, ``model``, ``branch``, ``verify``, and
``fallback_model``. Previously these were silently coerced or stringified
(``verify_commands: 123`` dropped to the base commands, ``harness: {"a": 1}``
became its repr, ``fallback_model: 123`` became "123", ``verify: "banana"``
reached the task as a truthy string) instead of failing closed at parse time.
They are also re-validated in ``resolve_round_spec`` so a programmatically
built ``EndlessConfig`` cannot bypass the parser. Explicit ``null`` remains
the documented unset sentinel: it still falls through repo > endless > defaults.

Precedence now matches the rest of the registry: repo entry > endless level >
defaults, and for the boundary: top-level > task-level > defaults.

Round 12 extended the fail-closed sweep to values that were silently
stringified instead of validated: endless-level `model`/`harness` (mappings,
lists, numbers, bools), each repo entry's `repo` path (numbers, bools,
containers, empty/whitespace, and string entries that are empty/whitespace),
and a per-theme `model`. Programmatic `EndlessConfig` resolution rejects the
same values, so a programmatic config cannot bypass the parser.

Plan section: 4 (registry format, defaults, stop_after boundary, endless).
"""

from __future__ import annotations

import copy
import math
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

_SRC = str(Path(__file__).resolve().parents[1])
if not sys.path or sys.path[0] != _SRC:
    sys.path.insert(0, _SRC)

from autopilot.core.errors import ConfigError
from autopilot.core.queue import Queue
from autopilot.core.registry import (
    EndlessConfig,
    parse_registry_mapping,
)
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


class EndlessProgrammaticStallPolicyTests(unittest.TestCase):
    """Programmatic stall policy values must match YAML load-time validation.

    ``resolve_round_spec`` reads repo-entry and ``EndlessConfig.extra`` stall
    values without the normalization the YAML parser applies. Round 18 closed
    that bypass: ``None``/blank text is the unset sentinel and falls through
    repo entry > endless level > defaults, while numbers, booleans, containers,
    and unknown names are ConfigError instead of silently selecting a lower
    tier or letting ``parse_stall_policy`` substitute its ``stop_process_group``
    default. Previously a blank repo policy reached the round spec raw and was
    later treated as ``stop_process_group`` at use time, and 0/False fell
    through to the endless/defaults policy.
    """

    def _resolve_programmatic(
        self,
        *,
        repo_extra: dict | None = None,
        endless_extra: dict | None = None,
        defaults_policy: str = "end_run",
    ):
        registry = parse_registry_mapping(_endless_registry())
        registry.endless.repos[0].update(repo_extra or {})
        registry.endless.extra.update(endless_extra or {})
        defaults = replace(registry.defaults, stall_policy=defaults_policy)
        with tempfile.TemporaryDirectory() as tmp:
            return resolve_round_spec(
                registry.endless,
                round_number=1,
                state_dir=Path(tmp),
                defaults=defaults,
            )

    def test_blank_repo_policy_falls_through_to_endless_policy(self):
        spec = self._resolve_programmatic(
            repo_extra={"stall_policy": "   "},
            endless_extra={"stall_policy": "wait"},
        )
        self.assertEqual(spec.stall_policy, "wait")

    def test_blank_endless_policy_falls_through_to_defaults(self):
        spec = self._resolve_programmatic(
            endless_extra={"stall_policy": "  "}, defaults_policy="wait"
        )
        self.assertEqual(spec.stall_policy, "wait")

    def test_blank_repo_policy_falls_through_to_repo_action_alias(self):
        spec = self._resolve_programmatic(
            repo_extra={"stall_policy": "", "stall_action": "stop"},
            endless_extra={"stall_policy": "end_run"},
        )
        self.assertEqual(spec.stall_policy, "stop")

    def test_precedence_and_none_sentinel_unchanged(self):
        # repo policy > endless action > defaults, and explicit None is unset.
        spec = self._resolve_programmatic(
            repo_extra={"stall_policy": "wait"},
            endless_extra={"stall_action": "end_run"},
            defaults_policy="end_run",
        )
        self.assertEqual(spec.stall_policy, "wait")
        spec = self._resolve_programmatic(
            repo_extra={"stall_policy": None},
            endless_extra={"stall_policy": "wait"},
            defaults_policy="end_run",
        )
        self.assertEqual(spec.stall_policy, "wait")

    def test_programmatic_non_string_stall_policy_rejected(self):
        for bad in (0, False, 0.0, [], [1], {}, {"a": 1}, "bogus"):
            for source in ("repo", "endless"):
                with self.subTest(source=source, bad=repr(bad)):
                    with tempfile.TemporaryDirectory() as tmp:
                        registry = parse_registry_mapping(_endless_registry())
                        if source == "repo":
                            registry.endless.repos[0]["stall_policy"] = bad
                        else:
                            registry.endless.extra["stall_policy"] = bad
                        with self.assertRaises(ConfigError):
                            resolve_round_spec(
                                registry.endless,
                                round_number=1,
                                state_dir=Path(tmp),
                                defaults=replace(
                                    registry.defaults, stall_policy="end_run"
                                ),
                            )

    def test_yaml_parser_still_rejects_non_string_stall_policy(self):
        # Parity guard: YAML has always rejected 0/False/containers/unknown
        # names at the endless level and for repo entries.
        for source in ("endless", "repo"):
            for bad in (0, False, 0.0, [], [1], {}, {"a": 1}, "bogus"):
                with self.subTest(source=source, bad=repr(bad)):
                    data = _endless_registry()
                    if source == "endless":
                        data["endless"]["stall_policy"] = bad
                    else:
                        data["endless"]["repos"][0]["stall_policy"] = bad
                    with self.assertRaises(ConfigError):
                        _resolve(data)


class EndlessProgrammaticExtraTypeTests(unittest.TestCase):
    """Round 20: non-mapping programmatic ``extra`` must fail closed.

    ``resolve_round_spec`` read its stall overrides through a coerced copy of
    ``extra`` while ``_resolve_endless_models`` indexed ``extra`` directly, so
    a non-mapping object raised a bare TypeError while a string/list could
    silently drop endless-level models or treat arbitrary list items as keys.
    Parsed configs always carry a mapping; programmatic configs now hit one
    fail-closed check before any override is read, and valid mappings still
    resolve the models rotation and stall policy.
    """

    def _programmatic(self, extra):
        return EndlessConfig(
            enabled=True,
            model="base-m",
            repos=({"repo": "."},),
            extra=extra,
        )

    def test_non_mapping_extra_rejected_with_actionable_error(self):
        for bad in (5, False, "oops", ["models"], None, object()):
            with self.subTest(extra=repr(bad)):
                with tempfile.TemporaryDirectory() as tmp:
                    with self.assertRaises(ConfigError) as ctx:
                        resolve_round_spec(
                            self._programmatic(bad),
                            round_number=1,
                            state_dir=Path(tmp),
                        )
                    self.assertIn("extra", str(ctx.exception))

    def test_mapping_extra_still_resolves_models_and_stall_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec = resolve_round_spec(
                self._programmatic(
                    extra={"models": ["p1", "p2"], "stall_policy": "wait"}
                ),
                round_number=2,
                state_dir=Path(tmp),
            )
        self.assertEqual(spec.model, "p2")
        self.assertEqual(spec.stall_policy, "wait")


class EndlessRepoOverrideValidationTests(unittest.TestCase):
    """Repo entries override model/branch/harness/verify_commands/verify/fallback_model.

    PRODUCT_QUICKSTART promises these repo entries override the endless level,
    which in turn overrides defaults. Round 10 validates them at parse time so
    malformed values fail closed instead of being silently coerced or
    stringified (``verify_commands: 123`` used to drop to the base commands,
    ``harness: {"a": 1}`` used to become its repr, ``fallback_model: 123``
    became "123", ``verify: "banana"`` reached the task as a truthy string).

    Boolean policy keys (``verify``/``commit_required``): explicit ``None`` is
    unset, while ``False``/0 are values. Text and command overrides
    (``model``/``branch``/``harness``/``fallback_model``/
    ``verify_commands``): explicit ``None`` and empty strings/lists are unset
    and fall through repo > endless > defaults; anything else malformed is an
    error.
    """

    def _repo_registry(self, **repo_extra):
        data = _endless_registry()
        data["endless"]["repos"][0].update(repo_extra)
        return data

    def _policy_endless_registry(self, **repo_extra):
        data = _endless_registry()
        data.setdefault("defaults", {})
        data["endless"].update(
            {
                "verify": False,
                "commit_required": False,
                "retries": 7,
                "verify_commands": ["endless-cmd"],
                "harness": "endless-harness",
            }
        )
        data["endless"]["repos"][0].update(repo_extra)
        return data

    def test_repo_text_and_command_overrides_malformed_rejected_at_parse(self):
        cases = {
            "verify_commands": (
                123,
                True,
                {"a": 1},
                ["ok", {"a": 1}],
                ["ok", ["nested"]],
            ),
            "harness": ({"a": 1}, [1], 123, True, False, ["other"]),
            "fallback_model": ({"a": 1}, [1], 123, True, False),
            "verify": ("banana", "yes please", 123, [], {}, ["one"]),
            "model": ({"a": 1}, [1], 123, True, False),
            "branch": ({"a": 1}, [1], 123, True, False),
        }
        for field, bad_values in cases.items():
            for bad in bad_values:
                with self.subTest(field=field, bad=repr(bad)):
                    with self.assertRaises(ConfigError):
                        _resolve(self._repo_registry(**{field: bad}))

    def test_repo_text_and_command_overrides_valid_reach_spec(self):
        _, spec = _resolve(
            self._repo_registry(
                verify_commands=["echo ok", "second"],
                harness="other",
                fallback_model="fb/m",
                verify=False,
                commit_required="off",
                model="provider-b/model-b",
                branch="feature",
            ),
            defaults={
                "verify_commands": ["base-cmd"],
                "harness": "defaults-harness",
                "fallback_model": "defaults-fb",
                "verify": True,
                "commit_required": True,
                "branch": "defaults-branch",
            },
        )
        self.assertEqual(spec.verify_commands, ("echo ok", "second"))
        self.assertEqual(spec.harness, "other")
        self.assertEqual(spec.fallback_model, "fb/m")
        self.assertFalse(spec.verify)
        self.assertFalse(spec.commit_required)
        self.assertEqual(spec.branch, "feature")
        self.assertEqual(spec.model, "provider-b/model-b")

    def test_repo_string_commands_and_unset_empty_values_fall_through(self):
        _, spec = _resolve(
            self._repo_registry(verify_commands="echo ok", harness="", fallback_model=""),
            defaults={
                "verify_commands": ["defaults-cmd"],
                "harness": "defaults-harness",
                "fallback_model": "defaults-fb",
            },
        )
        self.assertEqual(spec.verify_commands, ("echo ok",))
        # Empty text/list overrides mean "unset", so they fall through too.
        self.assertEqual(spec.harness, "defaults-harness")
        self.assertEqual(spec.fallback_model, "defaults-fb")
        # An empty command list on the repo is unset as well, not "run nothing".
        _, spec = _resolve(self._repo_registry(verify_commands=[]))
        self.assertEqual(spec.verify_commands, ())

    def test_repo_overrides_beat_endless_level(self):
        _, spec = _resolve(
            self._policy_endless_registry(
                verify_commands=["repo-cmd"],
                harness="repo-harness",
                verify=True,
                fallback_model="repo-fb",
                branch="repo-branch",
            ),
            defaults={
                "verify": True,
                "verify_commands": ["defaults-cmd"],
                "harness": "defaults-harness",
                "fallback_model": "defaults-fb",
                "branch": "defaults-branch",
            },
        )
        self.assertEqual(spec.verify_commands, ("repo-cmd",))
        self.assertEqual(spec.harness, "repo-harness")
        self.assertTrue(spec.verify)
        self.assertEqual(spec.fallback_model, "repo-fb")
        self.assertEqual(spec.branch, "repo-branch")

    def test_repo_null_falls_through_to_endless_then_defaults(self):
        data = self._policy_endless_registry(
            verify=None,
            harness=None,
            fallback_model=None,
            verify_commands=None,
        )
        data["defaults"].update(
            {
                "verify": True,
                "commit_required": True,
                "retries": 3,
                "verify_commands": ["defaults-cmd"],
                "harness": "defaults-harness",
                "fallback_model": "defaults-fb",
                "branch": "defaults-branch",
            }
        )
        # Endless levels exist for verify/harness/retries/verify_commands and
        # beat defaults, but not the endless fallbacks that have no endless
        # counterpart (fallback_model here).
        _, spec = _resolve(data)
        self.assertFalse(spec.verify)
        self.assertFalse(spec.commit_required)
        self.assertEqual(spec.retries, 7)
        self.assertEqual(spec.verify_commands, ("endless-cmd",))
        self.assertEqual(spec.harness, "endless-harness")
        self.assertEqual(spec.fallback_model, "defaults-fb")
        self.assertEqual(spec.branch, "defaults-branch")

        # With no endless value either, repo null falls through to defaults.
        _, spec = _resolve(self._repo_registry(verify=None, harness=None))
        self.assertTrue(spec.verify)
        self.assertEqual(spec.harness, None)

    def test_programmatic_bad_repo_overrides_raise_in_resolve(self):
        # Defense in depth: a programmatic EndlessConfig must not silently
        # stringify or drop malformed repo overrides either.
        cases = (
            ("verify_commands", 123),
            ("verify_commands", ["ok", {"a": 1}]),
            ("harness", {"a": 1}),
            ("fallback_model", 123),
            ("verify", "banana"),
            ("model", 123),
            ("branch", 123),
        )
        for field, bad in cases:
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

    def test_programmatic_good_repo_overrides_resolve(self):
        registry = parse_registry_mapping(_endless_registry())
        registry.endless.repos[0].update(
            {
                "verify_commands": ("endless-cmd",),
                "harness": "repo-harness",
                "fallback_model": "repo-fb",
                "verify": False,
                "model": "provider-b/model-b",
                "branch": "feature",
            }
        )
        with tempfile.TemporaryDirectory() as tmp:
            spec = resolve_round_spec(
                registry.endless,
                round_number=1,
                state_dir=Path(tmp),
                defaults=registry.defaults,
            )
        self.assertEqual(spec.verify_commands, ("endless-cmd",))
        self.assertEqual(spec.harness, "repo-harness")
        self.assertEqual(spec.fallback_model, "repo-fb")
        self.assertFalse(spec.verify)
        self.assertEqual(spec.model, "provider-b/model-b")
        self.assertEqual(spec.branch, "feature")


class EndlessLevelTextValidationTests(unittest.TestCase):
    """Endless-level text values and repo/theme paths must not be stringified.

    Previously ``endless.model: {bad: shape}`` became the literal
    ``"{'bad': 'shape'}"`` (or a numeric id), ``endless.harness: [x]`` became
    its repr, a repo entry with a numeric/absent ``repo`` resolved to that
    repr or to the current directory, and a theme's numeric model was
    stringified. All of those are configuration errors (exit 2) now, matching
    the fail-closed rule for the other endless repo overrides.
    """

    def test_endless_level_model_must_be_a_string(self):
        for bad in ({"a": 1}, [1], 123, 1.5, True, False):
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(ConfigError):
                    _resolve(_endless_registry(model=bad))
        # A valid model still reaches the spec.
        _, spec = _resolve(_endless_registry(model="provider-a/model-a"))
        self.assertEqual(spec.model, "provider-a/model-a")

    def test_endless_level_harness_must_be_a_string(self):
        for bad in ({"a": 1}, [1], 123, 1.5, True, False):
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(ConfigError):
                    _resolve(_endless_registry(harness=bad))
        _, spec = _resolve(_endless_registry(harness="stub"))
        self.assertEqual(spec.harness, "stub")
        # An empty harness is the documented unset sentinel.
        _, spec = _resolve(_endless_registry(harness=""))
        self.assertIsNone(spec.harness)

    def test_repo_entry_path_must_be_non_empty_string(self):
        for bad in (12345, True, False, [], {}, [".", "."], {"path": "."}, ""):
            with self.subTest(bad=repr(bad)):
                data = _endless_registry()
                data["endless"]["repos"][0]["repo"] = bad
                with self.assertRaises(ConfigError):
                    _resolve(data)
        # String repo entries are accepted but reject empty/whitespace values.
        for bad in ("", "   "):
            with self.subTest(bad=repr(bad)):
                data = _endless_registry()
                data["endless"]["repos"] = [bad]
                with self.assertRaises(ConfigError):
                    _resolve(data)
        # A valid path is trimmed at parse and reaches the spec.
        data = _endless_registry()
        data["endless"]["repos"][0]["repo"] = " ./sub "
        _, spec = _resolve(data)
        self.assertEqual(Path(spec.repo), Path("./sub").expanduser())

    def test_programmatic_endless_model_and_harness_must_be_strings(self):
        for field, bad in (("model", {"a": 1}), ("harness", [1])):
            with self.subTest(field=field, bad=repr(bad)):
                registry = parse_registry_mapping(_endless_registry())
                endless = replace(registry.endless, **{field: bad})
                with tempfile.TemporaryDirectory() as tmp:
                    with self.assertRaises(ConfigError):
                        resolve_round_spec(
                            endless,
                            round_number=1,
                            state_dir=Path(tmp),
                            defaults=registry.defaults,
                        )

    def test_programmatic_repo_path_must_be_string(self):
        registry = parse_registry_mapping(_endless_registry())
        registry.endless.repos[0]["repo"] = 12345
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ConfigError):
                resolve_round_spec(
                    registry.endless,
                    round_number=1,
                    state_dir=Path(tmp),
                    defaults=registry.defaults,
                )

    def test_theme_model_must_be_a_string(self):
        data = _endless_registry(themes=[{"slug": "dark", "model": 123}])
        with self.assertRaises(ConfigError):
            _resolve(data)
        # A valid theme model still wins and reaches the spec.
        _, spec = _resolve(
            _endless_registry(themes=[{"slug": "dark", "model": "provider-x/x"}])
        )
        self.assertEqual(spec.model, "provider-x/x")


class EndlessModelRotationAndFallbackTests(unittest.TestCase):
    """Round 14: endless-level ``models`` and ``fallback_model`` were dropped.

    ``resolve_round_spec`` read ``extra["models"]`` with ``str()`` coercion (so
    a number entry became a bogus model id, and a mapping/number was silently
    ignored in favor of the base model) and never consulted
    ``extra["fallback_model"]`` at all, so an endless-level fallback quietly
    used defaults. Parsing now validates and normalizes both, and
    ``resolve_round_spec`` revalidates programmatic configs; empty/None lists
    fall back to the base model.
    """

    def _endless(self, **endless_extra):
        data = _endless_registry()
        data["endless"].update(endless_extra)
        return data

    def test_endless_models_rotate_and_fallback_overrides_defaults(self):
        data = self._endless(
            model="base-m",
            fallback_model="endless-fb",
            models=["m1", "m2"],
        )
        seen = []
        for round_number in (1, 2, 3):
            _, spec = _resolve(
                data,
                round_number=round_number,
                defaults={"fallback_model": "defaults-fb"},
            )
            seen.append(spec.model)
            self.assertEqual(spec.fallback_model, "endless-fb")
        self.assertEqual(seen, ["m1", "m2", "m1"])

    def test_endless_models_string_is_one_entry(self):
        _, spec = _resolve(
            self._endless(model="base-m", fallback_model="endless-fb", models=" m1 ")
        )
        self.assertEqual(spec.model, "m1")
        self.assertEqual(spec.fallback_model, "endless-fb")

    def test_endless_models_empty_falls_back_to_base_model(self):
        for models in ([], ""):
            with self.subTest(models=repr(models)):
                _, spec = _resolve(
                    self._endless(model="base-m", models=models),
                    defaults={"fallback_model": "defaults-fb"},
                )
                self.assertEqual(spec.model, "base-m")

    def test_endless_models_malformed_rejected_at_parse(self):
        cases = (
            [123],
            {"a": 1},
            5,
            [1, "two"],
            ["ok", ""],
            ["ok", "   "],
        )
        for bad in cases:
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(ConfigError):
                    _resolve(self._endless(model="base-m", models=bad))

    def test_endless_fallback_model_malformed_rejected_at_parse(self):
        for bad in (123, True, {"a": 1}, [1]):
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(ConfigError):
                    _resolve(self._endless(model="base-m", fallback_model=bad))

    def test_endless_fallback_null_falls_through_to_defaults(self):
        _, spec = _resolve(
            self._endless(model="base-m", fallback_model=None),
            defaults={"fallback_model": "defaults-fb"},
        )
        self.assertEqual(spec.fallback_model, "defaults-fb")

    def test_repo_model_and_fallback_beat_endless_levels(self):
        data = self._endless(
            model="base-m",
            fallback_model="endless-fb",
            models=["m1", "m2"],
            repos=[{"repo": ".", "model": "repo-m", "fallback_model": "repo-fb"}],
        )
        _, spec = _resolve(
            data, defaults={"fallback_model": "defaults-fb"}
        )
        self.assertEqual(spec.model, "repo-m")
        self.assertEqual(spec.fallback_model, "repo-fb")

    def test_programmatic_endless_models_malformed_fail_closed(self):
        base = EndlessConfig(
            enabled=True,
            model="base-m",
            repos=({"repo": "."},),
            extra={"fallback_model": "endless-fb"},
        )
        for bad in ([123], {"a": 1}, 5, ["ok", ""]):
            with self.subTest(bad=repr(bad)):
                with tempfile.TemporaryDirectory() as tmp:
                    with self.assertRaises(ConfigError):
                        resolve_round_spec(
                            replace(base, extra={"models": bad}),
                            round_number=1,
                            state_dir=Path(tmp),
                        )
        good = replace(
            base,
            extra={"fallback_model": "endless-fb", "models": ("p1", "p2")},
        )
        with tempfile.TemporaryDirectory() as tmp:
            spec = resolve_round_spec(
                good, round_number=2, state_dir=Path(tmp)
            )
        self.assertEqual(spec.model, "p2")
        self.assertEqual(spec.fallback_model, "endless-fb")


class EndlessLevelVerifyTimeoutTests(unittest.TestCase):
    """Round 22: endless-level ``verify_timeout_seconds`` resolves and validates.

    The budget used to be parked in ``EndlessConfig.extra`` at the endless
    level and never read by ``resolve_round_spec``, so it silently fell through
    to defaults even though repo entries honored it. The parser now validates
    and keeps it in extra, resolution passes it through with the same repo >
    endless > defaults precedence as the other overrides, and malformed values
    fail closed (exit 2 at YAML load, ConfigError for programmatic configs).
    """

    def _resolve_data(self, data, *, round_number: int = 1):
        registry = parse_registry_mapping(data)
        with tempfile.TemporaryDirectory() as tmp:
            return resolve_round_spec(
                registry.endless,
                round_number=round_number,
                state_dir=Path(tmp),
                defaults=registry.defaults,
            )

    def _resolve(
        self,
        *,
        repo_extra: dict | None = None,
        endless_extra: dict | None = None,
        defaults: dict | None = None,
    ):
        data = _endless_registry()
        if repo_extra is not None:
            data["endless"]["repos"][0].update(repo_extra)
        data["endless"].update(endless_extra or {})
        if defaults is not None:
            data["defaults"] = defaults
        return self._resolve_data(data)

    def test_endless_level_beats_defaults(self):
        spec = self._resolve(
            endless_extra={"verify_timeout_seconds": 120},
            defaults={"verify_timeout_seconds": 300},
        )
        self.assertEqual(spec.verify_timeout_seconds, 120.0)
        # The budget reaches the runner Task through to_task().
        self.assertEqual(spec.to_task().verify_timeout_seconds, 120.0)

    def test_repo_entry_beats_endless_level(self):
        spec = self._resolve(
            repo_extra={"verify_timeout_seconds": 60},
            endless_extra={"verify_timeout_seconds": 120},
            defaults={"verify_timeout_seconds": 300},
        )
        self.assertEqual(spec.verify_timeout_seconds, 60.0)

    def test_defaults_used_when_unset(self):
        spec = self._resolve(defaults={"verify_timeout_seconds": 300})
        self.assertEqual(spec.verify_timeout_seconds, 300.0)

    def test_explicit_null_falls_through_to_defaults(self):
        spec = self._resolve(
            endless_extra={"verify_timeout_seconds": None},
            defaults={"verify_timeout_seconds": 300},
        )
        self.assertEqual(spec.verify_timeout_seconds, 300.0)

    def test_numeric_string_is_accepted(self):
        spec = self._resolve(
            endless_extra={"verify_timeout_seconds": "3600"},
            defaults={"verify_timeout_seconds": 300},
        )
        self.assertEqual(spec.verify_timeout_seconds, 3600.0)

    def test_malformed_endless_timeout_rejected_at_parse(self):
        for bad in (
            True,
            False,
            0,
            0.0,
            -1,
            -0.5,
            "soon",
            float("nan"),
            float("inf"),
            [],
            {},
        ):
            with self.subTest(bad=repr(bad)):
                data = _endless_registry(
                    verify_timeout_seconds=bad,
                    defaults={"verify_timeout_seconds": 300},
                )
                with self.assertRaises(ConfigError):
                    parse_registry_mapping(data)

    def test_malformed_repo_timeout_rejected_at_parse(self):
        for bad in (
            True,
            False,
            0,
            -1,
            "soon",
            float("nan"),
            float("inf"),
            [],
            {},
        ):
            with self.subTest(bad=repr(bad)):
                data = _endless_registry()
                data["endless"]["repos"][0]["verify_timeout_seconds"] = bad
                with self.assertRaises(ConfigError):
                    parse_registry_mapping(data)

    def test_programmatic_endless_timeout_valid(self):
        config = EndlessConfig(
            enabled=True,
            model="base-m",
            repos=({"repo": "."},),
            extra={"verify_timeout_seconds": 90},
        )
        with tempfile.TemporaryDirectory() as tmp:
            spec = resolve_round_spec(
                config, round_number=1, state_dir=Path(tmp)
            )
        self.assertEqual(spec.verify_timeout_seconds, 90.0)

    def test_programmatic_endless_timeout_malformed_fails_closed(self):
        # Up-front validation: a malformed endless value is rejected even when
        # a repo entry would shadow it in that round.
        config = EndlessConfig(
            enabled=True,
            model="base-m",
            repos=({"repo": ".", "verify_timeout_seconds": 60},),
            extra={"verify_timeout_seconds": 0},
        )
        for bad in (
            True,
            False,
            0,
            -1,
            "fast",
            float("nan"),
            float("inf"),
            [],
            {},
        ):
            with self.subTest(bad=repr(bad)):
                with tempfile.TemporaryDirectory() as tmp:
                    with self.assertRaises(ConfigError):
                        resolve_round_spec(
                            replace(
                                config,
                                extra={"verify_timeout_seconds": bad},
                            ),
                            round_number=2,
                            state_dir=Path(tmp),
                        )


if __name__ == "__main__":
    unittest.main()
