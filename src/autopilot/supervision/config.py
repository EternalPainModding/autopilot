# SPDX-License-Identifier: Apache-2.0
"""Central supervision configuration: watchdog, health, alerting, TUI flags.

Plan section: 7 (supervision modes, local health endpoint, alerting) and
section 10 (operations configuration reference).
Boundary: stdlib plus ``autopilot.core.errors`` only; never imports providers,
harness implementations, TUI, or legacy code.

Format: JSON (same convention as the product provider registry and model
profile files) so the supervision layer stays stdlib-only. Resolution order:
explicit path > ``$AUTOPILOT_SUPERVISION_CONFIG`` >
``<state_dir>/supervision.json`` > repository ``config/supervision.json`` >
built-in defaults (matching the shipped file).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from autopilot.core.errors import ConfigError

DEFAULT_CONFIG_ENV = "AUTOPILOT_SUPERVISION_CONFIG"
CONFIG_FILENAME = "supervision.json"
DEFAULT_HEALTH_HOST = "127.0.0.1"
# Deliberately outside common dev/proxy ports and below the Linux
# ephemeral port range, in the registered range and easy to override via
# config/env/--port.
DEFAULT_HEALTH_PORT = 18765
DEFAULT_WATCHDOG_INTERVAL_S = 300.0
DEFAULT_WATCHDOG_STARTUP_WAIT_S = 0.5
DEFAULT_WATCHDOG_MAX_FAILURES = 3
DEFAULT_WATCHDOG_LOG = "logs/watchdog.log"
DEFAULT_ALERT_DEDUPE_WINDOW_S = 300.0
DEFAULT_ALERT_MAX_PER_MINUTE = 120
DEFAULT_ALERT_LOG = "alerts.jsonl"
DEFAULT_ALERT_WEBHOOK_TIMEOUT_S = 5.0
DEFAULT_ALERT_COMMAND_TIMEOUT_S = 10.0

_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _resolve_env_placeholders(value: Any, env: Mapping[str, str], context: str) -> Any:
    if isinstance(value, str):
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
                    f"{context}: malformed environment placeholder "
                    "(missing closing brace)"
                )
            name = value[start + 5 : end]
            if not _ENV_NAME.match(name):
                raise ConfigError(
                    f"{context}: malformed environment placeholder name {name!r}"
                )
            raw = env.get(name)
            if raw is None or not str(raw).strip():
                raise ConfigError(
                    f"{context}: missing environment variable {name} "
                    "(value is never embedded in config files)"
                )
            parts.append(str(raw))
            position = end + 1
        return "".join(parts)
    if isinstance(value, Mapping):
        return {
            str(key): _resolve_env_placeholders(item, env, context)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_resolve_env_placeholders(item, env, context) for item in value]
    return value


def validate_host(host: Any) -> str:
    """Validate a health bind host string (fail closed on malformed values)."""
    text = str(host or "").strip()
    if (
        not text
        or len(text) > 255
        or any(ch.isspace() or ord(ch) < 32 for ch in text)
        or "://" in text
        or "/" in text
    ):
        raise ConfigError(f"invalid health host: {host!r}")
    return text


@dataclass(frozen=True)
class WatchdogConfig:
    interval_seconds: float = DEFAULT_WATCHDOG_INTERVAL_S
    startup_wait_seconds: float = DEFAULT_WATCHDOG_STARTUP_WAIT_S
    max_consecutive_failures: int = DEFAULT_WATCHDOG_MAX_FAILURES
    log_file: str = DEFAULT_WATCHDOG_LOG

    def to_dict(self) -> dict[str, Any]:
        return {
            "interval_seconds": self.interval_seconds,
            "startup_wait_seconds": self.startup_wait_seconds,
            "max_consecutive_failures": self.max_consecutive_failures,
            "log_file": self.log_file,
        }


@dataclass(frozen=True)
class HealthConfig:
    host: str = DEFAULT_HEALTH_HOST
    port: int = DEFAULT_HEALTH_PORT

    def to_dict(self) -> dict[str, Any]:
        return {"host": self.host, "port": self.port}


@dataclass(frozen=True)
class AlertConfig:
    dedupe_window_seconds: float = DEFAULT_ALERT_DEDUPE_WINDOW_S
    max_per_minute: int = DEFAULT_ALERT_MAX_PER_MINUTE
    stdout: bool = False
    log_file: str = DEFAULT_ALERT_LOG
    webhook: str | None = None
    command: str | None = None
    webhook_timeout_seconds: float = DEFAULT_ALERT_WEBHOOK_TIMEOUT_S
    command_timeout_seconds: float = DEFAULT_ALERT_COMMAND_TIMEOUT_S

    def to_dict(self) -> dict[str, Any]:
        return {
            "dedupe_window_seconds": self.dedupe_window_seconds,
            "max_per_minute": self.max_per_minute,
            "stdout": self.stdout,
            "log_file": self.log_file,
            "webhook": self.webhook,
            "command": self.command,
            "webhook_timeout_seconds": self.webhook_timeout_seconds,
            "command_timeout_seconds": self.command_timeout_seconds,
        }


@dataclass(frozen=True)
class TuiConfig:
    banner: bool = False
    high_contrast: bool = False
    ascii: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "banner": self.banner,
            "high_contrast": self.high_contrast,
            "ascii": self.ascii,
        }


@dataclass(frozen=True)
class SupervisionConfig:
    watchdog: WatchdogConfig = field(default_factory=WatchdogConfig)
    health: HealthConfig = field(default_factory=HealthConfig)
    alerts: AlertConfig = field(default_factory=AlertConfig)
    tui: TuiConfig = field(default_factory=TuiConfig)
    version: int = 1
    source_path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "watchdog": self.watchdog.to_dict(),
            "health": self.health.to_dict(),
            "alerts": self.alerts.to_dict(),
            "tui": self.tui.to_dict(),
        }


def _mapping(value: Any, name: str) -> Mapping[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ConfigError(f"supervision config: '{name}' must be a JSON object")
    return value


def _check_keys(raw: Mapping[str, Any], allowed: set[str], context: str) -> None:
    unknown = set(raw) - allowed
    if unknown:
        raise ConfigError(
            f"supervision config {context}: unknown keys: "
            f"{', '.join(sorted(unknown))}"
        )


def _number(value: Any, name: str, *, minimum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"supervision config: '{name}' must be a number")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ConfigError(f"supervision config: '{name}' must be a number") from exc
    if not math.isfinite(number):
        raise ConfigError(f"supervision config: '{name}' must be finite")
    if minimum is not None and number < minimum:
        raise ConfigError(
            f"supervision config: '{name}' must be >= {minimum:g}"
        )
    return number


def _integer(value: Any, name: str, *, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"supervision config: '{name}' must be an integer")
    if minimum is not None and value < minimum:
        raise ConfigError(
            f"supervision config: '{name}' must be >= {minimum}"
        )
    return value


def _boolean(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"supervision config: '{name}' must be true or false")
    return value


def _string(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"supervision config: '{name}' must be a non-empty string")
    return value.strip()


def _optional_string(value: Any, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ConfigError(f"supervision config: '{name}' must be a string or null")
    text = value.strip()
    return text or None


def parse_supervision_config(
    data: Mapping[str, Any],
    *,
    env: Mapping[str, str] | None = None,
    source_path: str | None = None,
) -> SupervisionConfig:
    """Validate a supervision config mapping and apply defaults."""
    if not isinstance(data, Mapping):
        raise ConfigError("supervision config must be a JSON object")
    source = os.environ if env is None else env
    resolved = _resolve_env_placeholders(data, source, "supervision config")
    _check_keys(
        resolved,
        {"spdx", "version", "watchdog", "health", "alerts", "tui"},
        "(root)",
    )
    version = resolved.get("version", 1)
    if (
        isinstance(version, bool)
        or not isinstance(version, int)
        or version != 1
    ):
        raise ConfigError(f"supervision config: unsupported version {version!r}")
    if "spdx" in resolved and not isinstance(resolved["spdx"], str):
        raise ConfigError("supervision config: 'spdx' must be a string")

    watchdog_raw = _mapping(resolved.get("watchdog"), "watchdog")
    _check_keys(
        watchdog_raw,
        {
            "interval_seconds",
            "loop_interval_seconds",
            "check_interval_seconds",
            "startup_wait_seconds",
            "max_consecutive_failures",
            "max_failures",
            "log_file",
        },
        "watchdog",
    )
    interval_raw = watchdog_raw.get(
        "interval_seconds",
        watchdog_raw.get(
            "loop_interval_seconds",
            watchdog_raw.get("check_interval_seconds", DEFAULT_WATCHDOG_INTERVAL_S),
        ),
    )
    max_failures_raw = watchdog_raw.get(
        "max_consecutive_failures",
        watchdog_raw.get("max_failures", DEFAULT_WATCHDOG_MAX_FAILURES),
    )
    watchdog = WatchdogConfig(
        interval_seconds=_number(
            interval_raw, "watchdog.interval_seconds", minimum=0.001
        ),
        startup_wait_seconds=_number(
            watchdog_raw.get(
                "startup_wait_seconds", DEFAULT_WATCHDOG_STARTUP_WAIT_S
            ),
            "watchdog.startup_wait_seconds",
            minimum=0.0,
        ),
        max_consecutive_failures=_integer(
            max_failures_raw,
            "watchdog.max_consecutive_failures",
            minimum=1,
        ),
        log_file=_string(
            watchdog_raw.get("log_file", DEFAULT_WATCHDOG_LOG),
            "watchdog.log_file",
        ),
    )

    health_raw = _mapping(resolved.get("health"), "health")
    _check_keys(health_raw, {"host", "port"}, "health")
    host = validate_host(
        _string(health_raw.get("host", DEFAULT_HEALTH_HOST), "health.host")
    )
    port = _integer(health_raw.get("port", DEFAULT_HEALTH_PORT), "health.port", minimum=1)
    if port > 65535:
        raise ConfigError("supervision config: 'health.port' must be <= 65535")
    health = HealthConfig(host=host, port=port)

    alerts_raw = _mapping(resolved.get("alerts"), "alerts")
    _check_keys(
        alerts_raw,
        {
            "dedupe_window_seconds",
            "max_per_minute",
            "stdout",
            "log_file",
            "webhook",
            "command",
            "webhook_timeout_seconds",
            "command_timeout_seconds",
        },
        "alerts",
    )
    alerts = AlertConfig(
        dedupe_window_seconds=_number(
            alerts_raw.get(
                "dedupe_window_seconds", DEFAULT_ALERT_DEDUPE_WINDOW_S
            ),
            "alerts.dedupe_window_seconds",
            minimum=0.0,
        ),
        max_per_minute=_integer(
            alerts_raw.get("max_per_minute", DEFAULT_ALERT_MAX_PER_MINUTE),
            "alerts.max_per_minute",
            minimum=0,
        ),
        stdout=_boolean(
            alerts_raw.get("stdout", False), "alerts.stdout"
        ),
        log_file=_string(
            alerts_raw.get("log_file", DEFAULT_ALERT_LOG), "alerts.log_file"
        ),
        webhook=_optional_string(alerts_raw.get("webhook"), "alerts.webhook"),
        command=_optional_string(alerts_raw.get("command"), "alerts.command"),
        webhook_timeout_seconds=_number(
            alerts_raw.get(
                "webhook_timeout_seconds", DEFAULT_ALERT_WEBHOOK_TIMEOUT_S
            ),
            "alerts.webhook_timeout_seconds",
            minimum=0.001,
        ),
        command_timeout_seconds=_number(
            alerts_raw.get(
                "command_timeout_seconds", DEFAULT_ALERT_COMMAND_TIMEOUT_S
            ),
            "alerts.command_timeout_seconds",
            minimum=0.001,
        ),
    )

    tui_raw = _mapping(resolved.get("tui"), "tui")
    _check_keys(tui_raw, {"banner", "high_contrast", "ascii"}, "tui")
    tui = TuiConfig(
        banner=_boolean(tui_raw.get("banner", False), "tui.banner"),
        high_contrast=_boolean(
            tui_raw.get("high_contrast", False), "tui.high_contrast"
        ),
        ascii=_boolean(tui_raw.get("ascii", False), "tui.ascii"),
    )
    return SupervisionConfig(
        watchdog=watchdog,
        health=health,
        alerts=alerts,
        tui=tui,
        version=int(version),
        source_path=source_path,
    )


def _repo_config_path() -> Path | None:
    candidate = Path(__file__).resolve().parents[3] / "config" / CONFIG_FILENAME
    return candidate if candidate.is_file() else None


def resolve_config_path(
    path: Path | str | None = None,
    *,
    state_dir: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> Path | None:
    """Resolve the active config path, or None when built-in defaults apply."""
    source = os.environ if env is None else env
    if path is not None and str(path).strip():
        return Path(str(path).strip())
    env_path = str(source.get(DEFAULT_CONFIG_ENV, "") or "").strip()
    if env_path:
        return Path(env_path)
    if state_dir is not None:
        candidate = Path(state_dir) / CONFIG_FILENAME
        if candidate.is_file():
            return candidate
    return _repo_config_path()


def load_supervision_config(
    path: Path | str | None = None,
    *,
    state_dir: Path | str | None = None,
    env: Mapping[str, str] | None = None,
) -> SupervisionConfig:
    """Load and validate the central supervision config (fail closed)."""
    source = os.environ if env is None else env
    explicit = path is not None and str(path).strip()
    env_path = str(source.get(DEFAULT_CONFIG_ENV, "") or "").strip()
    resolved = resolve_config_path(path, state_dir=state_dir, env=source)
    if resolved is None:
        return SupervisionConfig()
    if not resolved.is_file():
        if explicit or env_path:
            raise ConfigError(f"cannot read supervision config: {resolved}")
        return SupervisionConfig()
    try:
        raw = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"cannot read supervision config: {resolved}") from exc
    except (ValueError, RecursionError) as exc:
        raise ConfigError(f"invalid JSON in supervision config: {resolved}") from exc
    return parse_supervision_config(
        raw, env=source, source_path=str(resolved)
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="autopilot-supervision-config",
        description="Validate the central supervision configuration file.",
    )
    parser.add_argument("--validate", action="store_true")
    parser.add_argument("--config", default=None)
    parser.add_argument("--root", default=None)
    args = parser.parse_args(argv)
    path: Path | str | None = args.config
    if path is None and args.root:
        path = Path(args.root) / "config" / CONFIG_FILENAME
    try:
        config = load_supervision_config(path)
    except ConfigError as exc:
        print(f"supervision config invalid: {exc}", file=sys.stderr)
        return 2
    source = config.source_path or "built-in defaults"
    print(
        "supervision config ok: "
        f"{source} health={config.health.host}:{config.health.port} "
        f"watchdog_interval_s={config.watchdog.interval_seconds:g} "
        f"watchdog_max_failures={config.watchdog.max_consecutive_failures} "
        f"alert_dedupe_window_s={config.alerts.dedupe_window_seconds:g}"
    )
    return 0


__all__ = [
    "AlertConfig",
    "CONFIG_FILENAME",
    "DEFAULT_CONFIG_ENV",
    "DEFAULT_HEALTH_HOST",
    "DEFAULT_HEALTH_PORT",
    "HealthConfig",
    "SupervisionConfig",
    "TuiConfig",
    "WatchdogConfig",
    "load_supervision_config",
    "main",
    "parse_supervision_config",
    "resolve_config_path",
    "validate_host",
]

if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
