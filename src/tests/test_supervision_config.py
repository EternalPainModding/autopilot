# SPDX-License-Identifier: Apache-2.0
"""Central supervision config tests: schema, wiring, health port, TUI view.

Plan section: 7 (supervision health/alerting/watchdog config), section 4
(TUI status health/alert details), section 10 (operations configuration), and
section 15 (release gate validates shipped configuration).
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

_SRC = str(Path(__file__).resolve().parents[1])
if not sys.path or sys.path[0] != _SRC:
    sys.path.insert(0, _SRC)

from autopilot.cli.check import STEP_NAMES
from autopilot.core.errors import ConfigError
from autopilot.core.ledger import Ledger
from autopilot.core.state import StateStore
from autopilot.supervision.alerts import AlertManager
from autopilot.supervision.config import (
    DEFAULT_CONFIG_ENV,
    DEFAULT_HEALTH_PORT,
    SupervisionConfig,
    load_supervision_config,
    main as config_main,
    parse_supervision_config,
    resolve_config_path,
)
from autopilot.supervision.health import resolve_health_bind, serve_health
from autopilot.supervision.watchdog import WatchdogHooks
from autopilot.tui import View, load_projection, render_screen, render_view

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_FILE = REPO_ROOT / "config" / "supervision.json"


def _write_config(path: Path, data: dict) -> Path:
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path


class ShippedConfigTests(unittest.TestCase):
    def test_shipped_config_is_valid_and_has_safe_health_port(self):
        self.assertTrue(CONFIG_FILE.is_file())
        text = CONFIG_FILE.read_text(encoding="utf-8")
        self.assertIn("SPDX-License-Identifier: Apache-2.0", text)
        config = load_supervision_config(CONFIG_FILE)
        self.assertEqual(config.health.host, "127.0.0.1")
        self.assertNotEqual(config.health.port, 8789)
        self.assertEqual(config.health.port, DEFAULT_HEALTH_PORT)
        self.assertEqual(config.watchdog.max_consecutive_failures, 3)
        self.assertGreater(config.watchdog.interval_seconds, 0)
        self.assertGreater(config.alerts.dedupe_window_seconds, 0)
        self.assertIsNone(config.alerts.webhook)
        self.assertIsNone(config.alerts.command)
        self.assertFalse(config.alerts.stdout)
        self.assertFalse(config.tui.banner)

    def test_gate_includes_supervision_config_step_and_validator_passes(self):
        self.assertIn("supervision-config", STEP_NAMES)
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = config_main(["--validate", "--root", str(REPO_ROOT)])
        self.assertEqual(code, 0, err.getvalue())
        self.assertIn("supervision config ok", out.getvalue())
        self.assertIn("127.0.0.1:", out.getvalue())

    def test_validator_rejects_bad_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text('{"version": 1, "health": {"port": "nope"}}', encoding="utf-8")
            err = io.StringIO()
            with redirect_stderr(err):
                code = config_main(["--validate", "--config", str(bad)])
            self.assertEqual(code, 2)
            self.assertIn("supervision config invalid", err.getvalue())


class ConfigParsingTests(unittest.TestCase):
    def test_defaults_and_override(self):
        config = parse_supervision_config(
            {
                "version": 1,
                "watchdog": {
                    "interval_seconds": 12,
                    "startup_wait_seconds": 1.5,
                    "max_consecutive_failures": 5,
                    "log_file": "custom/watchdog.log",
                },
                "health": {"host": "127.0.0.2", "port": 19001},
                "alerts": {
                    "dedupe_window_seconds": 45,
                    "max_per_minute": 10,
                    "stdout": True,
                    "log_file": "custom-alerts.jsonl",
                    "webhook": "{env:ALERT_HOOK_URL}",
                    "command": "printf ok",
                    "webhook_timeout_seconds": 2.0,
                    "command_timeout_seconds": 3.0,
                },
                "tui": {"banner": True},
            },
            env={"ALERT_HOOK_URL": "http://127.0.0.1:9/hook"},
        )
        self.assertEqual(config.watchdog.interval_seconds, 12.0)
        self.assertEqual(config.watchdog.max_consecutive_failures, 5)
        self.assertEqual(config.watchdog.log_file, "custom/watchdog.log")
        self.assertEqual(config.health.host, "127.0.0.2")
        self.assertEqual(config.health.port, 19001)
        self.assertEqual(config.alerts.dedupe_window_seconds, 45.0)
        self.assertEqual(config.alerts.max_per_minute, 10)
        self.assertTrue(config.alerts.stdout)
        self.assertEqual(config.alerts.webhook, "http://127.0.0.1:9/hook")
        self.assertTrue(config.tui.banner)

    def test_parse_rejects_unknown_and_malformed_values(self):
        with self.assertRaises(ConfigError):
            parse_supervision_config({"version": 1, "mystery": {}})
        with self.assertRaises(ConfigError):
            parse_supervision_config({"version": 1, "health": {"port": 70000}})
        with self.assertRaises(ConfigError):
            parse_supervision_config({"version": 1, "watchdog": {"max_consecutive_failures": 0}})
        with self.assertRaises(ConfigError):
            parse_supervision_config({"version": 1, "alerts": {"stdout": "yes"}})
        with self.assertRaises(ConfigError):
            parse_supervision_config(
                {"version": 1, "alerts": {"webhook": "{env:MISSING_HOOK}"}},
                env={},
            )
        with self.assertRaises(ConfigError):
            parse_supervision_config({"version": 2})

    def test_resolution_order_explicit_env_state_dir_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            state_dir.mkdir()
            state_cfg = _write_config(
                state_dir / "supervision.json",
                {"version": 1, "health": {"port": 19002}},
            )
            env_cfg = _write_config(
                root / "env.json", {"version": 1, "health": {"port": 19003}}
            )
            explicit = _write_config(
                root / "explicit.json", {"version": 1, "health": {"port": 19004}}
            )
            self.assertEqual(
                load_supervision_config(state_dir=state_dir, env={}).health.port,
                19002,
            )
            self.assertEqual(
                load_supervision_config(
                    state_dir=state_dir,
                    env={DEFAULT_CONFIG_ENV: str(env_cfg)},
                ).health.port,
                19003,
            )
            self.assertEqual(
                load_supervision_config(
                    explicit,
                    state_dir=state_dir,
                    env={DEFAULT_CONFIG_ENV: str(env_cfg)},
                ).health.port,
                19004,
            )
            self.assertEqual(
                resolve_config_path(state_dir=state_dir, env={}), state_cfg
            )
            with self.assertRaises(ConfigError):
                load_supervision_config(root / "missing.json", env={})
            self.assertIsInstance(SupervisionConfig(), SupervisionConfig)


class SupervisionWiringTests(unittest.TestCase):
    def test_health_bind_default_is_not_8789_and_config_is_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            default_host, default_port = resolve_health_bind(
                state_dir=state_dir, env={}
            )
            self.assertEqual(default_host, "127.0.0.1")
            self.assertNotEqual(default_port, 8789)
            self.assertEqual(default_port, DEFAULT_HEALTH_PORT)
            cfg_path = _write_config(
                state_dir / "supervision.json",
                {"version": 1, "health": {"host": "127.0.0.9", "port": 19005}},
            )
            self.assertEqual(
                resolve_health_bind(state_dir=state_dir, env={}),
                ("127.0.0.9", 19005),
            )
            self.assertEqual(
                resolve_health_bind(
                    state_dir=state_dir,
                    env={"AUTOPILOT_HEALTH_PORT": "19006"},
                ),
                ("127.0.0.9", 19006),
            )
            self.assertEqual(
                resolve_health_bind(
                    state_dir=state_dir,
                    host="127.0.0.3",
                    port=19007,
                    env={},
                ),
                ("127.0.0.3", 19007),
            )
            self.assertEqual(
                resolve_health_bind(
                    config_path=cfg_path, env={}, state_dir=Path(tmp) / "other"
                ),
                ("127.0.0.9", 19005),
            )

    def test_serve_health_default_uses_config_bind(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            cfg = _write_config(
                state_dir / "supervision.json",
                {"version": 1, "health": {"host": "127.0.0.1", "port": 19008}},
            )
            captured: dict[str, object] = {}

            class FakeServer:
                def serve_forever(self, poll_interval=0.2):
                    return None

                def server_close(self):
                    return None

            def fake_create(path, *, host, port):
                captured.update({"path": path, "host": host, "port": port})
                return FakeServer()

            with mock.patch(
                "autopilot.supervision.health.create_health_server",
                side_effect=fake_create,
            ):
                self.assertEqual(serve_health(state_dir, config_path=cfg, env={}), 0)
            self.assertEqual(captured["host"], "127.0.0.1")
            self.assertEqual(captured["port"], 19008)

    def test_watchdog_reads_config_and_env_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            cfg_path = _write_config(
                root / "supervision.json",
                {
                    "version": 1,
                    "watchdog": {
                        "interval_seconds": 17,
                        "startup_wait_seconds": 0.25,
                        "max_consecutive_failures": 4,
                        "log_file": "custom/watchdog.log",
                    },
                },
            )
            hooks = WatchdogHooks(state_dir, config_path=cfg_path, env={})
            self.assertEqual(hooks.loop_interval_seconds, 17.0)
            self.assertEqual(hooks.startup_wait_s, 0.25)
            self.assertEqual(hooks.max_consecutive_failures, 4)
            self.assertEqual(
                hooks.log_path, state_dir / "custom" / "watchdog.log"
            )
            env_hooks = WatchdogHooks(
                state_dir,
                config_path=cfg_path,
                env={"AUTOPILOT_WATCHDOG_MAX_FAILURES": "2"},
            )
            self.assertEqual(env_hooks.max_consecutive_failures, 2)
            explicit = WatchdogHooks(
                state_dir,
                config_path=cfg_path,
                env={"AUTOPILOT_WATCHDOG_MAX_FAILURES": "2"},
                max_consecutive_failures=1,
                startup_wait_s=1.0,
            )
            self.assertEqual(explicit.max_consecutive_failures, 1)
            self.assertEqual(explicit.startup_wait_s, 1.0)

    def test_alerts_read_config_dedupe_window_and_hooks(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            cfg_path = _write_config(
                state_dir / "supervision.json",
                {
                    "version": 1,
                    "alerts": {
                        "dedupe_window_seconds": 10,
                        "max_per_minute": 5,
                        "stdout": False,
                        "log_file": "custom-alerts.jsonl",
                        "webhook": None,
                        "command": "true",
                    },
                },
            )
            manager = AlertManager(state_dir, config_path=cfg_path, env={})
            self.assertEqual(manager.dedupe_window_seconds, 10.0)
            self.assertEqual(manager.max_per_minute, 5)
            self.assertEqual(manager.command, "true")
            self.assertEqual(manager.log_path, state_dir / "custom-alerts.jsonl")

            first = manager.emit(
                "stall", "one", ts="2027-01-01T00:00:00+00:00"
            )
            dup = manager.emit(
                "stall", "dup", ts="2027-01-01T00:00:00+00:00"
            )
            self.assertTrue(first.delivered)
            self.assertTrue(dup.deduped)
            # Same timestamp|event outside the configured dedupe window is new.
            after_window = manager.emit(
                "stall", "later", ts="2027-01-01T00:00:20+00:00"
            )
            self.assertTrue(after_window.delivered)
            self.assertFalse(after_window.deduped)

            env_manager = AlertManager(
                state_dir,
                config_path=cfg_path,
                env={"AUTOPILOT_ALERT_MAX_PER_MINUTE": "9"},
            )
            self.assertEqual(env_manager.max_per_minute, 9)

    def test_tui_status_reads_config_and_shows_health_alert_details(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            _write_config(
                state_dir / "supervision.json",
                {
                    "version": 1,
                    "health": {"host": "127.0.0.1", "port": 19009},
                    "alerts": {
                        "dedupe_window_seconds": 42,
                        "stdout": True,
                        "webhook": "http://127.0.0.1:9/hook",
                        "command": None,
                    },
                    "tui": {"banner": True},
                },
            )
            StateStore(state_dir).save(
                {
                    "repo": "<your-repo>",
                    "branch": "experimental",
                    "mode": "batch",
                    "status": "running",
                    "running": True,
                    "current_task": "t1",
                    "tasks": [{"id": "t1", "state": "running"}],
                }
            )
            (state_dir / "alerts.jsonl").write_text(
                json.dumps(
                    {
                        "ts": "2027-01-01T00:00:00+00:00",
                        "event": "crash",
                        "severity": "critical",
                        "message": "restart",
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            (state_dir / "alerts-state.json").write_text(
                json.dumps(
                    {
                        "delivered": 3,
                        "duplicates": 1,
                        "rate_limited": 2,
                        "delivery_failures": [{"event": "crash"}],
                    }
                ),
                encoding="utf-8",
            )
            projection = load_projection(state_dir, env={})
            self.assertTrue(projection.banner_enabled)
            self.assertEqual(projection.supervision["health_port"], 19009)
            self.assertEqual(
                projection.supervision["alert_dedupe_window_seconds"], 42.0
            )
            self.assertEqual(projection.alerts["total"], 1)
            self.assertEqual(projection.alerts["delivered"], 3)
            self.assertEqual(projection.alerts["delivery_failures"], 1)
            status = render_view(View.STATUS, projection)
            self.assertIn("health_live", status)
            self.assertIn("health_detail", status)
            self.assertIn("health_endpoint   : 127.0.0.1:19009", status)
            self.assertIn("alert_dedupe_s    : 42.0", status)
            self.assertIn("alert_destinations: file,stdout,webhook", status)
            self.assertIn("alerts_total      : 1", status)
            self.assertIn("alerts_delivered  : 3", status)
            self.assertIn("alerts_duplicates : 1", status)
            self.assertIn("alerts_rate_limited: 2", status)
            self.assertIn("alerts_failures   : 1", status)
            self.assertIn("alerts_last       : crash @ 2027-01-01T00:00:00+00:00", status)
            screen = render_screen(View.STATUS, projection, detail_open=True)
            self.assertIn('"health_port": 19009', screen)
            self.assertIn('"alerts"', screen)
            self.assertNotIn("http://127.0.0.1:9/hook", screen)
            no_banner = load_projection(state_dir, banner=False, env={})
            self.assertFalse(no_banner.banner_enabled)


if __name__ == "__main__":
    unittest.main()
