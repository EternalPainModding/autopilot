# SPDX-License-Identifier: Apache-2.0
"""Model profiles with attribution and scoped chat-template settings.

Plan section: 4 (model profiles and settings policy) and section 6 (BYOK).
Boundary: stdlib plus ``autopilot.core.errors`` only; never queue/harness/TUI.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Mapping

from autopilot.core.errors import ConfigError
from .placeholders import resolve_env_placeholders

_ALLOWED_KEYS = frozenset(
    {
        "name",
        "model",
        "params",
        "chat_template_kwargs",
        "source",
        "provider",
        "scoped",
        "variant",
        "notes",
        "fallback",
    }
)


@dataclass(frozen=True)
class ModelProfile:
    """Named model preset carrying its source attribution."""

    name: str
    model: str
    source: str
    params: dict[str, Any] = field(default_factory=dict)
    chat_template_kwargs: dict[str, Any] | None = None
    provider: str | None = None
    scoped: bool = False
    notes: str = ""
    fallback: tuple[str, ...] = ()
    public_fields: dict[str, Any] = field(default_factory=dict)

    def to_public_dict(self) -> dict[str, Any]:
        data = {
            "name": self.name,
            "model": self.model,
            "source": self.source,
            "params": dict(self.params),
            "chat_template_kwargs": (
                dict(self.chat_template_kwargs) if self.chat_template_kwargs else None
            ),
            "provider": self.provider,
            "scoped": self.scoped,
            "notes": self.notes,
            "fallback": list(self.fallback),
        }
        data.update(self.public_fields)
        return data


@dataclass(frozen=True)
class ModelChoice:
    """One resolved entry in a per-task model/fallback chain."""

    model: str
    provider: str | None = None
    profile: str | None = None
    source: str = ""
    params: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "provider": self.provider,
            "profile": self.profile,
            "source": self.source,
            "params": dict(self.params),
        }


def _parse_profile(name: str, raw: Mapping[str, Any]) -> ModelProfile:
    if not isinstance(raw, Mapping):
        raise ConfigError(f"profile {name}: entry must be a mapping")
    unknown = set(raw) - _ALLOWED_KEYS
    if unknown:
        raise ConfigError(
            f"profile {name}: unknown settings: {', '.join(sorted(unknown))}"
        )
    model = raw.get("model")
    if model is None or (isinstance(model, str) and not model.strip()):
        raise ConfigError(f"profile {name}: 'model' is required")
    if not isinstance(model, str):
        raise ConfigError(f"profile {name}: 'model' must be a string")
    model = model.strip()
    provider = raw.get("provider")
    if provider is not None:
        if not isinstance(provider, str):
            raise ConfigError(f"profile {name}: 'provider' must be a string")
        provider = provider.strip() or None
    raw_source = raw.get("source")
    if not isinstance(raw_source, str) or not raw_source.strip():
        raise ConfigError(
            f"profile {name}: 'source' attribution is required "
            "(vendor docs > user reports > provider metadata > provider defaults)"
        )
    source = raw_source.strip()
    params = raw.get("params") or {}
    if not isinstance(params, Mapping):
        raise ConfigError(f"profile {name}: 'params' must be a mapping")
    template = raw.get("chat_template_kwargs")
    if template is not None and not isinstance(template, Mapping):
        raise ConfigError(f"profile {name}: 'chat_template_kwargs' must be a mapping")
    scoped_raw = raw.get("scoped", False)
    if not isinstance(scoped_raw, bool):
        raise ConfigError(f"profile {name}: 'scoped' must be a boolean")
    variant_raw = raw.get("variant", False)
    if not isinstance(variant_raw, (bool, str)):
        raise ConfigError(f"profile {name}: 'variant' must be a boolean or string")
    variant_enabled = (
        variant_raw
        if isinstance(variant_raw, bool)
        else bool(variant_raw.strip())
    )
    scoped = scoped_raw or variant_enabled or "variant" in name.lower()
    if template and not scoped:
        raise ConfigError(
            f"profile {name}: chat_template_kwargs require a scoped/variant profile"
        )
    notes_raw = raw.get("notes")
    if notes_raw is not None and not isinstance(notes_raw, str):
        raise ConfigError(f"profile {name}: 'notes' must be a string")
    fallback_raw = raw.get("fallback") or ()
    if isinstance(fallback_raw, str):
        fallback = tuple(
            part.strip() for part in fallback_raw.split(",") if part.strip()
        )
    elif isinstance(fallback_raw, (list, tuple)):
        items: list[str] = []
        for item in fallback_raw:
            if item is None:
                continue
            if isinstance(item, (dict, list, tuple)):
                raise ConfigError(
                    f"profile {name}: 'fallback' entries must be strings"
                )
            text = str(item).strip()
            if text:
                items.append(text)
        fallback = tuple(items)
    else:
        raise ConfigError(f"profile {name}: 'fallback' must be a string or list")
    return ModelProfile(
        name=name,
        model=model,
        source=source,
        params=dict(params),
        chat_template_kwargs=dict(template) if template else None,
        provider=provider,
        scoped=scoped,
        notes=notes_raw or "",
        fallback=fallback,
    )


def _mask_profile_value(raw: Any, resolved: Any) -> Any:
    """Overlay raw ``{env:...}`` templates onto an already-resolved value.

    Public projections must not persist resolved secrets: placeholder strings
    stay as their templates at every nesting depth, while non-placeholder
    values keep the resolved form.
    """
    if isinstance(raw, str):
        return raw if "{env:" in raw else resolved
    if isinstance(raw, Mapping) and isinstance(resolved, Mapping):
        merged = dict(resolved)
        for key, raw_value in raw.items():
            merged[str(key)] = _mask_profile_value(raw_value, resolved.get(key))
        return merged
    if isinstance(raw, (list, tuple)) and isinstance(resolved, (list, tuple)):
        merged = list(resolved)
        for index, raw_value in enumerate(raw):
            if index < len(merged):
                merged[index] = _mask_profile_value(raw_value, merged[index])
        return merged
    return resolved


def parse_profiles(
    data: Mapping[str, Any],
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, ModelProfile]:
    if not isinstance(data, Mapping):
        raise ConfigError("model profiles must be a JSON object")
    resolved = resolve_env_placeholders(data, env, context="model profiles")
    raw_profiles = resolved.get("profiles", resolved)
    raw_entries: dict[str, Any] = {}
    if isinstance(data, Mapping):
        raw_source = data.get("profiles", data)
        if isinstance(raw_source, Mapping):
            raw_entries = {str(k): v for k, v in raw_source.items()}
        elif isinstance(raw_source, list):
            for item in raw_source:
                if isinstance(item, Mapping) and item.get("name"):
                    raw_entries[str(item["name"])] = item
    # Raw keys are matched by their resolved name: a profile name that itself
    # contains ``{env:...}`` would otherwise miss and skip placeholder masking,
    # leaking resolved secret values into the public/state projection.
    resolved_raw_entries: dict[str, Any] = {}
    resolved_templates: dict[str, str] = {}
    for raw_key, raw_spec in raw_entries.items():
        resolved_key = resolve_env_placeholders(
            str(raw_key), env, context="model profiles"
        )
        if isinstance(resolved_key, str):
            resolved_raw_entries[resolved_key] = raw_spec
            if isinstance(raw_key, str):
                resolved_templates[resolved_key] = raw_key
    profiles: dict[str, ModelProfile] = {}
    if isinstance(raw_profiles, Mapping):
        entries = [(str(name), spec) for name, spec in raw_profiles.items()]
    elif isinstance(raw_profiles, list):
        entries = []
        for spec in raw_profiles:
            if not isinstance(spec, Mapping) or not spec.get("name"):
                raise ConfigError("each profile entry needs a 'name'")
            entries.append((str(spec["name"]), spec))
    else:
        raise ConfigError("'profiles' must be a mapping or list")
    for name, spec in entries:
        if name in profiles:
            raise ConfigError(f"duplicate profile: {name}")
        profile = _parse_profile(name, spec)
        raw_spec = resolved_raw_entries.get(name)
        if isinstance(raw_spec, Mapping):
            public: dict[str, Any] = {}
            name_template = resolved_templates.get(name)
            if name_template is not None and "{env:" in name_template:
                # Keep the template, not the resolved placeholder value, in
                # public/state projections.
                public["name"] = name_template
            for key in ("model", "source", "provider", "notes"):
                public[key] = _mask_profile_value(
                    raw_spec.get(key), getattr(profile, key)
                )
            raw_params = raw_spec.get("params")
            public["params"] = (
                _mask_profile_value(raw_params, profile.params)
                if isinstance(raw_params, Mapping)
                else dict(profile.params)
            )
            raw_template = raw_spec.get("chat_template_kwargs")
            if isinstance(raw_template, Mapping):
                public["chat_template_kwargs"] = _mask_profile_value(
                    raw_template, profile.chat_template_kwargs or {}
                )
            elif profile.chat_template_kwargs:
                public["chat_template_kwargs"] = dict(
                    profile.chat_template_kwargs
                )
            else:
                public["chat_template_kwargs"] = None
            if "fallback" in raw_spec:
                public["fallback"] = list(
                    _mask_profile_value(raw_spec.get("fallback"), profile.fallback)
                )
            profile = replace(profile, public_fields=public)
        profiles[name] = profile
    return profiles


def load_profiles(
    path: Path,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, ModelProfile]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"cannot read model profiles: {path}") from exc
    except (ValueError, RecursionError) as exc:
        raise ConfigError(f"invalid JSON in model profiles: {path}") from exc
    return parse_profiles(data, env=env)


def resolve_profile(name: str, profiles: Mapping[str, ModelProfile]) -> ModelProfile:
    try:
        return profiles[name]
    except KeyError as exc:
        raise ConfigError(f"unknown model profile: {name}") from exc


def _profile_choice(profile: ModelProfile) -> ModelChoice:
    provider = profile.provider
    if not provider and "/" in profile.model:
        provider = profile.model.split("/", 1)[0]
    return ModelChoice(
        model=profile.model,
        provider=provider,
        profile=profile.name,
        source=profile.source,
        params=dict(profile.params),
    )


def resolve_model_choice(
    spec: str,
    profiles: Mapping[str, ModelProfile] | None = None,
) -> ModelChoice:
    """Resolve a profile name or literal model id into an attributed choice."""
    text = str(spec or "").strip()
    if not text:
        raise ConfigError("model selection must be non-empty")
    if profiles and text in profiles:
        return _profile_choice(profiles[text])
    provider = text.split("/", 1)[0] if "/" in text else None
    return ModelChoice(
        model=text,
        provider=provider,
        source="task registry",
    )


def build_model_chain(
    primary: str | None,
    fallback: str | None = None,
    profiles: Mapping[str, ModelProfile] | None = None,
) -> tuple[ModelChoice, ...]:
    """Build the ordered, deduplicated per-task model chain."""
    specs: list[str] = []
    if primary and str(primary).strip():
        specs.append(str(primary).strip())
    if fallback:
        if isinstance(fallback, str):
            specs.extend(part.strip() for part in fallback.split(",") if part.strip())
        else:
            specs.extend(str(part).strip() for part in fallback if str(part).strip())
    choices: list[ModelChoice] = []
    seen: set[str] = set()
    expanded_profiles: set[str] = set()

    def expand(spec: str) -> None:
        choice = resolve_model_choice(spec, profiles)
        if choice.model not in seen:
            seen.add(choice.model)
            choices.append(choice)
        if (
            choice.profile
            and profiles
            and choice.profile not in expanded_profiles
        ):
            profile = profiles[choice.profile]
            if profile.fallback:
                expanded_profiles.add(choice.profile)
                for extra in profile.fallback:
                    expand(extra)

    for spec in specs:
        expand(spec)
    return tuple(choices)
