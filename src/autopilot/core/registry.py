# SPDX-License-Identifier: Apache-2.0
"""Typed registry models and stdlib-only mapping normalization.

Plan section: 4 (task registry format, defaults, stop_after boundary, endless
phase settings) and section 5 (core stays stdlib-only; YAML parsing lives in
the CLI layer and feeds these core models).
Boundary: stdlib and sibling core modules only; never parses YAML, imports
provider/harness/TUI modules, or touches legacy code.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Mapping

from .errors import ConfigError
from .models import DEFAULT_VERIFY_TIMEOUT_SECONDS, Task

TASK_FIELDS = frozenset(
    {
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
        "task_timeout_seconds",
        "lease_seconds",
        "verify_timeout_seconds",
    }
)

_STALL_POLICY_NAMES = frozenset(
    {
        "wait",
        "continue",
        "checkpoint",
        "checkpoint_request",
        "request_checkpoint",
        "stop_process_group",
        "stop_group",
        "stop_process",
        "stop",
        "kill",
        "end_run",
        "end",
        "abort",
    }
)


def _validate_stall_policy(value: Any, field_name: str) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.lower() not in _STALL_POLICY_NAMES:
        raise ConfigError(f"{field_name}: unknown stall policy: {value!r}")
    return text


DEFAULT_FIELDS = frozenset(
    {
        "repo",
        "branch",
        "model",
        "fallback_model",
        "prompt",
        "deps",
        "verify_commands",
        "retries",
        "verify",
        "commit_required",
        "harness",
        "stall_seconds",
        "stall_policy",
        "stall_action",
        "stall_windows",
        "stop_after",
        "lease_seconds",
        "lease_ttl_seconds",
        "verify_timeout_seconds",
        "task_timeout_seconds",
    }
)


@dataclass(frozen=True)
class RegistryDefaults:
    """Shared defaults applied to every task entry."""

    retries: int = 0
    verify: bool | str = True
    commit_required: bool = True
    stall_seconds: float = 3600.0
    stall_policy: str | None = None
    stall_windows: int | None = None
    task_timeout_seconds: float = 0.0
    stop_after: str | None = None
    verify_timeout_seconds: float = DEFAULT_VERIFY_TIMEOUT_SECONDS
    lease_seconds: float = 3600.0
    repo: str | None = None
    branch: str | None = None
    model: str | None = None
    fallback_model: str | None = None
    harness: str | None = None
    verify_commands: tuple[str, ...] = ()
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "retries": self.retries,
            "verify": self.verify,
            "commit_required": self.commit_required,
            "stall_seconds": self.stall_seconds,
            "stall_policy": self.stall_policy,
            "stall_windows": self.stall_windows,
            "task_timeout_seconds": self.task_timeout_seconds,
            "stop_after": self.stop_after,
            "verify_timeout_seconds": self.verify_timeout_seconds,
            "lease_seconds": self.lease_seconds,
            "repo": self.repo,
            "branch": self.branch,
            "model": self.model,
            "fallback_model": self.fallback_model,
            "harness": self.harness,
            "verify_commands": list(self.verify_commands),
        }


@dataclass(frozen=True)
class EndlessConfig:
    """Settings for the supervised endless phase (plan section 4)."""

    enabled: bool = False
    model: str | None = None
    repos: tuple[dict[str, Any], ...] = ()
    max_consecutive_failures: int = 5
    sleep_seconds: float = 5.0
    themes: tuple[Any, ...] = ()
    snapshot_before_start: bool = True
    check_progress: bool = False
    max_rounds: int = 0
    harness: str | None = None
    verify_commands: tuple[str, ...] = ()
    commit_required: bool | None = None
    verify: bool | str | None = None
    retries: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "enabled": self.enabled,
            "model": self.model,
            "repos": [dict(repo) for repo in self.repos],
            "max_consecutive_failures": self.max_consecutive_failures,
            "sleep_seconds": self.sleep_seconds,
            "themes": [
                dict(theme) if isinstance(theme, Mapping) else theme
                for theme in self.themes
            ],
            "snapshot_before_start": self.snapshot_before_start,
            "check_progress": self.check_progress,
            "max_rounds": self.max_rounds,
            "harness": self.harness,
            "verify_commands": list(self.verify_commands),
            "commit_required": self.commit_required,
            "verify": self.verify,
            "retries": self.retries,
        }
        data.update(self.extra)
        return data


@dataclass(frozen=True)
class TaskRegistry:
    """Validated ``tasks.yaml`` v2 model produced by the CLI loader."""

    tasks: tuple[Task, ...]
    defaults: RegistryDefaults = field(default_factory=RegistryDefaults)
    stop_after: str | None = None
    endless: EndlessConfig = field(default_factory=EndlessConfig)
    version: int = 2

    def task_ids(self) -> list[str]:
        return [task.id for task in self.tasks]

    def get(self, task_id: str) -> Task:
        for task in self.tasks:
            if task.id == task_id:
                return task
        raise ConfigError(f"unknown task: {task_id}")


def _string_list(
    value: Any, field_name: str, *, scope: str
) -> tuple[str, ...]:
    """Parse a YAML string/list command list with a configurable scope.

    ``None`` (unset) becomes empty; ``None`` list items are skipped, matching
    YAML convenience parsing elsewhere. Nested containers are configuration
    errors; stringified list items keep quoted YAML and YAML integers behaving
    like the task/defaults parsers. ``scope`` is the human-readable path
    prefix used in configuration errors.
    """
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,) if value.strip() else ()
    if isinstance(value, (list, tuple)):
        result: list[str] = []
        for item in value:
            if item is None:
                continue
            if isinstance(item, (dict, list, tuple)):
                raise ConfigError(f"{scope}{field_name} entries must be strings")
            text = str(item).strip()
            if text:
                result.append(text)
        return tuple(result)
    raise ConfigError(f"{scope}{field_name} must be a string or list")


def _as_string_list(value: Any, field_name: str, task_id: str) -> tuple[str, ...]:
    """Task/defaults string-list parser kept as a stable call-site helper."""
    return _string_list(value, field_name, scope=f"task {task_id}: ")


def _as_float(
    value: Any, field_name: str, *, task_id: str, minimum: float = 0.0
) -> float:
    if isinstance(value, bool):
        raise ConfigError(f"task {task_id}: {field_name} must be a number")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ConfigError(
            f"task {task_id}: {field_name} must be a number"
        ) from exc
    if not math.isfinite(number):
        raise ConfigError(f"task {task_id}: {field_name} must be finite")
    if number < minimum:
        raise ConfigError(f"task {task_id}: {field_name} must be >= {minimum}")
    return number


def _positive_float_or_default(
    raw: Any,
    field_name: str,
    *,
    task_id: str,
    default: float,
) -> float:
    """Parse a finite budget that must be positive when explicitly set.

    ``None`` (absent or an explicit null) means "use the default". Verification
    never gets an unbounded budget: a non-positive value is a configuration
    error rather than an instruction to wait forever.
    """
    if raw is None:
        return default
    value = _as_float(raw, field_name, task_id=task_id, minimum=0.0)
    if value <= 0:
        raise ConfigError(f"task {task_id}: {field_name} must be > 0")
    return value


def _as_bool(value: Any, field_name: str) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"true", "yes", "1", "on"}:
        return True
    if text in {"false", "no", "0", "off", ""}:
        return False
    raise ConfigError(f"{field_name} must be a boolean")


def _as_optional_int(
    value: Any, field_name: str, *, minimum: int = 0
) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ConfigError(f"{field_name} must be an integer")
    if isinstance(value, float) and not value.is_integer():
        raise ConfigError(f"{field_name} must be an integer")
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ConfigError(f"{field_name} must be an integer") from exc
    if number < minimum:
        raise ConfigError(f"{field_name} must be >= {minimum}")
    return number


def _parse_endless_stall_seconds(value: Any, field_name: str) -> float | None:
    """Validate an endless stall window; 0 disables detection.

    Mirrors the defaults/task rules: finite and >= 0, booleans rejected, and
    numeric strings accepted (YAML often yields quoted numbers).
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise ConfigError(f"{field_name} must be a number")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ConfigError(f"{field_name} must be a number") from exc
    if not math.isfinite(number) or number < 0:
        raise ConfigError(f"{field_name} must be finite and >= 0")
    return number


def _parse_endless_verify_timeout(value: Any, field_name: str) -> float | None:
    """Validate an endless-level verification budget; None stays unset.

    Mirrors the repo-entry rules: booleans and non-numeric values are
    configuration errors, and the budget must be finite and strictly positive.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise ConfigError(f"{field_name} must be a number")
    try:
        timeout = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ConfigError(f"{field_name} must be a number") from exc
    if not math.isfinite(timeout) or timeout <= 0:
        raise ConfigError(f"{field_name} must be finite and > 0")
    return timeout


def _parse_task_timeout_seconds(value: Any, field_name: str) -> float | None:
    """Validate a per-attempt wall-clock budget; ``0`` disables (off).

    ``None`` is returned unchanged so callers decide whether an explicit null
    means "unset" at that tier or "off"; ``0`` is the explicit off switch and
    is valid. Booleans and non-finite or negative values are configuration
    errors.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise ConfigError(f"{field_name} must be a number")
    try:
        seconds = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ConfigError(f"{field_name} must be a number") from exc
    if not math.isfinite(seconds) or seconds < 0:
        raise ConfigError(f"{field_name} must be finite and >= 0 (0 disables)")
    return seconds


def _coerce_verify(value: Any) -> bool | str:
    if isinstance(value, bool):
        return value
    if value is None:
        return True
    text = str(value).strip()
    lowered = text.lower()
    if lowered in {"true", "yes", "1", "on"}:
        return True
    if lowered in {"false", "no", "0", "off"}:
        return False
    return text


def _endless_repo_bool(value: Any, field_name: str) -> bool:
    """Strict boolean for an endless repo-entry policy key.

    Booleans, 0/1 (and 0.0/1.0), and the usual true/false word forms are
    accepted; anything else (``"banana"``, 2, 0.5, containers) is a
    configuration error instead of a silent coercion to truthy/falsy. This
    mirrors the task/defaults fail-closed rules for endless repo policy keys.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"true", "yes", "1", "on"}:
            return True
        if text in {"false", "no", "0", "off"}:
            return False
    raise ConfigError(f"{field_name} must be a boolean")


def _endless_repo_text(value: Any, field_name: str) -> str | None:
    """Return a trimmed non-empty repo-entry string (empty means unset).

    Non-string values (bools, numbers, containers) are configuration errors.
    An existing empty string or the value itself being ``None`` means unset,
    so it can fall through to the endless/defaults level.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise ConfigError(f"{field_name} must be a string")
    return value.strip() or None


def _configured_string(value: Any, field_name: str) -> str | None:
    """Validate a text setting; non-strings fail closed.

    Booleans, numbers, mappings, and sequences are never valid model ids,
    paths, branch names, or harness names: stringifying them silently sends a
    task to a bogus value (for example ``"['a', 'b']"`` or ``"True"``).
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise ConfigError(f"{field_name} must be a string")
    return value


def _configured_task_id(value: Any, field_name: str) -> str | None:
    """Validate a stop_after task id.

    ``stop_after`` names a task, so a YAML integer is kept as text (that is how
    an unquoted numeric id was parsed before); booleans and containers are
    invalid and previously stringified into nonsense ids.
    """
    if value is None:
        return None
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{field_name} must be a string task id")
    return str(value)


def parse_endless_models(
    value: Any, field_name: str = "endless: models"
) -> tuple[str, ...] | None:
    """Normalize an endless-level ordered model list.

    A plain string is a single-model list (consistent with the other endless
    collections); ``None``/empty means "unset" and falls back to the endless
    base model. Non-string entries and non-text containers are configuration
    errors: silently stringifying a number/mapping would send a round to a
    bogus model id instead of failing closed.
    """
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        return (text,)
    if not isinstance(value, (list, tuple)):
        raise ConfigError(f"{field_name} must be a string or list of strings")
    models: list[str] = []
    for index, entry in enumerate(value):
        if not isinstance(entry, str):
            raise ConfigError(f"{field_name} entry {index} must be a string")
        text = entry.strip()
        if not text:
            raise ConfigError(
                f"{field_name} entry {index} must be a non-empty string"
            )
        models.append(text)
    return tuple(models)


def _parse_defaults(raw: Any) -> RegistryDefaults:
    if raw is None:
        raw = {}
    if not isinstance(raw, Mapping):
        raise ConfigError("registry 'defaults' must be a mapping")
    unknown = set(raw) - DEFAULT_FIELDS
    extra = {str(k): v for k, v in raw.items() if k not in DEFAULT_FIELDS}
    retries_raw = raw.get("retries", 0)
    if isinstance(retries_raw, bool) or (
        isinstance(retries_raw, float) and not retries_raw.is_integer()
    ):
        raise ConfigError("defaults: retries must be an integer >= 0")
    try:
        retries = int(retries_raw or 0)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ConfigError("defaults: retries must be an integer >= 0") from exc
    if retries < 0:
        raise ConfigError("defaults: retries must be >= 0")
    verify_commands = _as_string_list(
        raw.get("verify_commands"), "verify_commands", "defaults"
    )
    lease_raw = raw.get("lease_seconds", raw.get("lease_ttl_seconds", 3600.0))
    stall_raw = raw.get("stall_seconds", 3600.0)
    stall_policy = _validate_stall_policy(
        raw.get("stall_policy"), "defaults: stall_policy"
    )
    if stall_policy is None:
        # ``stall_action`` is the task-level alias for the stall policy; accept
        # it in defaults too instead of silently ignoring the setting.
        stall_policy = _validate_stall_policy(
            raw.get("stall_action"), "defaults: stall_action"
        )
    stall_windows = _as_optional_int(
        raw.get("stall_windows"), "defaults: stall_windows", minimum=1
    )
    stop_after_raw = raw.get("stop_after")
    stop_after = _configured_task_id(stop_after_raw, "defaults: stop_after")
    verify_timeout_seconds = _positive_float_or_default(
        raw.get("verify_timeout_seconds"),
        "verify_timeout_seconds",
        task_id="defaults",
        default=DEFAULT_VERIFY_TIMEOUT_SECONDS,
    )
    repo = _configured_string(raw.get("repo"), "defaults: repo")
    branch = _configured_string(raw.get("branch"), "defaults: branch")
    model = _configured_string(raw.get("model"), "defaults: model")
    fallback_model = _configured_string(
        raw.get("fallback_model"), "defaults: fallback_model"
    )
    harness = _configured_string(raw.get("harness"), "defaults: harness")
    return RegistryDefaults(
        retries=retries,
        verify=_coerce_verify(raw.get("verify", True)),
        commit_required=_as_bool(
            raw.get("commit_required", True), "defaults: commit_required"
        ),
        stall_seconds=_as_float(
            stall_raw, "stall_seconds", task_id="defaults", minimum=0.0
        ),
        stall_policy=stall_policy,
        stall_windows=stall_windows,
        stop_after=stop_after,
        verify_timeout_seconds=verify_timeout_seconds,
        lease_seconds=_as_float(
            lease_raw, "lease_seconds", task_id="defaults", minimum=0.0
        ),
        task_timeout_seconds=_parse_task_timeout_seconds(
            raw.get("task_timeout_seconds"),
            "defaults: task_timeout_seconds",
        )
        or 0.0,
        repo=repo,
        branch=branch,
        model=model,
        fallback_model=fallback_model,
        harness=harness,
        verify_commands=verify_commands,
        extra=extra,
    )


def _parse_task(
    entry: Any, defaults: RegistryDefaults
) -> Task:
    if not isinstance(entry, Mapping):
        raise ConfigError("each task entry must be a mapping")
    task_id = str(entry.get("id") or "").strip()
    if not task_id:
        raise ConfigError("task entry must have a non-empty 'id'")
    merged: dict[str, Any] = {
        "repo": defaults.repo,
        "branch": defaults.branch,
        "model": defaults.model,
        "fallback_model": defaults.fallback_model,
        "prompt": "",
        "deps": (),
        "verify_commands": defaults.verify_commands,
        "retries": defaults.retries,
        "verify": defaults.verify,
        "commit_required": defaults.commit_required,
        "harness": defaults.harness,
        "stall_seconds": defaults.stall_seconds,
        "stall_policy": defaults.stall_policy,
        "stall_windows": defaults.stall_windows,
        "verify_timeout_seconds": defaults.verify_timeout_seconds,
        "task_timeout_seconds": defaults.task_timeout_seconds,
        "lease_seconds": defaults.lease_seconds,
    }
    # Explicit null means "unset": inherit the default instead of
    # silently replacing it with 0/False/None (failing open for verify and
    # disabling retries/commits), matching the endless repo-entry semantics.
    merged.update(
        {
            str(k): v
            for k, v in entry.items()
            if k != "state" and v is not None
        }
    )
    if "task_timeout_seconds" in entry:
        # An explicit null disables this budget (off) rather than inheriting
        # defaults.task_timeout_seconds; an omitted key still inherits.
        merged["task_timeout_seconds"] = entry["task_timeout_seconds"]
    extra = {
        str(k): v for k, v in entry.items() if k not in TASK_FIELDS and k != "state"
    }
    if "stall_action" in extra:
        _validate_stall_policy(
            extra.get("stall_action"), f"task {task_id}: stall_action"
        )
    if "lease_ttl_seconds" in extra and "lease_seconds" not in entry:
        merged["lease_seconds"] = extra.pop("lease_ttl_seconds")
    for text_field in ("repo", "branch", "model", "fallback_model", "harness"):
        _configured_string(
            merged.get(text_field), f"task {task_id}: {text_field}"
        )
    retries_raw = merged.get("retries", 0)
    if isinstance(retries_raw, bool) or (
        isinstance(retries_raw, float) and not retries_raw.is_integer()
    ):
        raise ConfigError(f"task {task_id}: retries must be an integer >= 0")
    try:
        retries = int(retries_raw or 0)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ConfigError(
            f"task {task_id}: retries must be an integer >= 0"
        ) from exc
    if retries < 0:
        raise ConfigError(f"task {task_id}: retries must be >= 0")
    deps_raw = merged.get("deps") or ()
    if not isinstance(deps_raw, (list, tuple)):
        raise ConfigError(f"task {task_id}: deps must be a list")
    deps_items: list[str] = []
    for dep in deps_raw:
        if dep is None:
            continue
        if isinstance(dep, (dict, list, tuple)):
            raise ConfigError(f"task {task_id}: deps entries must be strings")
        text = str(dep).strip()
        if text:
            deps_items.append(text)
    deps = tuple(deps_items)
    verify_commands = _as_string_list(
        merged.get("verify_commands"), "verify_commands", task_id
    )
    fallback = merged.get("fallback_model")
    if fallback is not None:
        fallback = str(fallback).strip() or None
    repo_value = merged.get("repo")
    branch_value = merged.get("branch")
    return Task(
        id=task_id,
        title=str(merged.get("title") or ""),
        repo=str(repo_value) if repo_value is not None else None,
        branch=str(branch_value) if branch_value is not None else None,
        prompt=str(merged.get("prompt") or ""),
        model=(str(merged.get("model")).strip() if merged.get("model") else None),
        fallback_model=fallback,
        deps=deps,
        verify_commands=verify_commands,
        retries=retries,
        verify=_coerce_verify(merged.get("verify")),
        commit_required=_as_bool(
            merged.get("commit_required", True),
            f"task {task_id}: commit_required",
        ),
        harness=(
            str(merged.get("harness")).strip() if merged.get("harness") else None
        ),
        stop_after=(
            str(merged.get("stop_after")).strip()
            if entry.get("stop_after")
            else None
        ),
        stall_seconds=_as_float(
            merged.get("stall_seconds", 3600.0),
            "stall_seconds",
            task_id=task_id,
            minimum=0.0,
        ),
        stall_policy=_validate_stall_policy(
            merged.get("stall_policy"), f"task {task_id}: stall_policy"
        ),
        stall_windows=_as_optional_int(
            merged.get("stall_windows"),
            f"task {task_id}: stall_windows",
            minimum=1,
        ),
        verify_timeout_seconds=_positive_float_or_default(
            merged.get("verify_timeout_seconds"),
            "verify_timeout_seconds",
            task_id=task_id,
            default=defaults.verify_timeout_seconds,
        ),
        task_timeout_seconds=_parse_task_timeout_seconds(
            merged.get("task_timeout_seconds"),
            f"task {task_id}: task_timeout_seconds",
        )
        or 0.0,
        lease_seconds=_as_float(
            merged.get("lease_seconds", 3600.0),
            "lease_seconds",
            task_id=task_id,
            minimum=0.0,
        ),
        extra=extra,
    )


def _parse_endless(raw: Any) -> EndlessConfig:
    if raw is None:
        raw = {}
    if not isinstance(raw, Mapping):
        raise ConfigError("registry 'endless' must be a mapping")
    enabled = _as_bool(raw.get("enabled", False), "endless: enabled")
    raw_model = raw.get("model")
    if raw_model is None:
        model = None
    elif not isinstance(raw_model, str):
        # A mapping, list, or number there is not a model id; silently
        # stringifying it would send the endless phase to a bogus model.
        raise ConfigError("endless: model must be a string")
    else:
        model = raw_model.strip() or None
    repos_raw = raw.get("repos") or []
    if isinstance(repos_raw, str):
        repos_raw = [repos_raw]
    if not isinstance(repos_raw, (list, tuple)):
        raise ConfigError("endless: 'repos' must be a list")
    repos: list[dict[str, Any]] = []
    for index, item in enumerate(repos_raw):
        if isinstance(item, str):
            if not item.strip():
                raise ConfigError(
                    "endless: repos entries must be non-empty strings"
                )
            repos.append({"repo": item.strip()})
        elif isinstance(item, Mapping):
            repo_entry = {str(k): v for k, v in item.items()}
            repo_path = repo_entry.get("repo")
            if not isinstance(repo_path, str) or not repo_path.strip():
                # The path is not an override with a lower tier to fall back
                # to: an absent, empty, or non-string entry would silently
                # resolve to "." or to a repr string.
                raise ConfigError(
                    "endless: repo entries must define a non-empty string 'repo'"
                )
            repo_entry["repo"] = repo_path.strip()
            if "stall_policy" in repo_entry:
                repo_entry["stall_policy"] = _validate_stall_policy(
                    repo_entry.get("stall_policy"), "endless: repo stall_policy"
                )
            if "stall_action" in repo_entry:
                # ``stall_action`` is the endless-level alias for the stall
                # policy; repo entries promise the same alias (docs), so validate
                # it here instead of silently dropping an invalid value.
                repo_entry["stall_action"] = _validate_stall_policy(
                    repo_entry.get("stall_action"), "endless: repo stall_action"
                )
            if "stall_seconds" in repo_entry:
                # Repo entries accept stall_seconds/stall_windows (docs) and
                # malformed values must be configuration errors, not a silent
                # fallback to the endless/defaults policy.
                repo_entry["stall_seconds"] = _parse_endless_stall_seconds(
                    repo_entry.get("stall_seconds"),
                    "endless: repo stall_seconds",
                )
            if "stall_windows" in repo_entry:
                repo_entry["stall_windows"] = _as_optional_int(
                    repo_entry.get("stall_windows"),
                    "endless: repo stall_windows",
                    minimum=1,
                )
            # Repo entries also honor retries/commit_required/
            # verify_timeout_seconds and the model/branch/harness/
            # verify_commands/fallback_model overrides (PRODUCT_QUICKSTART).
            # Validate every one of them at load like the other levels so
            # malformed values fail closed instead of being silently coerced
            # per round ("many" -> 0, true -> 1.0, a dict harness -> its
            # repr). Explicit null stays None: it keeps falling through to the
            # endless/defaults setting, in that order. Empty strings are the
            # same "unset" sentinel for text/list overrides.
            if "retries" in repo_entry:
                repo_entry["retries"] = _as_optional_int(
                    repo_entry.get("retries"),
                    "endless: repo retries",
                    minimum=0,
                )
            if "commit_required" in repo_entry:
                if repo_entry.get("commit_required") is not None:
                    repo_entry["commit_required"] = _endless_repo_bool(
                        repo_entry.get("commit_required"),
                        "endless: repo commit_required",
                    )
            if "verify" in repo_entry:
                if repo_entry.get("verify") is not None:
                    repo_entry["verify"] = _endless_repo_bool(
                        repo_entry.get("verify"), "endless: repo verify"
                    )
            if "verify_timeout_seconds" in repo_entry:
                repo_entry["verify_timeout_seconds"] = _parse_endless_verify_timeout(
                    repo_entry.get("verify_timeout_seconds"),
                    "endless: repo verify_timeout_seconds",
                )
            if "task_timeout_seconds" in repo_entry:
                repo_entry["task_timeout_seconds"] = _parse_task_timeout_seconds(
                    repo_entry.get("task_timeout_seconds"),
                    "endless: repo task_timeout_seconds",
                )
            if "verify_commands" in repo_entry:
                if repo_entry.get("verify_commands") is not None:
                    commands = _string_list(
                        repo_entry.get("verify_commands"),
                        "repo verify_commands",
                        scope=f"endless repo[{index}]: ",
                    )
                    # An empty string/list is "unset", not "run nothing",
                    # so it keeps falling through to the next level.
                    repo_entry["verify_commands"] = commands or None
            if "harness" in repo_entry:
                repo_entry["harness"] = _endless_repo_text(
                    repo_entry.get("harness"), "endless: repo harness"
                )
            if "fallback_model" in repo_entry:
                repo_entry["fallback_model"] = _endless_repo_text(
                    repo_entry.get("fallback_model"),
                    "endless: repo fallback_model",
                )
            if "model" in repo_entry:
                repo_entry["model"] = _endless_repo_text(
                    repo_entry.get("model"), "endless: repo model"
                )
            if "branch" in repo_entry:
                repo_entry["branch"] = _endless_repo_text(
                    repo_entry.get("branch"), "endless: repo branch"
                )
            repos.append(repo_entry)
        else:
            raise ConfigError("endless: each repo entry must be a mapping or string")
    themes_raw = raw.get("themes") or []
    if isinstance(themes_raw, str):
        themes_raw = [themes_raw]
    if not isinstance(themes_raw, (list, tuple)):
        raise ConfigError("endless: 'themes' must be a list")
    themes: list[Any] = []
    for item in themes_raw:
        if isinstance(item, str):
            themes.append(item.strip())
        elif isinstance(item, Mapping):
            theme_entry = {str(k): v for k, v in item.items()}
            if theme_entry.get("model") is not None and not isinstance(
                theme_entry["model"], str
            ):
                raise ConfigError("endless: each theme model must be a string")
            themes.append(theme_entry)
        else:
            raise ConfigError("endless: each theme must be a string or mapping")
    max_fail = _as_optional_int(
        raw.get("max_consecutive_failures", 5),
        "endless: max_consecutive_failures",
        minimum=1,
    )
    if max_fail is None:
        raise ConfigError(
            "endless: max_consecutive_failures must be an integer >= 1"
        )
    sleep_raw = raw.get("sleep_seconds", 5)
    if isinstance(sleep_raw, bool):
        raise ConfigError("endless: sleep_seconds must be a number")
    try:
        sleep_seconds = float(sleep_raw)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ConfigError("endless: sleep_seconds must be a number") from exc
    if not math.isfinite(sleep_seconds) or sleep_seconds < 0:
        raise ConfigError("endless: sleep_seconds must be finite and >= 0")
    max_rounds = _as_optional_int(
        raw.get("max_rounds", 0), "endless: max_rounds", minimum=0
    )
    raw_harness = raw.get("harness")
    if raw_harness is None:
        harness = None
    elif not isinstance(raw_harness, str):
        raise ConfigError("endless: harness must be a string")
    else:
        harness = raw_harness.strip() or None
    verify_commands = _as_string_list(
        raw.get("verify_commands"), "verify_commands", "endless"
    )
    commit_required = (
        _as_bool(raw["commit_required"], "endless: commit_required")
        if "commit_required" in raw
        else None
    )
    verify = (
        _coerce_verify(raw["verify"]) if "verify" in raw else None
    )
    retries = _as_optional_int(raw.get("retries"), "endless: retries", minimum=0)
    known = {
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
    }
    extra = {str(k): v for k, v in raw.items() if k not in known}
    for key in ("stall_policy", "stall_action"):
        if key in extra:
            _validate_stall_policy(extra.get(key), f"endless: {key}")
    # Endless-level stall budgets are honored by resolve_round_spec (repo
    # entry > endless > defaults); validate them here so malformed values fail
    # closed at load time instead of being silently coerced per round.
    if extra.get("stall_seconds") is not None:
        stall_seconds_raw = extra["stall_seconds"]
        if isinstance(stall_seconds_raw, bool):
            raise ConfigError("endless: stall_seconds must be a number")
        try:
            stall_seconds_value = float(stall_seconds_raw)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ConfigError("endless: stall_seconds must be a number") from exc
        if not math.isfinite(stall_seconds_value) or stall_seconds_value < 0:
            raise ConfigError(
                "endless: stall_seconds must be finite and >= 0"
            )
    if extra.get("stall_windows") is not None:
        _as_optional_int(
            extra["stall_windows"], "endless: stall_windows", minimum=1
        )
    # Endless-level ``models`` is a rotation of model ids; normalize/validate it
    # here so malformed entries fail closed instead of being stringified or
    # silently ignored by resolve_round_spec. Explicit null/empty is unset.
    if "models" in raw:
        models = parse_endless_models(raw.get("models"), "endless: models")
        if models is None:
            extra.pop("models", None)
        else:
            extra["models"] = models
    # The endless block also accepts a verification budget; it resolves repo
    # entry > endless level > defaults like the other endless overrides.
    # Validate it here so a malformed value cannot be parked in extra and
    # silently ignored at resolve time (it used to fall through to defaults).
    if "verify_timeout_seconds" in raw:
        extra["verify_timeout_seconds"] = _parse_endless_verify_timeout(
            raw.get("verify_timeout_seconds"),
            "endless: verify_timeout_seconds",
        )
    if "task_timeout_seconds" in raw:
        # Keep explicit None here so resolution treats it as an off switch at
        # this tier (0.0) instead of falling through to endless/defaults; a
        # malformed value still raises below.
        extra["task_timeout_seconds"] = _parse_task_timeout_seconds(
            raw.get("task_timeout_seconds"),
            "endless: task_timeout_seconds",
        )
    # The endless block also accepts a fallback_model override (documented in
    # PRODUCT_QUICKSTART as repo > endless > defaults, and present in the
    # shipped endless config); without this it was parked in extra and ignored.
    if "fallback_model" in raw:
        fallback = _endless_repo_text(
            raw.get("fallback_model"), "endless: fallback_model"
        )
        if fallback is None:
            extra.pop("fallback_model", None)
        else:
            extra["fallback_model"] = fallback
    if enabled and not model:
        raise ConfigError("endless: 'model' is required when enabled")
    return EndlessConfig(
        enabled=enabled,
        model=model,
        repos=tuple(repos),
        max_consecutive_failures=max_fail,
        sleep_seconds=sleep_seconds,
        themes=tuple(themes),
        snapshot_before_start=_as_bool(
            raw.get("snapshot_before_start", True),
            "endless: snapshot_before_start",
        ),
        check_progress=_as_bool(
            raw.get("check_progress", False), "endless: check_progress"
        ),
        max_rounds=max_rounds or 0,
        harness=harness,
        verify_commands=verify_commands,
        commit_required=commit_required,
        verify=verify,
        retries=retries,
        extra=extra,
    )


def parse_registry_mapping(data: Mapping[str, Any]) -> TaskRegistry:
    """Validate a parsed tasks.yaml v2 mapping and build core models."""
    if not isinstance(data, Mapping):
        raise ConfigError("task registry must be a mapping")
    version = data.get("version", 2)
    if isinstance(version, bool) or (
        isinstance(version, float) and not version.is_integer()
    ):
        raise ConfigError("registry 'version' must be an integer")
    try:
        version_int = int(version)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ConfigError("registry 'version' must be an integer") from exc
    if version_int != 2:
        raise ConfigError(f"unsupported task registry version: {version_int}")
    defaults = _parse_defaults(data.get("defaults"))
    raw_tasks = data.get("tasks")
    if raw_tasks is None:
        raw_tasks = []
    if not isinstance(raw_tasks, list):
        raise ConfigError("registry 'tasks' must be a list")
    tasks: list[Task] = []
    seen: set[str] = set()
    for entry in raw_tasks:
        task = _parse_task(entry, defaults)
        if task.id in seen:
            raise ConfigError(f"duplicate task id: {task.id}")
        seen.add(task.id)
        tasks.append(task)
    for task in tasks:
        for dep in task.deps:
            if dep == task.id:
                raise ConfigError(f"task {task.id} cannot depend on itself")
    graph = {task.id: task.deps for task in tasks}
    remaining = set(graph)
    changed = True
    while changed:
        changed = False
        for task_id in list(remaining):
            if all(dep not in remaining for dep in graph[task_id]):
                remaining.remove(task_id)
                changed = True
    if remaining:
        raise ConfigError(
            "cyclic task dependencies: " + ", ".join(sorted(remaining))
        )
    stop_after = data.get("stop_after")
    if stop_after is not None:
        stop_after = str(stop_after).strip() or None
    if stop_after is None:
        for task in tasks:
            if task.stop_after:
                stop_after = task.stop_after
                break
    if stop_after is None:
        # Lowest-precedence boundary source: defaults.stop_after (previously
        # parsed into defaults.extra and silently ignored).
        stop_after = defaults.stop_after
    if stop_after is not None and stop_after not in seen:
        raise ConfigError(f"stop_after references unknown task id: {stop_after}")
    endless = _parse_endless(data.get("endless"))
    return TaskRegistry(
        tasks=tuple(tasks),
        defaults=defaults,
        stop_after=stop_after,
        endless=endless,
        version=version_int,
    )
