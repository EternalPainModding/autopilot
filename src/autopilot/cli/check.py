# SPDX-License-Identifier: Apache-2.0
"""Shared release gate: unit suite, CLI smoke, watchdog, health, product path.

Plan section: 11 (Testing & CI: users run the same gates locally; release gate
runs suite, guard tests, and real CLI smoke) and section 15 (Definition of
Done). Boundary: stdlib plus subprocess execution of the installed product
only; never imports legacy modules or provider/harness implementations.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Iterable, Sequence

STEP_NAMES: tuple[str, ...] = (
    "import",
    "lockfile",
    "supervision-config",
    "unit",
    "cli-help",
    "cli-dryrun",
    "cli-run",
    "state-assert",
    "watchdog-check",
    "health-endpoint",
    "check-list",
    "check-only",
    "console-bin",
    "tui-snap",
    "install-dryrun",
)


def _is_executable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def run_gate(
    root: Path,
    *,
    only: Sequence[str] | None = None,
    list_only: bool = False,
) -> int:
    """Run the shared release gate against ``root`` and return an exit code."""
    root = Path(root).resolve()
    if list_only:
        for name in STEP_NAMES:
            print(name)
        return 0
    if not root.is_dir():
        print(f"gate root is not a directory: {root}", file=sys.stderr)
        return 2
    selected: set[str]
    if only:
        selected = {name.strip() for name in only if name.strip()}
        unknown = sorted(selected - set(STEP_NAMES))
        if unknown:
            print(f"unknown gate step(s): {', '.join(unknown)}", file=sys.stderr)
            return 2
    else:
        selected = set(STEP_NAMES)

    venv_python = root / ".venv" / "bin" / "python"
    venv_autopilot = root / ".venv" / "bin" / "autopilot"
    have_venv = _is_executable(venv_python) and _is_executable(venv_autopilot)
    py = str(venv_python) if have_venv else "python3"
    if have_venv:
        ap = str(venv_autopilot)
    else:
        # CI path: an editable install (pip install -e .) puts the console
        # script on PATH; module steps run through PYTHONPATH=src above.
        ap = shutil.which("autopilot") or ""
    env = dict(os.environ)
    existing_pythonpath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{root / 'src'}:{existing_pythonpath}" if existing_pythonpath else str(root / "src")
    )
    fail = 0
    if not have_venv and not ap:
        print(
            "WARN no installed product - install first: "
            "python3 -m venv .venv && .venv/bin/pip install -e ."
        )

    with tempfile.TemporaryDirectory(prefix="autopilot-check-") as tmp_raw:
        tmp = Path(tmp_raw)

        def run_step(
            name: str,
            want: int,
            argv: list[str],
            *,
            expect: str | None = None,
            extra_env: dict[str, str] | None = None,
        ) -> tuple[bool, str]:
            nonlocal fail
            step_env = dict(env)
            if extra_env:
                step_env.update(extra_env)
            try:
                completed = subprocess.run(
                    argv,
                    cwd=str(root),
                    env=step_env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    check=False,
                )
                output = completed.stdout or ""
                got = completed.returncode
            except OSError as exc:
                output = f"failed to execute {argv[0]}: {exc}\n"
                got = 127
            (tmp / f"{name}.log").write_text(output, encoding="utf-8")
            ok = got == want and (expect is None or expect in output)
            if ok:
                print(f"OK   {name:<16} (exit {got})", flush=True)
            else:
                reason = f"exit {got}, want {want}"
                if expect is not None and expect not in output:
                    reason += f", missing {expect!r}"
                print(f"FAIL {name:<16} ({reason})", flush=True)
                tail = "\n".join(output.splitlines()[-12:])
                if tail:
                    print(f"     output:\n{tail}", flush=True)
                fail = 1
            return ok, output

        if "import" in selected:
            run_step(
                "import",
                0,
                [py, "-c", "import autopilot; print(autopilot.__version__)"],
            )
        if "lockfile" in selected:
            run_step(
                "lockfile",
                0,
                [py, "-m", "autopilot.cli.lockfile", "--root", str(root)],
                expect="lockfile ok",
            )
        if "supervision-config" in selected:
            run_step(
                "supervision-config",
                0,
                [
                    py,
                    "-m",
                    "autopilot.supervision.config",
                    "--validate",
                    "--root",
                    str(root),
                ],
                expect="supervision config ok",
            )
        if "unit" in selected:
            run_step(
                "unit",
                0,
                [py, "-m", "unittest", "discover", "-s", "src/tests"],
            )
        fixture = "src/tests/fixtures/sample-tasks.yaml"
        cli_run_ran = False

        def ensure_cli_run() -> None:
            nonlocal cli_run_ran
            if cli_run_ran:
                return
            cli_run_ran = True
            run_step(
                "cli-run",
                1,
                [
                    py,
                    "-m",
                    "autopilot.cli.main",
                    "run",
                    "--tasks",
                    fixture,
                    "--state-dir",
                    str(tmp / "run"),
                ],
            )

        if "cli-help" in selected:
            run_step("cli-help", 0, [py, "-m", "autopilot.cli.main", "--help"])
        if "cli-dryrun" in selected:
            run_step(
                "cli-dryrun",
                0,
                [
                    py,
                    "-m",
                    "autopilot.cli.main",
                    "run",
                    "--dry-run",
                    "--tasks",
                    fixture,
                    "--state-dir",
                    str(tmp / "dry"),
                ],
            )
        if "cli-run" in selected:
            ensure_cli_run()
        if "state-assert" in selected:
            # The assertion step must work in isolation (--only state-assert):
            # generate the run fixture when cli-run was not selected.
            ensure_cli_run()
            assert_code = (
                "import json,sys; d=sys.argv[1]; "
                "st=json.load(open(d+'/state.json')); "
                "led=[json.loads(l) for l in open(d+'/ledger.jsonl') if l.strip()]; "
                "sys.exit(0 if st.get('status')=='stopped_after_boundary' and "
                "any(e.get('kind')=='stop' and e.get('boundary') for e in led) else 1)"
            )
            run_step("state-assert", 0, [py, "-c", assert_code, str(tmp / "run")])

        watch_fixture = tmp / "watch"
        watch_fixture.mkdir(parents=True, exist_ok=True)
        (watch_fixture / "state.json").write_text(
            json.dumps({"version": 2, "status": "idle", "tasks": []}, indent=2) + "\n",
            encoding="utf-8",
        )
        watchdog_script = root / "bin" / "autopilot-watchdog.sh"
        if "watchdog-check" in selected:
            run_step(
                "watchdog-check",
                0,
                [
                    "bash",
                    str(watchdog_script),
                    "--check",
                    "--state-dir",
                    str(watch_fixture),
                    "--log-file",
                    str(watch_fixture / "logs" / "watchdog.log"),
                ],
                expect="health=idle healthy=True",
            )
        if "health-endpoint" in selected:
            health_code = (
                "import sys; "
                "from autopilot.supervision.health import health_endpoint_smoke; "
                "p=health_endpoint_smoke(sys.argv[1]); "
                "assert p['status'] in {'idle','running','degraded','stopped'}; "
                "print('health_status='+p['status'])"
            )
            run_step(
                "health-endpoint",
                0,
                [py, "-c", health_code, str(watch_fixture)],
                expect="health_status=idle",
            )
        if "check-list" in selected:
            command = (
                [ap, "check", "--list"]
                if have_venv
                else [py, "-m", "autopilot.cli.main", "check", "--list"]
            )
            run_step("check-list", 0, command, expect="watchdog-check")
        if "check-only" in selected:
            command = (
                [ap, "check", "--only", "import", "--root", str(root)]
                if have_venv
                else [
                    py,
                    "-m",
                    "autopilot.cli.main",
                    "check",
                    "--only",
                    "import",
                    "--root",
                    str(root),
                ]
            )
            run_step("check-only", 0, command, expect="GATE: ALL GREEN")
        if "console-bin" in selected:
            if ap:
                run_step("console-bin", 0, [ap, "--help"])
            else:
                print("FAIL console-bin      (no installed product - pip install -e . or venv)", flush=True)
                fail = 1
        if "tui-snap" in selected:
            if ap:
                run_step(
                    "tui-snap",
                    0,
                    [
                        ap,
                        "tui",
                        "--state-dir",
                        str(tmp / "run"),
                        "--export-snapshot",
                    ],
                )
            else:
                print("FAIL tui-snap        (no installed product - pip install -e . or venv)", flush=True)
                fail = 1
        if "install-dryrun" in selected:
            install_script = root / "src" / "install.sh"
            if install_script.is_file():
                run_step(
                    "install-dryrun",
                    0,
                    ["bash", str(install_script), "--dry-run"],
                    expect="post-install check ok",
                )
            else:
                print("FAIL install-dryrun   (src/install.sh missing)", flush=True)
                fail = 1

    if fail == 0:
        print("GATE: ALL GREEN")
    else:
        print("GATE: FAILURES PRESENT")
    return fail


def run_check_command(
    *,
    root: str | None = None,
    only: Iterable[str] | None = None,
    list_only: bool = False,
) -> int:
    root_path = Path(root) if root else Path.cwd()
    return run_gate(root_path, only=list(only or ()), list_only=list_only)


__all__ = ["STEP_NAMES", "run_check_command", "run_gate"]
