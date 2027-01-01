# SPDX-License-Identifier: Apache-2.0
"""Product install/uninstall and shared gate CLI tests.

Plan section: 10 (Operations quickstart/install), 11 (same gates locally and
in CI), WS-7 (idempotent safe installer, no secrets), and R5 install checks.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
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
from autopilot.cli.main import main

REPO_ROOT = Path(__file__).resolve().parents[2]


class GateCommandTests(unittest.TestCase):
    def test_check_list_and_only_import(self):
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["check", "--list"])
        self.assertEqual(code, 0, err.getvalue())
        lines = [line.strip() for line in out.getvalue().splitlines() if line.strip()]
        self.assertEqual(tuple(lines), STEP_NAMES)
        for expected in ("unit", "watchdog-check", "health-endpoint", "tui-snap"):
            self.assertIn(expected, lines)

        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["check", "--only", "import", "--root", str(REPO_ROOT)])
        self.assertEqual(code, 0, out.getvalue() + err.getvalue())
        self.assertIn("OK   import", out.getvalue())
        self.assertIn("GATE: ALL GREEN", out.getvalue())

    def test_check_unknown_step_is_config_error(self):
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["check", "--only", "does-not-exist"])
        self.assertEqual(code, 2)
        self.assertIn("unknown gate step", err.getvalue())


class NewShippedSurfaceGuardTests(unittest.TestCase):
    def test_new_scripts_and_templates_have_spdx_and_no_personal_names(self):
        import re

        patterns = [
            re.compile(r"/home/"),
            re.compile(r"/Users/"),
            re.compile(r"~/.local"),
            re.compile(r"\bhermes\b", re.IGNORECASE),
            re.compile(r"\bnvidia\b", re.IGNORECASE),
            re.compile(r"anomaly\s+studio", re.IGNORECASE),  # legacy brand guard
            re.compile(r"\bopenrouter\b", re.IGNORECASE),
            re.compile(r"sk-[A-Za-z0-9]{8,}"),
        ]
        files = [
            REPO_ROOT / "src" / "install.sh",
            REPO_ROOT / "src" / "uninstall.sh",
            REPO_ROOT / "bin" / "autopilot-watchdog.sh",
            REPO_ROOT / "bin" / "autopilot-check",
            *sorted((REPO_ROOT / "src" / "packaging" / "systemd").glob("*.in")),
        ]
        for path in files:
            with self.subTest(path=str(path)):
                text = path.read_text(encoding="utf-8")
                self.assertIn("SPDX-License-Identifier: Apache-2.0", text)
                for pattern in patterns:
                    self.assertIsNone(pattern.search(text), pattern.pattern)


class InstallScriptTests(unittest.TestCase):
    def test_install_dry_run_verifies_cli_without_installing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            venv = root / "venv-not-created"
            env = dict(os.environ)
            env["PYTHON"] = sys.executable
            env["AUTOPILOT_VENV"] = str(venv)
            env["AUTOPILOT_HOME"] = str(root / "home")
            env["HOME"] = str(root / "userhome")
            result = subprocess.run(
                ["bash", str(REPO_ROOT / "src" / "install.sh"), "--dry-run"],
                cwd=str(REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("post-install check ok", result.stdout)
            self.assertFalse(venv.exists())
            self.assertFalse((root / "home").exists())

    def test_uninstall_dry_run_and_real_removal_preserve_user_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            venv = root / "venv"
            (venv / "bin").mkdir(parents=True)
            (venv / "bin" / "python").write_text("", encoding="utf-8")
            units = root / "units"
            units.mkdir()
            for name in (
                "autopilot.service",
                "autopilot-watchdog.service",
                "autopilot-watchdog.timer",
            ):
                (units / name).write_text("[Unit]\n", encoding="utf-8")
            state_dir = root / "state"
            state_dir.mkdir()
            (state_dir / "state.json").write_text('{"status":"idle"}\n', encoding="utf-8")
            (state_dir / "ledger.jsonl").write_text("", encoding="utf-8")
            (state_dir / "STOP").write_text("keep me\n", encoding="utf-8")
            env = dict(os.environ)
            env["HOME"] = str(root / "userhome")
            env["AUTOPILOT_HOME"] = str(state_dir)

            dry = subprocess.run(
                [
                    "bash",
                    str(REPO_ROOT / "src" / "uninstall.sh"),
                    "--dry-run",
                    "--venv",
                    str(venv),
                    "--unit-dir",
                    str(units),
                ],
                cwd=str(REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
            self.assertTrue(venv.exists())
            self.assertTrue((units / "autopilot.service").exists())

            real = subprocess.run(
                [
                    "bash",
                    str(REPO_ROOT / "src" / "uninstall.sh"),
                    "--venv",
                    str(venv),
                    "--unit-dir",
                    str(units),
                ],
                cwd=str(REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(real.returncode, 0, real.stdout + real.stderr)
            self.assertFalse(venv.exists())
            self.assertFalse((units / "autopilot.service").exists())
            self.assertFalse((units / "autopilot-watchdog.timer").exists())
            self.assertTrue((state_dir / "state.json").exists())
            self.assertTrue((state_dir / "STOP").exists())
            self.assertEqual(
                (state_dir / "STOP").read_text(encoding="utf-8"), "keep me\n"
            )


if __name__ == "__main__":
    unittest.main()
