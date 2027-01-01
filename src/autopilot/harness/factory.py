# SPDX-License-Identifier: Apache-2.0
"""Harness factory: resolve per-task harness names to adapter instances.

Plan section: 4 (OpenCode default, per-task harness override, extension path)
and section 5 (new harnesses do not require queue-logic changes).
Boundary: stdlib plus sibling harness modules and core errors/models only; no
provider/queue/TUI imports and no legacy code.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from autopilot.core.errors import ConfigError
from autopilot.core.models import Task
from .adapter import HarnessAdapter
from .opencode import OpenCodeHarness, RealOpenCodeHarness, _resolve_placeholders

_STUB_NAMES = frozenset({"stub", "fake", "opencode-stub", "opencode_stub"})
_REAL_NAMES = frozenset(
    {"opencode", "real", "opencode-real", "opencode_real", "opencode-process"}
)


def create_harness(
    name: str | None,
    *,
    default: str = "opencode",
    binary: str | None = None,
    env: Mapping[str, str] | None = None,
    stub_options: Mapping[str, Any] | None = None,
    env_allowlist: tuple[str, ...] | list[str] = (),
) -> HarnessAdapter:
    """Create an adapter by name; unknown harness names are config errors."""
    selected = (name or default or "opencode").strip().lower()
    if selected in _STUB_NAMES:
        options = dict(stub_options or {})
        write_files = options.get("write_files")
        if not isinstance(write_files, Mapping):
            write_files = None
        changed = options.get("stub_changed_files") or ()
        if isinstance(changed, str):
            changed = (changed,)
        try:
            changed_files = tuple(str(item) for item in changed)
            stub_exit_code = int(options.get("stub_exit_code", 0) or 0)
            stub_cost_usd = (
                float(options["stub_cost_usd"])
                if options.get("stub_cost_usd") is not None
                else None
            )
            stub_estimate_usd = (
                float(options["stub_estimate_usd"])
                if options.get("stub_estimate_usd") is not None
                else None
            )
            stub_delay_seconds = float(
                options.get("stub_delay_seconds", 0.0) or 0.0
            )
        except (TypeError, ValueError, OverflowError) as exc:
            raise ConfigError(
                f"invalid stub harness option: {exc}"
            ) from exc
        return OpenCodeHarness(
            binary=binary or "opencode",
            auto_complete=bool(options.get("auto_complete", True)),
            stub_exit_code=stub_exit_code,
            stub_changed_files=changed_files,
            stub_cost_usd=stub_cost_usd,
            stub_error_kind=(
                str(options["stub_error_kind"])
                if options.get("stub_error_kind")
                else None
            ),
            stub_estimate_usd=stub_estimate_usd,
            write_files=(
                {str(k): str(v) for k, v in write_files.items()}
                if write_files is not None
                else None
            ),
            stub_delay_seconds=stub_delay_seconds,
        )
    if selected in _REAL_NAMES:
        source = env if env is not None else os.environ
        resolved_binary = (
            binary
            or source.get("AUTOPILOT_OPENCODE_BIN")
            or "opencode"
        )
        return RealOpenCodeHarness(
            binary=resolved_binary,
            env_allowlist=tuple(env_allowlist),
        )
    raise ConfigError(f"unsupported harness: {selected}")


def task_harness_factory(
    *,
    default: str = "opencode",
    binary: str | None = None,
    env: Mapping[str, str] | None = None,
    env_allowlist: tuple[str, ...] | list[str] = (),
) -> Callable[[Task], HarnessAdapter]:
    """Build a Supervisor harness factory honoring per-task overrides."""

    def factory(task: Task) -> HarnessAdapter:
        extra = task.extra if isinstance(task.extra, Mapping) else {}
        stub_options = {
            key: extra[key]
            for key in (
                "write_files",
                "stub_exit_code",
                "stub_changed_files",
                "stub_cost_usd",
                "stub_error_kind",
                "stub_estimate_usd",
                "stub_delay_seconds",
            )
            if key in extra
        }
        return create_harness(
            task.harness,
            default=default,
            binary=binary,
            env=env,
            stub_options=stub_options,
            env_allowlist=tuple(env_allowlist),
        )

    return factory


def preflight_harness(
    tasks: Iterable[Task],
    *,
    default: str = "opencode",
    binary: str | None = None,
    env: Mapping[str, str] | None = None,
    endless_harness: str | None = None,
) -> None:
    """Fail fast with a config error when the real harness binary is missing."""
    source = env if env is not None else os.environ
    selected_names: list[str] = []
    for task in tasks:
        name = (task.harness or default or "opencode").strip().lower()
        if name in _REAL_NAMES:
            selected_names.append(name)
    if endless_harness is not None:
        name = (endless_harness or default or "opencode").strip().lower()
        if name in _REAL_NAMES:
            selected_names.append(name)
    if not selected_names:
        return
    raw_binary = binary or source.get("AUTOPILOT_OPENCODE_BIN") or "opencode"
    resolved = _resolve_placeholders(
        str(raw_binary), source, context="AUTOPILOT_OPENCODE_BIN"
    )
    if os.sep in resolved or (os.altsep and os.altsep in resolved):
        candidate = Path(resolved).expanduser()
        ok = candidate.is_file() and os.access(candidate, os.X_OK)
    else:
        ok = shutil.which(resolved) is not None
    if not ok:
        raise ConfigError(
            f"opencode binary not found: {resolved!r}. Install OpenCode so "
            "`opencode --version` works, set AUTOPILOT_OPENCODE_BIN to its "
            "path, or use `harness: stub` for tests/demos."
        )


__all__ = ["create_harness", "preflight_harness", "task_harness_factory"]
