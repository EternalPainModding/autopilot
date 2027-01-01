# SPDX-License-Identifier: Apache-2.0
"""CLI-layer tasks.yaml v2 loading (YAML parsing feeds core models).

Plan section: 4 (task registry format, defaults, stop_after boundary, endless)
and section 5 (YAML parsing stays in the CLI layer; core remains stdlib-only).
Boundary: stdlib, ``yaml``, and ``autopilot.core`` models/errors/registry only;
never imports provider/harness/TUI internals or legacy modules.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

import yaml

from autopilot.core.errors import ConfigError
from autopilot.core.registry import TaskRegistry, parse_registry_mapping


def load_registry(path: Path) -> TaskRegistry:
    """Read and validate a ``tasks.yaml`` v2 file into core models."""
    path = Path(path)
    if not path.exists():
        raise ConfigError(f"tasks file not found: {path}")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"cannot read tasks file: {path}") from exc
    try:
        data = yaml.safe_load(text)
    except (yaml.YAMLError, ValueError, OverflowError, RecursionError) as exc:
        raise ConfigError(f"invalid YAML in tasks file: {path}") from exc
    if data is None:
        data = {}
    if not isinstance(data, Mapping):
        raise ConfigError("tasks file must contain a YAML mapping")
    return parse_registry_mapping(data)


def parse_registry(data: Mapping[str, Any]) -> TaskRegistry:
    """Validate an already-parsed mapping (used by tests and CLI)."""
    return parse_registry_mapping(data)
