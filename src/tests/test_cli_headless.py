# SPDX-License-Identifier: Apache-2.0
"""Headless CLI end-to-end tests: run, dry-run, exit codes, state/ledger.

Plan section: 4 (headless/CI deterministic exit codes, batch run) and section
10 (Operations: CLI reference).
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

from autopilot.cli.main import ExitCode, main
from autopilot.core.ledger import Ledger
from autopilot.core.state import StateStore

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "sample-tasks.yaml"


def _run_cli(argv: list[str], env_home: str, extra_env: dict[str, str] | None = None):
    out = io.StringIO()
    err = io.StringIO()
    env = {
        "AUTOPILOT_HOME": env_home,
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
    }
    if extra_env:
        env.update(extra_env)
    with mock.patch.dict(os.environ, env, clear=True):
        with redirect_stdout(out), redirect_stderr(err):
            code = main(argv)
    return code, out.getvalue(), err.getvalue()


def _write_tasks(path: Path, *, commit_required: bool = False, extra: str = "") -> None:
    path.write_text(
        "version: 2\n"
        "defaults:\n"
        "  repo: src/tests/fixtures/demo-repo\n"
        "  branch: experimental\n"
        "  model: provider-a/model-a\n"
        "  harness: stub\n"
        f"  commit_required: {'true' if commit_required else 'false'}\n"
        "tasks:\n"
        "  - id: t1\n"
        "    title: First\n"
        "    prompt: do one\n"
        "    verify_commands:\n"
        "      - 'python3 -c \"print(1)\"'\n"
        "  - id: t2\n"
        "    title: Second\n"
        "    prompt: do two\n"
        "    deps: [t1]\n"
        "    verify_commands:\n"
        "      - 'python3 -c \"print(2)\"'\n"
        f"{extra}",
        encoding="utf-8",
    )


class CliHeadlessTests(unittest.TestCase):
    def test_sample_fixture_dry_run_does_not_write_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            code, out, err = _run_cli(
                [
                    "run",
                    "--dry-run",
                    "--tasks",
                    str(FIXTURE),
                    "--state-dir",
                    str(state_dir),
                ],
                str(state_dir),
            )
            self.assertEqual(code, int(ExitCode.OK), err)
            self.assertIn("t1: ready", out)
            self.assertIn("t2: pending", out)
            self.assertIn("stop_after=t3", out)
            self.assertFalse((state_dir / "state.json").exists())
            self.assertFalse((state_dir / "ledger.jsonl").exists())

    def test_sample_fixture_real_run_partial_failure_exit_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            code, out, err = _run_cli(
                [
                    "run",
                    "--tasks",
                    str(FIXTURE),
                    "--state-dir",
                    str(state_dir),
                ],
                str(state_dir),
            )
            self.assertEqual(code, int(ExitCode.PARTIAL_FAILURE), err)
            self.assertIn("outcome=partial_failure", out)
            state = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
            by_id = {task["id"]: task for task in state["tasks"]}
            self.assertEqual(by_id["t1"]["state"], "done")
            self.assertEqual(by_id["t2"]["state"], "done")
            self.assertEqual(by_id["t3"]["state"], "failed")
            self.assertEqual(state["stop_reason"], "stop_after:t3")
            ledger = Ledger(state_dir / "ledger.jsonl")
            kinds = [event["kind"] for event in ledger.read_all()]
            for expected in ("start", "verify_failed", "completed", "cost", "stop"):
                self.assertIn(expected, kinds)

    def test_clean_run_exit_0(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            tasks = Path(tmp) / "tasks.yaml"
            _write_tasks(tasks)
            code, out, err = _run_cli(
                ["run", "--tasks", str(tasks), "--state-dir", str(state_dir)],
                str(state_dir),
            )
            self.assertEqual(code, int(ExitCode.OK), err)
            self.assertIn("outcome=completed", out)
            state = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["status"], "completed")
            self.assertTrue(all(task["state"] == "done" for task in state["tasks"]))

    def test_stop_file_returns_stop_exit_4_and_records_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            tasks = Path(tmp) / "tasks.yaml"
            _write_tasks(tasks)
            StateStore(state_dir).request_stop("operator pause")
            code, _out, err = _run_cli(
                ["run", "--tasks", str(tasks), "--state-dir", str(state_dir)],
                str(state_dir),
            )
            self.assertEqual(code, int(ExitCode.STOP))
            self.assertIn("STOP", err)
            state = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["status"], "stopped")
            self.assertEqual(state["stop_reason"], "operator pause")
            events = Ledger(state_dir / "ledger.jsonl").read_all()
            stops = [event for event in events if event["kind"] == "stop"]
            self.assertEqual(stops[-1]["reason"], "operator pause")

    def test_cost_cap_returns_cost_stop_exit_3(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            tasks = Path(tmp) / "tasks.yaml"
            _write_tasks(tasks)
            code, out, err = _run_cli(
                ["run", "--tasks", str(tasks), "--state-dir", str(state_dir)],
                str(state_dir),
                extra_env={
                    "AUTOPILOT_MAX_TASK_COST_USD": "0.10",
                    "AUTOPILOT_COST_CAP_REQUIRE_ESTIMATE": "1",
                },
            )
            self.assertEqual(code, int(ExitCode.COST_STOP), err)
            self.assertIn("outcome=cost_stopped", out)
            state = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["status"], "cost_stopped")
            kinds = [e["kind"] for e in Ledger(state_dir / "ledger.jsonl").read_all()]
            self.assertIn("cost_blocked", kinds)
            self.assertIn("cost_stop", kinds)

    def test_config_errors_return_exit_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            tasks = Path(tmp) / "tasks.yaml"
            tasks.write_text(
                "version: 2\nstop_after: nope\ntasks:\n  - id: t1\n",
                encoding="utf-8",
            )
            code, _out, err = _run_cli(
                ["run", "--tasks", str(tasks), "--state-dir", str(state_dir)],
                str(state_dir),
            )
            self.assertEqual(code, int(ExitCode.CONFIG_ERROR))
            self.assertIn("configuration error", err)

            good_tasks = Path(tmp) / "good.yaml"
            _write_tasks(good_tasks)
            missing_providers = Path(tmp) / "missing-providers.json"
            code, _out, err = _run_cli(
                [
                    "run",
                    "--tasks",
                    str(good_tasks),
                    "--state-dir",
                    str(state_dir),
                    "--providers-config",
                    str(missing_providers),
                ],
                str(state_dir),
            )
            self.assertEqual(code, int(ExitCode.CONFIG_ERROR))
            self.assertIn("configuration error", err)

    def test_provider_and_profile_configs_are_loaded_in_cli_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            tasks = Path(tmp) / "tasks.yaml"
            tasks.write_text(
                "version: 2\n"
                "defaults:\n"
                "  repo: src/tests/fixtures/demo-repo\n"
                "  branch: experimental\n"
                "  model: profile-a\n"
                "  harness: stub\n"
                "  commit_required: false\n"
                "tasks:\n"
                "  - id: t1\n"
                "    title: Profile task\n"
                "    prompt: do\n"
                "    verify_commands:\n"
                "      - 'python3 -c \"print(1)\"'\n",
                encoding="utf-8",
            )
            providers = Path(tmp) / "providers.json"
            providers.write_text(
                json.dumps(
                    {
                        "providers": [
                            {
                                "name": "provider-a",
                                "base_url": "http://{env:PROVIDER_HOST}:9000/v1",
                                "api_key_env": "PROVIDER_A_KEY",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            profiles = Path(tmp) / "model_profiles.json"
            profiles.write_text(
                json.dumps(
                    {
                        "profiles": {
                            "profile-a": {
                                "model": "provider-a/model-a",
                                "provider": "provider-a",
                                "source": "vendor documentation",
                                "notes": "host {env:PROVIDER_HOST}",
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            code, out, err = _run_cli(
                [
                    "run",
                    "--tasks",
                    str(tasks),
                    "--state-dir",
                    str(state_dir),
                    "--providers-config",
                    str(providers),
                    "--model-profiles",
                    str(profiles),
                ],
                str(state_dir),
                extra_env={
                    "PROVIDER_HOST": "127.0.0.1",
                    "PROVIDER_A_KEY": "secret-value",
                },
            )
            self.assertEqual(code, int(ExitCode.OK), err)
            state = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["providers"][0]["name"], "provider-a")
            self.assertEqual(state["providers"][0]["status"], "configured")
            self.assertNotIn(
                "secret-value", (state_dir / "state.json").read_text(encoding="utf-8")
            )
            events = Ledger(state_dir / "ledger.jsonl").read_all()
            starts = [e for e in events if e["kind"] == "start"]
            self.assertEqual(starts[0]["model"], "provider-a/model-a")
            self.assertEqual(starts[0]["source"], "vendor documentation")

    def test_rebuild_state_flag_recovers_completed_task_from_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            state_dir.mkdir(parents=True)
            tasks = Path(tmp) / "tasks.yaml"
            tasks.write_text(
                "version: 2\n"
                "defaults:\n"
                "  repo: src/tests/fixtures/demo-repo\n"
                "  branch: experimental\n"
                "  model: provider-a/model-a\n"
                "  harness: stub\n"
                "  commit_required: false\n"
                "tasks:\n"
                "  - id: t1\n"
                "    title: Already done\n"
                "    prompt: do\n",
                encoding="utf-8",
            )
            ledger = Ledger(state_dir / "ledger.jsonl")
            ledger.append("task_transition", task_id="t1", old="pending", new="ready")
            ledger.append("start", task_id="t1", attempt=1, model="provider-a/model-a")
            ledger.append("completed", task_id="t1", attempt=1)
            (state_dir / "state.json").write_text("{corrupt", encoding="utf-8")
            code, out, err = _run_cli(
                [
                    "run",
                    "--tasks",
                    str(tasks),
                    "--state-dir",
                    str(state_dir),
                    "--rebuild-state",
                ],
                str(state_dir),
            )
            self.assertEqual(code, int(ExitCode.OK), err)
            self.assertIn("outcome=completed", out)
            events = Ledger(state_dir / "ledger.jsonl").read_all()
            self.assertIn("state_rebuilt", [event["kind"] for event in events])
            starts = [event for event in events if event["kind"] == "start"]
            self.assertEqual(len(starts), 1)
            state = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["tasks"][0]["state"], "done")


def _write_endless_registry(
    path: Path, *, models: str, fallback_model: str = "endless-fb"
) -> None:
    """Write a minimal endless-only registry for a dry-run.

    ``models``/``fallback_model`` are YAML fragments so malformed variants
    (int, mapping, list with empties) can be tested verbatim.
    """
    path.write_text(
        "version: 2\n"
        "defaults:\n"
        "  repo: src/tests/fixtures/demo-repo\n"
        "  branch: experimental\n"
        "  model: provider-a/model-a\n"
        "  harness: stub\n"
        "  fallback_model: defaults-fb\n"
        "endless:\n"
        "  enabled: true\n"
        "  model: base-m\n"
        f"  fallback_model: {fallback_model}\n"
        f"  models: {models}\n"
        "  repos:\n"
        "    - repo: src/tests/fixtures/demo-repo\n"
        "  themes:\n"
        "    - endless test theme\n"
        "tasks: []\n",
        encoding="utf-8",
    )


class EndlessModelsCliTests(unittest.TestCase):
    def test_valid_endless_models_and_fallback_dry_run_exit_0(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks = Path(tmp) / "tasks.yaml"
            _write_endless_registry(tasks, models="[m1, m2]")
            code, out, err = _run_cli(
                [
                    "run",
                    "--dry-run",
                    "--tasks",
                    str(tasks),
                    "--state-dir",
                    str(Path(tmp) / "state"),
                ],
                str(Path(tmp) / "state"),
            )
            self.assertEqual(code, int(ExitCode.OK), err)
            self.assertIn("endless=enabled", out)

    def test_malformed_endless_models_exit_2(self):
        for models in ("[123]", '{"a": 1}', "5", "[1, 'two']", '["ok", ""]'):
            with self.subTest(models=models):
                with tempfile.TemporaryDirectory() as tmp:
                    tasks = Path(tmp) / "tasks.yaml"
                    _write_endless_registry(tasks, models=models)
                    code, _out, err = _run_cli(
                        [
                            "run",
                            "--dry-run",
                            "--tasks",
                            str(tasks),
                            "--state-dir",
                            str(Path(tmp) / "state"),
                        ],
                        str(Path(tmp) / "state"),
                    )
                    self.assertEqual(code, int(ExitCode.CONFIG_ERROR), err)
                    self.assertIn("models", err)

    def test_malformed_endless_fallback_model_exit_2(self):
        for fallback in ("123", "true", '{"a": 1}', "[1]"):
            with self.subTest(fallback=fallback):
                with tempfile.TemporaryDirectory() as tmp:
                    tasks = Path(tmp) / "tasks.yaml"
                    _write_endless_registry(
                        tasks, models="[m1, m2]", fallback_model=fallback
                    )
                    code, _out, err = _run_cli(
                        [
                            "run",
                            "--dry-run",
                            "--tasks",
                            str(tasks),
                            "--state-dir",
                            str(Path(tmp) / "state"),
                        ],
                        str(Path(tmp) / "state"),
                    )
                    self.assertEqual(code, int(ExitCode.CONFIG_ERROR), err)
                    self.assertIn("fallback_model", err)


if __name__ == "__main__":
    unittest.main()
