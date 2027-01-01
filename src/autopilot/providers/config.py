# SPDX-License-Identifier: Apache-2.0
"""File loaders and secret-free status projections for the provider layer.

Plan section: 6 (BYOK provider registry and model profiles loaded from config,
environment-only secrets, ``{env:...}`` placeholders resolved at load).
Boundary: stdlib plus sibling provider modules and ``autopilot.core.errors``
only; never queue internals, harness, TUI, or legacy code.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping

from autopilot.core.errors import ConfigError
from .profiles import ModelProfile, load_profiles
from .registry import ProviderRegistry, ProviderSpec

DEFAULT_PROVIDER_CONFIG_ENV = "AUTOPILOT_PROVIDERS_CONFIG"
DEFAULT_PROFILES_ENV = "AUTOPILOT_MODEL_PROFILES"


def load_provider_registry(
    path: Path,
    *,
    env: Mapping[str, str] | None = None,
) -> ProviderRegistry:
    """Load a JSON provider registry file, resolving env placeholders."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"cannot read provider config: {path}") from exc
    except (ValueError, RecursionError) as exc:
        raise ConfigError(f"invalid JSON in provider config: {path}") from exc
    if not isinstance(data, Mapping):
        raise ConfigError("provider config must be a JSON object")
    return ProviderRegistry.from_config(data, env=env)


def load_model_profiles_file(
    path: Path,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, ModelProfile]:
    """Load model profiles from JSON, resolving env placeholders at load."""
    return load_profiles(Path(path), env=env)


def resolve_optional_config_path(
    explicit: str | None,
    env_name: str,
    *,
    env: Mapping[str, str] | None = None,
) -> Path | None:
    """Pick an explicit path, then the named environment variable, else None."""
    source = os.environ if env is None else env
    raw = (explicit or "").strip() or (source.get(env_name) or "").strip()
    if not raw:
        return None
    return Path(raw)


def provider_statuses(
    registry: ProviderRegistry | None,
    *,
    env: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Public provider status rows; never includes key values."""
    if registry is None:
        return []
    source = os.environ if env is None else env
    rows: list[dict[str, Any]] = []
    for spec in registry.all():
        rows.append(_status_row(spec, source))
    return rows


def _status_row(spec: ProviderSpec, env: Mapping[str, str]) -> dict[str, Any]:
    if not spec.api_key_env:
        status = "no_key_required"
    elif str(env.get(spec.api_key_env) or "").strip():
        status = "configured"
    else:
        status = "missing_key"
    public = spec.to_public_dict()
    return {
        "name": spec.name,
        "status": status,
        "base_url": public["base_url"],
        "api_key_env": spec.api_key_env,
        "default_model_profile": public["default_model_profile"],
        "capabilities": list(public["capabilities"]),
    }
