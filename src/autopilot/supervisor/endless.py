# SPDX-License-Identifier: Apache-2.0
"""Endless-phase helpers: theme rotation, memory, snapshots, progress hooks.

Plan section: 4 (endless mode: theme rotation, persistent endless memory,
snapshot_before_start, progress checks, failure limit ends the phase) and
section 5 (supervisor orchestration; policy stays explicit).
Boundary: stdlib plus core models/ledger/registry/errors and sibling
supervisor modules only; no provider/TUI/legacy imports.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from autopilot.core.errors import ConfigError
from autopilot.core.ledger import redact_text
from autopilot.core.models import Task
from autopilot.core.registry import (
    EndlessConfig,
    RegistryDefaults,
    _parse_task_timeout_seconds,
    parse_endless_models,
)
from .stall import parse_stall_policy

_DEFAULT_THEMES: tuple[tuple[str, str], ...] = (
    (
        "correctness",
        "Find and fix one concrete correctness or reliability problem, backed by regression tests.",
    ),
    (
        "tests",
        "Strengthen test coverage around one risky or under-tested path with deterministic tests.",
    ),
    (
        "docs",
        "Improve documentation or developer ergonomics for one real workflow, verified by commands.",
    ),
    (
        "maintainability",
        "Simplify or modularize one overly complex area without changing behavior or weakening checks.",
    ),
)

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slug(value: Any) -> str:
    text = _SLUG_RE.sub("-", str(value or "").lower()).strip("-")
    return text or "round"


def _bounded_theme_slug(slug: str, text: str, *, limit: int = 80) -> str:
    """Bound prompt-derived slugs while keeping them stable and unique.

    An endless theme is often a full prompt (hundreds or thousands of
    characters).  The slug feeds the task title, ledger/memory headings and
    snapshots, so cap it and append a short digest of the original text.
    Short slugs (explicit names or short themes) are returned unchanged.
    """
    if len(slug) <= limit:
        return slug
    digest = hashlib.sha1(text.encode("utf-8", "surrogatepass")).hexdigest()[:8]
    keep = max(1, limit - len(digest) - 1)
    return f"{slug[:keep].rstrip('-')}-{digest}"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def memory_path_for(state_dir: Path) -> Path:
    return Path(state_dir) / "endless-memory.md"


def snapshot_path_for(state_dir: Path) -> Path:
    return Path(state_dir) / "endless-snapshot.json"


def read_memory_tail(state_dir: Path, *, max_chars: int = 4000) -> str:
    path = memory_path_for(state_dir)
    if not path.exists():
        return "(no previous endless rounds recorded yet)"
    try:
        text = path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return "(endless memory unreadable)"
    if not text:
        return "(no previous endless rounds recorded yet)"
    if len(text) > max_chars:
        return "... [older entries truncated] ...\n" + text[-max_chars:]
    return text


def append_endless_memory(
    state_dir: Path,
    *,
    round_number: int,
    task_id: str,
    theme_slug: str,
    repo: str,
    branch: str | None,
    model: str | None,
    result: str,
    progress: bool | None = None,
    head_before: str | None = None,
    head_after: str | None = None,
    detail: str = "",
) -> Path:
    """Append one human-inspectable markdown entry to the endless memory file."""
    path = memory_path_for(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    timestamp = _utc_now()
    lines = [
        f"## [{timestamp}] Round {round_number} ({theme_slug}) - {result}",
        f"- task: {task_id}",
        f"- repo: {repo}",
        f"- branch: {branch or ''}",
        f"- model: {model or ''}",
    ]
    if progress is not None:
        lines.append(f"- progress: {'yes' if progress else 'no'}")
    if head_before or head_after:
        lines.append(f"- head: {head_before or '?'} -> {head_after or '?'}")
    if detail:
        lines.append(f"- detail: {redact_text(detail, limit=500)}")
    lines.append("")
    entry = "\n".join(lines) + "\n"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(entry)
        handle.flush()
        os.fsync(handle.fileno())
    return path


def write_state_snapshot(
    state_dir: Path,
    state: Mapping[str, Any],
    *,
    endless: EndlessConfig | None = None,
    queue_tasks: Sequence[Mapping[str, Any]] = (),
) -> Path:
    """Write a pre-phase state snapshot (atomic) for recovery/inspection."""
    path = snapshot_path_for(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "kind": "endless_snapshot",
        "created_at": _utc_now(),
        "state": dict(state),
        "queue_tasks": [dict(item) for item in queue_tasks],
        "endless": endless.to_dict() if endless is not None else {},
    }
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=f"{path.name}.", suffix=".tmp"
    )
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    return path


@dataclass(frozen=True)
class EndlessRoundSpec:
    round_number: int
    task_id: str
    theme_slug: str
    theme_text: str
    repo: str
    branch: str | None
    model: str | None
    harness: str | None
    prompt: str
    verify_commands: tuple[str, ...]
    commit_required: bool
    verify: bool | str
    retries: int
    stall_seconds: float | None
    stall_policy: str | None
    stall_windows: int | None
    verify_timeout_seconds: float | None = None
    task_timeout_seconds: float | None = None
    fallback_model: str | None = None

    def to_task(self) -> Task:
        return Task(
            id=self.task_id,
            title=f"Endless round {self.round_number}: {self.theme_slug}",
            repo=self.repo,
            branch=self.branch,
            prompt=self.prompt,
            model=self.model,
            fallback_model=self.fallback_model,
            verify_commands=self.verify_commands,
            retries=self.retries,
            verify=self.verify,
            commit_required=self.commit_required,
            harness=self.harness,
            stall_seconds=self.stall_seconds,
            stall_policy=self.stall_policy,
            stall_windows=self.stall_windows,
            verify_timeout_seconds=self.verify_timeout_seconds,
            task_timeout_seconds=self.task_timeout_seconds,
            extra={
                "endless_round": self.round_number,
                "endless_theme": self.theme_slug,
            },
        )


def _repo_optional_text(value: Any, field_name: str) -> str | None:
    """Trim a repo-entry string; empty means unset, non-strings are errors."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ConfigError(f"endless: repo entry {field_name} must be a string")
    return value.strip() or None


def _repo_bool(value: Any, field_name: str) -> bool:
    """Strict boolean for an endless repo-entry policy key.

    Mirrors the registry parser: booleans, 0/1, and true/false word forms are
    accepted; other numbers, containers, and typos fail closed instead of
    silently coercing to truthy/falsy.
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
    raise ConfigError(f"endless: repo entry {field_name} must be a boolean")


def _repo_commands(value: Any, field_name: str) -> tuple[str, ...]:
    """Strict parse a repo-entry verify_commands value (string or list)."""
    if value is None:
        return ()
    if isinstance(value, str):
        text = value.strip()
        return (text,) if text else ()
    if isinstance(value, (list, tuple)):
        commands: list[str] = []
        for item in value:
            if item is None:
                continue
            if isinstance(item, (dict, list, tuple)):
                raise ConfigError(
                    f"endless: repo entry {field_name} entries must be strings"
                )
            text = str(item).strip()
            if text:
                commands.append(text)
        return tuple(commands)
    raise ConfigError(f"endless: repo entry {field_name} must be a string or list")


def _repo_timeout(value: Any, field_name: str) -> float:
    """Strict finite positive verification budget for a repo entry."""
    if isinstance(value, bool):
        raise ConfigError(f"endless: repo entry {field_name} must be a number")
    try:
        timeout = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ConfigError(f"endless: repo entry {field_name} must be a number") from exc
    if not math.isfinite(timeout) or timeout <= 0:
        raise ConfigError(f"endless: repo entry {field_name} must be finite and > 0")
    return timeout


def _repo_setting(
    repo_entry: Mapping[str, Any],
    key: str,
    *,
    endless_value: Any,
    default_value: Any,
    coerce: Callable[[Any, str], Any],
) -> Any:
    """Resolve repo entry > endless level > defaults, with unset as a value.

    An explicit null (or an empty string/list for text/command settings) means
    "unset" and falls through to the endless level, then defaults, matching the
    documented repo > endless > defaults precedence instead of silently
    jumping straight to defaults. Programmatic EndlessConfigs are validated
    here too, so malformed values fail closed before any paid attempt.
    """

    def resolve_tier(index: int) -> Any:
        if index == 0:
            if key not in repo_entry:
                return resolve_tier(1)
            raw: Any = repo_entry[key]
            from_repo = True
        elif index == 1:
            raw = endless_value
            from_repo = False
        else:
            raw = default_value
            from_repo = False
        if raw is None:
            if index == 0:
                return resolve_tier(1)
            if index == 1:
                return resolve_tier(2)
            return None
        field_name = (
            f"endless: repo entry {key}" if from_repo else f"endless: {key}"
        )
        value = coerce(raw, field_name)
        if value is None or (isinstance(value, tuple) and not value):
            # Empty text/list is "unset" as well; keep walking down. The
            # defaults tier is final even when empty (e.g. default command
            # list or budget), matching the previous resolve semantics.
            if index == 0:
                return resolve_tier(1)
            if index == 1:
                return resolve_tier(2)
            return value

        return value

    return resolve_tier(0)


def _resolve_stall_policy(
    repo_entry: Mapping[str, Any],
    endless_extra: Mapping[str, Any],
    default_value: Any,
) -> str | None:
    """Resolve the round stall policy with programmatic-input validation.

    The YAML parser rejects booleans/numbers/containers and unknown policy
    names at load time and normalizes blank text to unset. A programmatic
    ``EndlessConfig`` must not bypass that: ``None`` and blank strings are the
    documented unset sentinel and fall through (repo entry > endless level >
    defaults), while every other non-string or unknown name is a ConfigError
    instead of silently selecting a lower-precedence policy or letting
    ``parse_stall_policy`` substitute its ``stop_process_group`` default.
    """

    def coerce(value: Any, field_name: str) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ConfigError(
                f"endless: {field_name} must be a string naming a stall policy"
            )
        text = value.strip()
        if not text:
            return None
        parse_stall_policy(text)
        return text

    for source_name, source in (
        ("repo entry", repo_entry),
        ("endless level", endless_extra),
    ):
        for key in ("stall_policy", "stall_action"):
            if key not in source:
                continue
            value = coerce(source[key], f"endless: {source_name} {key}")
            if value is not None:
                return value
    return coerce(default_value, "endless default stall_policy")


def _theme_for(
    endless: EndlessConfig, repo_entry: Mapping[str, Any], round_number: int
) -> tuple[str, str]:
    if endless.themes:
        entry = endless.themes[(round_number - 1) % len(endless.themes)]
        if isinstance(entry, Mapping):
            slug = entry.get("slug") or entry.get("name") or entry.get("id")
            text = (
                entry.get("prompt")
                or entry.get("theme")
                or entry.get("text")
                or entry.get("description")
                or slug
                or "endless theme"
            )
            return _bounded_theme_slug(_slug(slug or text), str(text)), str(text)
        return _bounded_theme_slug(_slug(entry), str(entry)), str(entry)
    repo_theme = repo_entry.get("theme") or repo_entry.get("theme_prompt")
    if repo_theme is not None:
        if isinstance(repo_theme, Mapping):
            slug = repo_theme.get("slug") or repo_theme.get("name") or repo_theme.get("id")
            text = repo_theme.get("prompt") or repo_theme.get("text") or slug
            return _bounded_theme_slug(_slug(slug or text), str(text)), str(text)
        return _bounded_theme_slug(_slug(repo_theme), str(repo_theme)), str(repo_theme)
    slug, text = _DEFAULT_THEMES[(round_number - 1) % len(_DEFAULT_THEMES)]
    return _bounded_theme_slug(slug, text), text


def _parse_endless_stall_seconds(
    value: Any, field_name: str
) -> float | None:
    """Validate a resolved stall window (repo/endless/defaults source).

    ``None`` stays unset. Mirrors the parse-time rules so a malformed value can
    never silently fall back to a lower-precedence stall setting.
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


def _parse_endless_stall_windows(value: Any, field_name: str) -> int | None:
    """Validate a resolved stall-window count (>= 1)."""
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
    if number < 1:
        raise ConfigError(f"{field_name} must be >= 1")
    return number


def _parse_endless_retries(value: Any, field_name: str) -> int:
    """Validate a resolved retry budget (integer >= 0).

    Mirrors the parse-time rules (booleans and non-integral floats rejected,
    numeric strings accepted) so a malformed value can never be silently
    truncated or clamped to 0. ``None`` means "unset" and resolves to 0.
    """
    if value is None:
        return 0
    if isinstance(value, bool):
        raise ConfigError(f"{field_name} must be an integer")
    if isinstance(value, float) and not value.is_integer():
        raise ConfigError(f"{field_name} must be an integer")
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ConfigError(f"{field_name} must be an integer") from exc
    if number < 0:
        raise ConfigError(f"{field_name} must be >= 0")
    return number


def _model_for(
    repo_entry: Mapping[str, Any],
    theme_entry: Any,
    round_number: int,
    *,
    endless_model: str | None,
    endless_models: tuple[str, ...] | None,
) -> str | None:
    if isinstance(theme_entry, Mapping) and theme_entry.get("model"):
        value = theme_entry["model"]
        if not isinstance(value, str):
            raise ConfigError("endless: theme model must be a string")
        value = value.strip()
        if value:
            return value
    if repo_entry.get("model"):
        value = str(repo_entry["model"]).strip()
        if value:
            return value
    if endless_models:
        # Programmatic configs are normalized by resolve_round_spec; parsed
        # configs already have them validated, so this loop is a last-resort
        # defense against an extra that bypassed parsing.
        for index, candidate in enumerate(endless_models):
            if not isinstance(candidate, str) or not candidate.strip():
                raise ConfigError(
                    f"endless: models entry {index} must be a non-empty string"
                )
        candidate = endless_models[(round_number - 1) % len(endless_models)]
        if candidate.strip():
            return candidate.strip()
    return endless_model


def _resolve_endless_models(
    endless_extra: Mapping[str, Any],
) -> tuple[str, ...] | None:
    """Validate/read the endless-level model rotation from mapping extras."""
    if "models" not in endless_extra:
        return None
    return parse_endless_models(endless_extra["models"], "endless: models")


def resolve_round_spec(
    endless: EndlessConfig,
    *,
    round_number: int,
    state_dir: Path,
    defaults: RegistryDefaults | None = None,
) -> EndlessRoundSpec:
    """Build one endless round task spec by rotating repos, themes, and model."""
    defaults = defaults or RegistryDefaults()
    if not endless.repos:
        raise ValueError("endless: no repos configured")
    repo_entry = dict(endless.repos[(round_number - 1) % len(endless.repos)])
    # Programmatic EndlessConfigs bypass the YAML parser, so their ``extra``
    # must still be a mapping. A non-mapping either raises a bare TypeError or
    # is silently ignored for endless-level models/stall overrides, so fail
    # closed here with the same ConfigError the parser produces for malformed
    # registry values.
    if not isinstance(endless.extra, Mapping):
        raise ConfigError(
            "endless: extra must be a mapping of override names to values"
        )
    endless_extra = endless.extra
    # Validate the endless-level verification budget up front: a malformed
    # programmatic value must fail closed even when a repo entry would
    # override it, matching the YAML parser's load-time rejection.
    endless_verify_timeout = endless_extra.get("verify_timeout_seconds")
    if endless_verify_timeout is not None:
        _repo_timeout(
            endless_verify_timeout, "endless: verify_timeout_seconds"
        )
    endless_task_timeout = None
    if "task_timeout_seconds" in endless_extra:
        _parse_task_timeout_seconds(
            endless_extra["task_timeout_seconds"],
            "endless: task_timeout_seconds",
        )
        # An explicit null at the endless tier is the off switch here, not an
        # unset value that falls through to defaults.
        endless_task_timeout = (
            0.0
            if endless_extra["task_timeout_seconds"] is None
            else endless_extra["task_timeout_seconds"]
        )
    # Defense in depth for programmatic EndlessConfigs: endless-level model
    # and harness must be strings (or unset); silently stringifying a mapping
    # or list here would send the run to a bogus model/harness.
    for field, value in (("model", endless.model), ("harness", endless.harness)):
        if value is not None and not isinstance(value, str):
            raise ConfigError(f"endless: {field} must be a string")
    endless_model = endless.model.strip() or None if isinstance(endless.model, str) else None
    endless_harness = (
        endless.harness.strip() or None if isinstance(endless.harness, str) else None
    )
    # Programmatic EndlessConfig defense in depth: normalise the repo-entry
    # overrides so malformed values fail closed before theme/model selection
    # (the YAML parser also validates them; explicit null/empty stays unset).
    for text_field in ("model", "branch", "harness", "fallback_model"):
        if text_field in repo_entry:
            repo_entry[text_field] = _repo_optional_text(
                repo_entry[text_field], f"endless: repo entry {text_field}"
            )
    repo_raw = repo_entry.get("repo")
    if repo_raw is None:
        # Programmatic EndlessConfigs may omit it; parsed entries are required
        # to carry a non-empty string here (see _parse_endless).
        repo_raw = "."
    elif not isinstance(repo_raw, str) or not repo_raw.strip():
        raise ConfigError(
            "endless: repo entry 'repo' must be a non-empty string "
            f"(round {round_number})"
        )
    repo_path = Path(repo_raw).expanduser()
    repo_str = str(repo_path)
    label = str(repo_entry.get("label") or repo_path.name or repo_str)
    endless_models = _resolve_endless_models(endless_extra)
    theme_entry = (
        endless.themes[(round_number - 1) % len(endless.themes)]
        if endless.themes
        else None
    )
    theme_slug, theme_text = _theme_for(endless, repo_entry, round_number)
    model = _model_for(
        repo_entry,
        theme_entry,
        round_number,
        endless_model=endless_model,
        endless_models=endless_models,
    )
    branch = _repo_setting(
        repo_entry,
        "branch",
        endless_value=None,
        default_value=defaults.branch,
        coerce=_repo_optional_text,
    )
    harness = _repo_setting(
        repo_entry,
        "harness",
        endless_value=endless_harness,
        default_value=defaults.harness,
        coerce=_repo_optional_text,
    )
    verify_commands = _repo_setting(
        repo_entry,
        "verify_commands",
        endless_value=endless.verify_commands,
        default_value=defaults.verify_commands,
        coerce=_repo_commands,
    )
    commit_required = _repo_setting(
        repo_entry,
        "commit_required",
        endless_value=endless.commit_required,
        default_value=bool(defaults.commit_required),
        coerce=_repo_bool,
    )
    verify = _repo_setting(
        repo_entry,
        "verify",
        endless_value=endless.verify,
        default_value=defaults.verify,
        coerce=_repo_bool,
    )
    retries = _repo_setting(
        repo_entry,
        "retries",
        endless_value=endless.retries,
        default_value=defaults.retries,
        coerce=lambda value, field: _parse_endless_retries(value, field),
    )
    # Stall settings resolve repo entry > endless level > defaults, matching
    # the precedence used for verify_commands/harness/retries. The endless
    # level lives in EndlessConfig.extra (validated at parse time).
    stall_seconds = _repo_setting(
        repo_entry,
        "stall_seconds",
        endless_value=endless_extra.get("stall_seconds"),
        default_value=defaults.stall_seconds,
        coerce=_parse_endless_stall_seconds,
    )
    stall_policy = _resolve_stall_policy(
        repo_entry, endless_extra, defaults.stall_policy
    )
    stall_windows = _repo_setting(
        repo_entry,
        "stall_windows",
        endless_value=endless_extra.get("stall_windows"),
        default_value=defaults.stall_windows,
        coerce=_parse_endless_stall_windows,
    )
    verify_timeout_seconds = _repo_setting(
        repo_entry,
        "verify_timeout_seconds",
        endless_value=endless_verify_timeout,
        default_value=defaults.verify_timeout_seconds,
        coerce=_repo_timeout,
    )
    # Per-task budget: an explicit repo-level null is off (0.0) so it
    # beats endless/defaults; absent keys still fall through as usual.
    repo_timeout_entry = dict(repo_entry)
    if "task_timeout_seconds" in repo_timeout_entry:
        _parse_task_timeout_seconds(
            repo_timeout_entry["task_timeout_seconds"],
            "endless: repo task_timeout_seconds",
        )
        repo_timeout_entry["task_timeout_seconds"] = (
            0.0
            if repo_timeout_entry["task_timeout_seconds"] is None
            else repo_timeout_entry["task_timeout_seconds"]
        )
    task_timeout_seconds = _repo_setting(
        repo_timeout_entry,
        "task_timeout_seconds",
        endless_value=endless_task_timeout,
        default_value=defaults.task_timeout_seconds,
        coerce=_parse_task_timeout_seconds,
    )
    if task_timeout_seconds is None:
        task_timeout_seconds = 0.0
    fallback_model = _repo_setting(
        repo_entry,
        "fallback_model",
        endless_value=endless_extra.get("fallback_model"),
        default_value=defaults.fallback_model,
        coerce=_repo_optional_text,
    )
    memory_path = memory_path_for(state_dir)
    memory_tail = read_memory_tail(state_dir)
    base_prompt = repo_entry.get("prompt")
    prompt_lines = [
        f"Endless round {round_number} for {label} (theme: {theme_slug}).",
        str(theme_text),
    ]
    if base_prompt:
        prompt_lines.append(str(base_prompt))
    prompt_lines.extend(
        [
            "Read the persistent endless memory below and build on prior rounds "
            "instead of repeating failed work.",
            f"Persistent endless memory ({memory_path}):",
            memory_tail,
            "Work only inside this repository, run the configured verification, "
            "and never bypass STOP, cost caps, or push policy.",
        ]
    )
    return EndlessRoundSpec(
        round_number=round_number,
        task_id=f"endless-{round_number:04d}",
        theme_slug=theme_slug,
        theme_text=theme_text,
        repo=repo_str,
        branch=str(branch) if branch else None,
        model=model,
        harness=str(harness) if harness else None,
        prompt="\n".join(prompt_lines),
        verify_commands=tuple(verify_commands),
        commit_required=commit_required,
        verify=verify,
        retries=retries,
        stall_seconds=stall_seconds,
        stall_policy=str(stall_policy) if stall_policy else None,
        stall_windows=stall_windows,
        verify_timeout_seconds=verify_timeout_seconds,
        task_timeout_seconds=task_timeout_seconds,
        fallback_model=str(fallback_model) if fallback_model else None,
    )


def evaluate_progress_hooks(
    hooks: Sequence[Callable[[Mapping[str, Any]], Any]] | None,
    context: Mapping[str, Any],
    *,
    enabled: bool,
) -> tuple[bool, tuple[str, ...]]:
    """Evaluate configured check_progress hooks; default checks workspace/HEAD change."""
    hook_list = list(hooks or ())
    if not enabled and not hook_list:
        return True, ()
    if not hook_list:
        result_ok = context.get("result") == "success"
        changed = bool(context.get("changed"))
        if result_ok and changed:
            return True, ("workspace_or_head_changed",)
        return False, ("no_meaningful_change",)
    details: list[str] = []
    all_ok = True
    for index, hook in enumerate(hook_list):
        try:
            outcome = hook(dict(context))
        except Exception as exc:  # hooks are user code; fail closed on errors
            all_ok = False
            details.append(f"hook{index}_error:{exc.__class__.__name__}")
            continue
        if isinstance(outcome, Mapping):
            ok = bool(outcome.get("progress", outcome.get("ok", False)))
            detail = outcome.get("detail")
            if detail:
                details.append(str(detail))
        elif isinstance(outcome, tuple) and len(outcome) >= 1:
            ok = bool(outcome[0])
            if len(outcome) > 1 and outcome[1]:
                details.append(str(outcome[1]))
        else:
            ok = bool(outcome)
        if not ok:
            all_ok = False
            if not details:
                details.append(f"hook{index}_reported_no_progress")
    return all_ok, tuple(details)


__all__ = [
    "EndlessRoundSpec",
    "append_endless_memory",
    "evaluate_progress_hooks",
    "memory_path_for",
    "read_memory_tail",
    "resolve_round_spec",
    "snapshot_path_for",
    "write_state_snapshot",
]
