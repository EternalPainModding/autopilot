# SPDX-License-Identifier: Apache-2.0
"""Read-only TUI view of the central supervision configuration.

Plan section: 4 (terminal UI operator view: status view exposes health/alert
detail, banner optional via config) and section 7 (local health/alerting).
Boundary: stdlib only; the TUI reads the shared JSON config file directly
instead of importing the supervision layer, preserving the read-only
projection boundary.

Resolution matches ``autopilot.supervision.config``: explicit path >
``$AUTOPILOT_SUPERVISION_CONFIG`` > ``<state_dir>/supervision.json`` >
repository ``config/supervision.json`` > built-in safe defaults.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Any, Mapping

class TuiConfigError(ValueError):
    """Raised when a configured supervision JSON file cannot be trusted."""


CONFIG_ENV = "AUTOPILOT_SUPERVISION_CONFIG"
CONFIG_FILENAME = "supervision.json"
DEFAULT_HEALTH_HOST = "127.0.0.1"
DEFAULT_HEALTH_PORT = 18765
DEFAULT_DEDUPE_WINDOW_S = 300.0
DEFAULT_MAX_PER_MINUTE = 120
DEFAULT_ALERT_LOG = "alerts.jsonl"


def _repo_config_path() -> Path | None:
    candidate = Path(__file__).resolve().parents[3] / "config" / CONFIG_FILENAME
    return candidate if candidate.is_file() else None


def resolve_config_path(
    state_dir: Path | str | None = None,
    config_path: Path | str | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> Path | None:
    source = os.environ if env is None else env
    if config_path is not None and str(config_path).strip():
        return Path(config_path)
    env_path = str(source.get(CONFIG_ENV, "") or "").strip()
    if env_path:
        return Path(env_path)
    if state_dir is not None:
        candidate = Path(state_dir) / CONFIG_FILENAME
        if candidate.is_file():
            return candidate
    return _repo_config_path()


def _section(raw: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = raw.get(key)
    return value if isinstance(value, Mapping) else {}


def _int(value: Any, default: int, *, minimum: int = 1, maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    if value < minimum or (maximum is not None and value > maximum):
        return default
    return value


def _number(value: Any, default: float, *, minimum: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(number):
        return default
    return number if number >= minimum else default


def _bool(value: Any, default: bool) -> bool:
    return value if isinstance(value, bool) else default


def load_tui_config(
    state_dir: Path | str | None = None,
    *,
    config_path: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Load the shared supervision config for display/defaults (never secrets)."""
    source = os.environ if env is None else env
    path = resolve_config_path(state_dir, config_path, env=source)
    raw: Mapping[str, Any] = {}
    if path is not None:
        if not path.is_file():
            raise TuiConfigError(f"cannot read supervision config: {path}")
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise TuiConfigError(
                f"cannot read supervision config: {path}"
            ) from exc
        try:
            parsed = json.loads(text)
        except (ValueError, RecursionError) as exc:
            raise TuiConfigError(
                f"invalid JSON in supervision config: {path}"
            ) from exc
        if not isinstance(parsed, Mapping):
            raise TuiConfigError(
                f"supervision config must be a JSON object: {path}"
            )
        raw = parsed
    watchdog = _section(raw, "watchdog")
    health = _section(raw, "health")
    alerts = _section(raw, "alerts")
    tui = _section(raw, "tui")
    host = health.get("host")
    log_file = alerts.get("log_file")
    webhook = alerts.get("webhook")
    command = alerts.get("command")
    interval_default = _number(
        watchdog.get(
            "interval_seconds",
            watchdog.get(
                "loop_interval_seconds",
                watchdog.get("check_interval_seconds", 300.0),
            ),
        ),
        300.0,
        minimum=0.001,
    )
    return {
        "source": str(path) if path is not None else "built-in defaults",
        "health": {
            "host": host.strip() if isinstance(host, str) and host.strip() else DEFAULT_HEALTH_HOST,
            "port": _int(health.get("port"), DEFAULT_HEALTH_PORT, minimum=1, maximum=65535),
        },
        "watchdog": {
            "interval_seconds": _number(
                watchdog.get("interval_seconds"),
                interval_default,
                minimum=0.001,
            ),
            "max_consecutive_failures": _int(
                watchdog.get("max_consecutive_failures"),
                _int(watchdog.get("max_failures"), 3, minimum=1),
                minimum=1,
            ),
        },
        "alerts": {
            "dedupe_window_seconds": _number(
                alerts.get("dedupe_window_seconds"), DEFAULT_DEDUPE_WINDOW_S
            ),
            "max_per_minute": _int(
                alerts.get("max_per_minute"), DEFAULT_MAX_PER_MINUTE, minimum=0
            ),
            "stdout": _bool(alerts.get("stdout"), False),
            "log_file": (
                log_file.strip()
                if isinstance(log_file, str) and log_file.strip()
                else DEFAULT_ALERT_LOG
            ),
            "webhook_configured": bool(isinstance(webhook, str) and webhook.strip()),
            "command_configured": bool(isinstance(command, str) and command.strip()),
        },
        "tui": {
            "banner": _bool(tui.get("banner"), False),
            "high_contrast": _bool(tui.get("high_contrast"), False),
            "ascii": _bool(tui.get("ascii"), False),
        },
    }


__all__ = ["TuiConfigError", "load_tui_config", "resolve_config_path"]
