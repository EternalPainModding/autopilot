# SPDX-License-Identifier: Apache-2.0
"""Endless-phase helpers: theme rotation, memory, snapshots, progress hooks.

Plan section: 4 (endless mode: theme rotation, persistent endless memory,
snapshot_before_start, progress checks, failure limit ends the phase) and
section 5 (supervisor orchestration; policy stays explicit).
Boundary: stdlib plus core models/ledger/registry/errors and sibling
supervisor modules only; no provider/TUI/legacy imports.
"""

from __future__ import annotations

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
from autopilot.core.registry import EndlessConfig, RegistryDefaults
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
            extra={
                "endless_round": self.round_number,
                "endless_theme": self.theme_slug,
            },
        )


def _coerce_bool(value: Any, default: bool) -> bool:
    """Coerce a bool-ish config value; ``None`` means "use ``default``".

    Malformed values raise ``ConfigError`` instead of silently falling back,
    mirroring the registry's fail-closed ``commit_required`` rules at task,
    defaults, and endless level.
    """
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"true", "yes", "1", "on"}:
        return True
    if text in {"false", "no", "0", "off", ""}:
        return False
    raise ConfigError("endless: commit_required must be a boolean")


def _coerce_commands(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,) if value.strip() else ()
    if isinstance(value, (list, tuple)):
        result: list[str] = []
        for item in value:
            if item is None or isinstance(item, (dict, list, tuple)):
                continue
            text = str(item).strip()
            if text:
                result.append(text)
        return tuple(result)
    return ()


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
            return _slug(slug or text), str(text)
        return _slug(entry), str(entry)
    repo_theme = repo_entry.get("theme") or repo_entry.get("theme_prompt")
    if repo_theme is not None:
        if isinstance(repo_theme, Mapping):
            slug = repo_theme.get("slug") or repo_theme.get("name") or repo_theme.get("id")
            text = repo_theme.get("prompt") or repo_theme.get("text") or slug
            return _slug(slug or text), str(text)
        return _slug(repo_theme), str(repo_theme)
    slug, text = _DEFAULT_THEMES[(round_number - 1) % len(_DEFAULT_THEMES)]
    return slug, text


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
    endless: EndlessConfig, repo_entry: Mapping[str, Any], theme_entry: Any, round_number: int
) -> str | None:
    if isinstance(theme_entry, Mapping) and theme_entry.get("model"):
        value = str(theme_entry["model"]).strip()
        if value:
            return value
    if repo_entry.get("model"):
        value = str(repo_entry["model"]).strip()
        if value:
            return value
    models = endless.extra.get("models")
    if isinstance(models, (list, tuple)) and models:
        candidate = models[(round_number - 1) % len(models)]
        value = str(candidate).strip() if candidate is not None else ""
        if value:
            return value
    return endless.model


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
    repo_raw = str(repo_entry.get("repo") or ".")
    repo_path = Path(repo_raw).expanduser()
    repo_str = str(repo_path)
    label = str(repo_entry.get("label") or repo_path.name or repo_str)
    theme_entry = (
        endless.themes[(round_number - 1) % len(endless.themes)]
        if endless.themes
        else None
    )
    theme_slug, theme_text = _theme_for(endless, repo_entry, round_number)
    model = _model_for(endless, repo_entry, theme_entry, round_number)
    branch = repo_entry.get("branch") or defaults.branch
    harness = repo_entry.get("harness") or endless.harness or defaults.harness
    verify_commands = (
        _coerce_commands(repo_entry.get("verify_commands"))
        or endless.verify_commands
        or defaults.verify_commands
    )
    # Fail closed on malformed repo/endless values instead of silently
    # coercing them (``_coerce_bool`` raises); explicit null falls through
    # to the endless/defaults setting.
    commit_required = _coerce_bool(
        repo_entry.get("commit_required", endless.commit_required),
        bool(defaults.commit_required),
    )
    verify_value = repo_entry.get("verify", endless.verify)
    verify: bool | str = defaults.verify if verify_value is None else verify_value
    if isinstance(verify, str):
        lowered = verify.strip().lower()
        if lowered in {"true", "yes", "1", "on"}:
            verify = True
        elif lowered in {"false", "no", "0", "off"}:
            verify = False
    retries = repo_entry.get("retries", endless.retries)
    if retries is None:
        retries = defaults.retries
    # Fail closed on malformed repo/endless values instead of silently
    # clamping or truncating them to 0 (task/defaults/endless parse rules).
    retries_int = _parse_endless_retries(retries, "endless: retries")
    # Stall settings resolve repo entry > endless level > defaults, matching
    # the precedence used for verify_commands/harness/retries. The endless
    # level lives in EndlessConfig.extra (validated at parse time).
    endless_extra = endless.extra if isinstance(endless.extra, Mapping) else {}
    stall_seconds = repo_entry.get(
        "stall_seconds",
        endless_extra.get("stall_seconds", defaults.stall_seconds),
    )
    try:
        stall_seconds_float = _parse_endless_stall_seconds(
            stall_seconds, "endless: stall_seconds"
        )
    except ConfigError as exc:
        # A malformed repo value must not be silently replaced by the endless
        # or defaults setting; surface it as a configuration error instead.
        raise ConfigError(
            f"endless repo entry stall_seconds must be a finite number >= 0 "
            f"(from {stall_seconds!r})"
        ) from exc
    stall_policy = (
        repo_entry.get("stall_policy")
        or repo_entry.get("stall_action")
        or endless_extra.get("stall_policy")
        or endless_extra.get("stall_action")
        or defaults.stall_policy
    )
    if stall_policy:
        parse_stall_policy(stall_policy)
    stall_windows = repo_entry.get(
        "stall_windows",
        endless_extra.get("stall_windows", defaults.stall_windows),
    )
    try:
        stall_windows_int = _parse_endless_stall_windows(
            stall_windows, "endless: stall_windows"
        )
    except ConfigError as exc:
        raise ConfigError(
            f"endless repo entry stall_windows must be an integer >= 1 "
            f"(from {stall_windows!r})"
        ) from exc
    # Explicit null keeps falling through to the defaults budget (the same
    # fall-through the retries/commit_required lookups above use); bools and
    # non-finite values fail closed like the task/defaults parse rules.
    verify_timeout = repo_entry.get("verify_timeout_seconds")
    if verify_timeout is None:
        verify_timeout = defaults.verify_timeout_seconds
    if verify_timeout is not None and isinstance(verify_timeout, bool):
        raise ConfigError(
            "endless repo entry verify_timeout_seconds must be a number"
        )
    try:
        verify_timeout_seconds = (
            float(verify_timeout) if verify_timeout is not None else None
        )
    except (TypeError, ValueError, OverflowError) as exc:
        raise ConfigError(
            "endless repo entry verify_timeout_seconds must be a number"
        ) from exc
    if verify_timeout_seconds is not None and (
        not math.isfinite(verify_timeout_seconds) or verify_timeout_seconds <= 0
    ):
        raise ConfigError(
            "endless repo entry verify_timeout_seconds must be finite and > 0"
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
    fallback = repo_entry.get("fallback_model") or defaults.fallback_model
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
        retries=retries_int,
        stall_seconds=stall_seconds_float,
        stall_policy=str(stall_policy) if stall_policy else None,
        stall_windows=stall_windows_int,
        verify_timeout_seconds=verify_timeout_seconds,
        fallback_model=str(fallback) if fallback else None,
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
