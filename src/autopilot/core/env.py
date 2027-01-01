# SPDX-License-Identifier: Apache-2.0
"""Minimal allowlisted child-process environments.

Plan section: 6 (secrets are environment-only) and section 9 (least
privilege). Boundary: stdlib only; no provider/harness/TUI imports.
"""

from __future__ import annotations

import os
from typing import Iterable, Mapping

# Safe, non-secret process variables forwarded to harness and verify commands.
SAFE_ENV_NAMES: tuple[str, ...] = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TZ",
    "TMPDIR",
    "TEMP",
    "TMP",
    "TERM",
    "COLORTERM",
    "NO_COLOR",
    "CI",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_CACHE_HOME",
    "XDG_STATE_HOME",
    "XDG_RUNTIME_DIR",
)


def minimal_env(
    source: Mapping[str, str] | None = None,
    *,
    extra_names: Iterable[str] = (),
    prefixes: Iterable[str] = (),
) -> dict[str, str]:
    """Return only allowlisted variables from ``source``.

    ``extra_names`` carries explicit, documented additions (for example the
    provider environment variable names named by the provider registry).
    ``prefixes`` carries documented namespace prefixes (for example
    ``OPENCODE_`` for the OpenCode harness).
    """
    env = os.environ if source is None else source
    allowed = set(SAFE_ENV_NAMES)
    allowed.update(str(name) for name in extra_names if name)
    prefix_tuple = tuple(str(prefix) for prefix in prefixes if prefix)
    result: dict[str, str] = {}
    for key, value in env.items():
        if value is None:
            continue
        if key in allowed or (prefix_tuple and key.startswith(prefix_tuple)):
            result[str(key)] = str(value)
    return result


__all__ = ["SAFE_ENV_NAMES", "minimal_env"]
