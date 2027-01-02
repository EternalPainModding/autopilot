# SPDX-License-Identifier: Apache-2.0
"""Provider registry; configuration names environment variables, not keys.

Metadata/status only: OpenCode owns the actual provider endpoint/auth runtime
configuration; Autopilot selects the model id and forwards an allowlisted
environment including the env var names declared here.

Plan section: 6 (BYOK & Provider Ecosystem, secrets environment-only) and
section 3 (provider-agnostic, BYOK default).
Boundary: stdlib plus ``autopilot.core.errors`` only; never harness/queue/TUI.
"""

from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass, field
from typing import Any, Mapping
from urllib.parse import urlsplit

from autopilot.core.errors import ConfigError
from .placeholders import resolve_env_placeholders

_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ROOT_FIELDS = frozenset({"providers", "version", "spdx"})
_PROVIDER_FIELDS = frozenset(
    {
        "name",
        "base_url",
        "api_key_env",
        "default_model_profile",
        "capabilities",
        "timeout_s",
        "compatibility_notes",
        "headers_env",
    }
)
_FORBIDDEN_KEYS = frozenset(
    {
        "api_key",
        "apikey",
        "x_api_key",
        "xapikey",
        "secret",
        "token",
        "password",
        "passwd",
        "key",
        "authorization",
        "bearer",
        "credential",
        "credentials",
        "access_key",
        "private_key",
        "secret_key",
        "client_secret",
        "refresh_token",
    }
)
_FORBIDDEN_TOKENS = frozenset(
    {
        "secret",
        "token",
        "password",
        "passwd",
        "authorization",
        "credential",
        "credentials",
        "bearer",
    }
)


def _validate_base_url(value: Any, provider_name: str) -> str:
    """Allow empty or an http(s) URL without embedded credentials/whitespace."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ConfigError(
            f"provider {provider_name}: base_url must be a string"
        )
    text = value.strip()
    if not text:
        return ""
    if any(ch.isspace() or ord(ch) < 32 for ch in text):
        raise ConfigError(
            f"provider {provider_name}: base_url must not contain whitespace/control characters"
        )
    try:
        parsed = urlsplit(text)
    except ValueError as exc:
        raise ConfigError(
            f"provider {provider_name}: invalid base_url {value!r}"
        ) from exc
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ConfigError(
            f"provider {provider_name}: base_url must use http or https with a host"
        )
    if parsed.username is not None or parsed.password is not None:
        raise ConfigError(
            f"provider {provider_name}: base_url must not embed credentials"
        )
    if not parsed.hostname:
        raise ConfigError(
            f"provider {provider_name}: base_url must include a host"
        )
    return text


def _is_forbidden_key(field: Any) -> bool:
    normalized = str(field).strip().lower().replace("-", "_").replace(" ", "_")
    if not normalized or normalized.endswith("_env"):
        return False
    if normalized in _FORBIDDEN_KEYS:
        return True
    compact = normalized.replace("_", "")
    if compact in _FORBIDDEN_KEYS:
        return True
    parts = {part for part in normalized.split("_") if part}
    if parts & _FORBIDDEN_TOKENS:
        return True
    return normalized.endswith("_key") or compact.endswith("privatekey")


@dataclass(frozen=True)
class ProviderSpec:
    """Named endpoint metadata. Never stores a secret value."""

    name: str
    base_url: str = ""
    api_key_env: str | None = None
    default_model_profile: str | None = None
    capabilities: tuple[str, ...] = ()
    timeout_s: float = 30.0
    compatibility_notes: str = ""
    headers_env: dict[str, str] = field(default_factory=dict)
    public_fields: dict[str, Any] = field(default_factory=dict)

    def to_public_dict(self) -> dict[str, Any]:
        data = {
            "name": self.name,
            "base_url": self.base_url,
            "api_key_env": self.api_key_env,
            "default_model_profile": self.default_model_profile,
            "capabilities": list(self.capabilities),
            "timeout_s": self.timeout_s,
            "compatibility_notes": self.compatibility_notes,
            "headers_env": dict(self.headers_env),
        }
        data.update(self.public_fields)
        return data


def resolve_api_key(
    spec: ProviderSpec,
    env: Mapping[str, str] | None = None,
    *,
    required: bool = True,
) -> str | None:
    """Resolve a key from the process environment only; never from files."""
    if not spec.api_key_env:
        return None
    source = os.environ if env is None else env
    value = str(source.get(spec.api_key_env) or "").strip()
    if not value:
        if required:
            raise ConfigError(
                f"provider {spec.name}: environment variable {spec.api_key_env} is not set"
            )
        return None
    return value


class ProviderRegistry:
    """Explicit provider lookup; no provider is hard-coded as the default."""

    def __init__(self) -> None:
        self._providers: dict[str, ProviderSpec] = {}

    def register(self, spec: ProviderSpec) -> None:
        """Validate and add a provider.

        ``compatibility_notes`` is free-form display metadata but must stay a
        string: stringifying a mapping/list would bake resolved placeholder
        secrets into the public projection.
        """
        if not isinstance(spec.compatibility_notes, str):
            raise ConfigError("provider compatibility_notes must be a string")
        if not isinstance(spec.name, str) or not spec.name.strip():
            raise ConfigError("provider name must be non-empty")
        if spec.name != spec.name.strip():
            raise ConfigError(
                "provider name must not have surrounding whitespace"
            )
        if spec.name in self._providers:
            raise ConfigError(f"duplicate provider: {spec.name}")
        _validate_base_url(spec.base_url, spec.name)
        if spec.api_key_env is not None:
            if not isinstance(spec.api_key_env, str) or not _ENV_NAME.match(
                spec.api_key_env
            ):
                raise ConfigError(
                    f"provider {spec.name}: api_key_env must be an environment variable name"
                )
        if not isinstance(spec.headers_env, Mapping):
            raise ConfigError(f"provider {spec.name}: headers_env must be a mapping")
        for header, env_name in spec.headers_env.items():
            if not isinstance(env_name, str) or not _ENV_NAME.match(env_name):
                raise ConfigError(
                    f"provider {spec.name}: header {header} must reference an env var name"
                )
        if isinstance(spec.timeout_s, bool):
            raise ConfigError(f"provider {spec.name}: timeout_s must be positive")
        try:
            timeout = float(spec.timeout_s)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ConfigError(
                f"provider {spec.name}: timeout_s must be positive"
            ) from exc
        if not math.isfinite(timeout) or timeout <= 0:
            raise ConfigError(f"provider {spec.name}: timeout_s must be positive")
        self._providers[spec.name] = spec

    def get(self, name: str) -> ProviderSpec:
        try:
            return self._providers[name]
        except KeyError as exc:
            raise ConfigError(f"unknown provider: {name}") from exc

    def names(self) -> list[str]:
        return sorted(self._providers)

    def all(self) -> list[ProviderSpec]:
        return [self._providers[name] for name in self.names()]

    def resolve_key(
        self, name: str, env: Mapping[str, str] | None = None, *, required: bool = True
    ) -> str | None:
        return resolve_api_key(self.get(name), env=env, required=required)

    @classmethod
    def from_config(
        cls,
        data: Mapping[str, Any],
        *,
        env: Mapping[str, str] | None = None,
    ) -> "ProviderRegistry":
        """Load providers from config; resolve placeholders, reject inline secrets."""
        if not isinstance(data, Mapping):
            raise ConfigError("providers config must be a mapping")
        resolved = resolve_env_placeholders(data, env, context="providers config")
        raw_source = data.get("providers", []) if isinstance(data, Mapping) else []
        raw_entries: dict[str, Mapping[str, Any]] = {}
        if isinstance(raw_source, Mapping):
            for raw_name, raw_spec in raw_source.items():
                if isinstance(raw_spec, Mapping):
                    name_key = str(raw_spec.get("name") or raw_name)
                    raw_entries[name_key] = raw_spec
        elif isinstance(raw_source, list):
            for raw_spec in raw_source:
                if isinstance(raw_spec, Mapping) and raw_spec.get("name"):
                    raw_entries[str(raw_spec["name"])] = raw_spec
        # Raw names are matched by their resolved name: a provider name that
        # itself contains ``{env:...}`` would otherwise miss here and skip
        # placeholder masking, leaking a resolved base_url token into the
        # public/state projection.
        resolved_raw_entries: dict[str, Mapping[str, Any]] = {}
        resolved_templates: dict[str, str] = {}
        for raw_key, raw_spec in raw_entries.items():
            resolved_key = resolve_env_placeholders(
                str(raw_key), env, context="providers config"
            )
            if isinstance(resolved_key, str):
                resolved_raw_entries[resolved_key] = raw_spec
                # Keep the raw name template so public projections keep the
                # placeholder instead of persisting a resolved value.
                resolved_templates[resolved_key] = str(raw_key)
        registry = cls()
        bad_root = {
            str(field)
            for field in resolved
            if str(field) != "providers" and _is_forbidden_key(field)
        }
        if bad_root:
            raise ConfigError(
                "provider config must not contain secret fields: "
                + ", ".join(sorted(bad_root))
            )
        unknown_root = sorted(
            str(field)
            for field in resolved
            if str(field) not in _ROOT_FIELDS
        )
        if unknown_root:
            raise ConfigError(
                "provider config: unknown fields: " + ", ".join(unknown_root)
            )
        raw = resolved.get("providers", []) if isinstance(resolved, Mapping) else []
        entries: list[tuple[str | None, Mapping[str, Any]]]
        if isinstance(raw, Mapping):
            entries = [(str(name), spec) for name, spec in raw.items()]
        elif isinstance(raw, list):
            entries = [(None, spec) for spec in raw]
        else:
            raise ConfigError("providers config must be a list or mapping")
        for key, spec in entries:
            if not isinstance(spec, Mapping):
                raise ConfigError("provider entry must be a mapping")
            bad = {
                str(field)
                for field in spec
                if _is_forbidden_key(field)
            }
            if bad:
                raise ConfigError(
                    "provider config must not contain secret fields: "
                    + ", ".join(sorted(bad))
                )
            raw_name = spec.get("name")
            if raw_name is not None and not isinstance(raw_name, str):
                raise ConfigError("provider name must be a string")
            name = (raw_name or key or "").strip()
            name_template = resolved_templates.get(name)
            name_raw = (
                name_template if name_template is not None else str(key)
            ).strip()
            unknown_fields = sorted(
                str(field)
                for field in spec
                if str(field) not in _PROVIDER_FIELDS
            )
            if unknown_fields:
                raise ConfigError(
                    f"provider {name or '<unnamed>'}: unknown fields: "
                    + ", ".join(unknown_fields)
                )
            headers_env = spec.get("headers_env") or {}
            if not isinstance(headers_env, Mapping):
                raise ConfigError(f"provider {name}: headers_env must be a mapping")
            for header, env_name in headers_env.items():
                if not isinstance(env_name, str) or not _ENV_NAME.match(env_name):
                    raise ConfigError(
                        f"provider {name}: header {header} must reference an env var name"
                    )
            api_key_env = spec.get("api_key_env")
            if api_key_env is not None and not isinstance(api_key_env, str):
                raise ConfigError(
                    f"provider {name}: api_key_env must be an environment variable name"
                )
            default_model_profile = spec.get("default_model_profile")
            if default_model_profile is not None and not isinstance(
                default_model_profile, str
            ):
                raise ConfigError(
                    f"provider {name}: default_model_profile must be a string"
                )
            capabilities_raw = spec.get("capabilities")
            if capabilities_raw is None:
                capabilities: tuple[str, ...] = ()
            elif isinstance(capabilities_raw, str):
                capabilities = (
                    (capabilities_raw.strip(),)
                    if capabilities_raw.strip()
                    else ()
                )
            elif isinstance(capabilities_raw, (list, tuple)):
                caps: list[str] = []
                for item in capabilities_raw:
                    if item is None:
                        continue
                    if isinstance(item, (dict, list, tuple)):
                        raise ConfigError(
                            f"provider {name}: capabilities entries must be strings"
                        )
                    text = str(item).strip()
                    if text:
                        caps.append(text)
                capabilities = tuple(caps)
            else:
                raise ConfigError(
                    f"provider {name}: capabilities must be a string or list"
                )
            timeout_raw = spec.get("timeout_s", 30.0)
            if isinstance(timeout_raw, bool):
                raise ConfigError(f"provider {name}: timeout_s must be positive")
            try:
                timeout_s = float(timeout_raw)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ConfigError(
                    f"provider {name}: timeout_s must be positive"
                ) from exc
            if not math.isfinite(timeout_s):
                raise ConfigError(f"provider {name}: timeout_s must be positive")
            compatibility_notes = spec.get("compatibility_notes")
            if compatibility_notes is not None and not isinstance(
                compatibility_notes, str
            ):
                raise ConfigError(
                    f"provider {name}: compatibility_notes must be a string"
                )
            base_url = _validate_base_url(spec.get("base_url"), name or "<unnamed>")
            public_fields: dict[str, Any] = {}
            raw_spec = resolved_raw_entries.get(name)
            if isinstance(raw_spec, Mapping):
                if "{env:" in name_raw:
                    # Never persist a resolved placeholder value (here: the
                    # provider name) into public/state projections.
                    public_fields["name"] = name_raw
                for field_name in (
                    "base_url",
                    "default_model_profile",
                    "compatibility_notes",
                ):
                    raw_value = raw_spec.get(field_name)
                    if isinstance(raw_value, str) and "{env:" in raw_value:
                        public_fields[field_name] = raw_value
                raw_caps = raw_spec.get("capabilities")
                if isinstance(raw_caps, list) and any(
                    isinstance(item, str) and "{env:" in item for item in raw_caps
                ):
                    public_fields["capabilities"] = [
                        str(item) for item in raw_caps
                    ]
            registry.register(
                ProviderSpec(
                    name=name,
                    base_url=base_url,
                    api_key_env=api_key_env,
                    default_model_profile=default_model_profile,
                    capabilities=capabilities,
                    timeout_s=timeout_s,
                    compatibility_notes=compatibility_notes or "",
                    headers_env={str(k): str(v) for k, v in headers_env.items()},
                    public_fields=public_fields,
                )
            )
        return registry
