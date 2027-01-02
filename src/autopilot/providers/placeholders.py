# SPDX-License-Identifier: Apache-2.0
"""Resolve ``{env:VAR}`` configuration placeholders at load time.

Plan section: 6 (BYOK & Provider Ecosystem: secrets are environment-only and
configuration names variables rather than values).
Boundary: stdlib plus ``autopilot.core.errors`` only; never queue/harness/TUI.
"""

from __future__ import annotations

import os
import re
from typing import Any, Mapping

from autopilot.core.errors import ConfigError

_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def resolve_placeholders_text(
    value: str,
    env: Mapping[str, str],
    *,
    context: str = "configuration",
) -> str:
    """Substitute every ``{env:NAME}`` occurrence; malformed ones fail closed."""
    if "{env:" not in value:
        return value
    parts: list[str] = []
    position = 0
    while True:
        start = value.find("{env:", position)
        if start == -1:
            parts.append(value[position:])
            break
        parts.append(value[position:start])
        end = value.find("}", start + 5)
        if end == -1:
            raise ConfigError(
                f"{context}: malformed environment placeholder (missing closing brace)"
            )
        name = value[start + 5 : end]
        if not _ENV_NAME.match(name):
            raise ConfigError(
                f"{context}: malformed environment placeholder name {name!r}"
            )
        resolved = env.get(name)
        if resolved is None or not str(resolved).strip():
            raise ConfigError(
                f"{context}: environment variable {name} is not set "
                f"(required by placeholder)"
            )
        parts.append(str(resolved))
        position = end + 1
    return "".join(parts)


def resolve_env_placeholders(
    value: Any,
    env: Mapping[str, str] | None = None,
    *,
    context: str = "configuration",
) -> Any:
    """Recursively resolve ``{env:NAME}`` strings from the process environment."""
    source = os.environ if env is None else env
    if isinstance(value, str):
        return resolve_placeholders_text(value, source, context=context)
    if isinstance(value, Mapping):
        # Mapping keys participate in placeholder resolution too: providers and
        # profiles can be named with {env:...} placeholders, and keeping the raw
        # key would leave the resolved registry entry unreachable (and skip
        # secret masking for its values).
        resolved: dict[Any, Any] = {}
        for key, item in value.items():
            resolved_key = key
            if isinstance(key, str):
                resolved_key = resolve_env_placeholders(
                    key, source, context=context
                )
            resolved[resolved_key] = resolve_env_placeholders(
                item, source, context=context
            )
        return resolved
    if isinstance(value, list):
        return [
            resolve_env_placeholders(item, source, context=context) for item in value
        ]
    if isinstance(value, tuple):
        return tuple(
            resolve_env_placeholders(item, source, context=context) for item in value
        )
    return value
