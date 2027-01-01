<!-- SPDX-License-Identifier: Apache-2.0 -->
# AGENTS.md — Autopilot

Concise guide for AI coding agents working in this repository. See
[README.md](README.md) for the full project overview and quickstart.

## Overview

- Autopilot is a self-hosted, provider-agnostic orchestration tool for coding
  agents: it runs tasks from `tasks.yaml`, verifies changes, and commits or
  pushes only when policy allows.
- Batch and endless modes, persistent state/ledger, TUI, watchdog, and BYOK
  (bring-your-own-key) provider configuration. No hosted control plane, no
  telemetry.

## Repo layout

- `src/autopilot/` — product package (src layout):
  - `cli/` — `autopilot` command line (`run`, `tui`, `health`, `check`, controls)
  - `core/` — models, state, ledger, queue, policy, process, registry
  - `supervisor/` — runner, verify, commit, fallback, stall, endless phase
  - `supervision/` — watchdog, health, alerts, central supervision config
  - `tui/` — Textual terminal operator view
  - `providers/` — provider registry, profiles, env placeholders
  - `harness/` — harness adapters (OpenCode default, `stub` for tests)
- `src/tests/` — unit/integration suite (`unittest`) and fixtures
- `bin/autopilot-check` — release gate entry point (delegates to `autopilot check`)
- `bin/autopilot-watchdog.sh` — watchdog wrapper (`--check`, `--fix`, `--loop`)
- `src/install.sh` / `src/uninstall.sh` — clean-room installer and uninstaller
- `src/requirements.lock` — hashed runtime dependency lock (PyYAML, Textual)
- `config/supervision.json` — watchdog, health, alerts, and TUI defaults
- `src/packaging/systemd/` — systemd user unit templates
- `docs/` — product docs (`PRODUCT_QUICKSTART.md`, `PRODUCT_OPERATIONS.md`,
  `PRODUCT_PLAN.md`, `PRODUCT_ROADMAP.md`) and screenshots under `docs/media/`
- `src/NOTES.md`, `src/CHANGELOG.md`, `src/RELEASE_READINESS.md` — engineering
  notes, changelog, and release evidence

## Setup

```bash
export AUTOPILOT_HOME="$PWD/.autopilot-state"   # writable state dir
./src/install.sh --dry-run                      # preview
./src/install.sh                                # creates .venv from hashed lock
```

- Requires Linux/WSL2/containers with `bash`, `git`, and Python 3.11+.
- `src/install.sh` creates `.venv`, installs from `src/requirements.lock` with
  `--require-hashes`, installs the checkout editable with `--no-deps`, creates
  `$AUTOPILOT_HOME/logs`, and verifies the CLI. It never reads or writes
  secrets.
- Optional flags: `--venv DIR`, `--home DIR`, `--tasks FILE`,
  `--with-systemd`, `--unit-dir DIR`.
- Provider access is environment-only: set `PROVIDER_A_KEY` (or the name named
  by your provider config) and point `AUTOPILOT_PROVIDERS_CONFIG` at your
  provider registry JSON; optionally `AUTOPILOT_MODEL_PROFILES`.
- Manual install alternative: `python3 -m venv .venv`,
  `.venv/bin/python -m pip install --require-hashes -r src/requirements.lock`,
  `.venv/bin/python -m pip install --no-deps -e .`.

## Common commands

```bash
# Headless run (dry run first, then real)
.venv/bin/autopilot run --dry-run --tasks src/tests/fixtures/sample-tasks.yaml \
  --state-dir "$AUTOPILOT_HOME"
.venv/bin/autopilot run --tasks tasks.yaml --state-dir "$AUTOPILOT_HOME"

# Terminal operator view
.venv/bin/autopilot tui --state-dir "$AUTOPILOT_HOME"
.venv/bin/autopilot tui --state-dir "$AUTOPILOT_HOME" --export-snapshot
.venv/bin/autopilot tui --state-dir "$AUTOPILOT_HOME" --view cost --export-snapshot

# Watchdog and health
bin/autopilot-watchdog.sh --check --state-dir "$AUTOPILOT_HOME"
bin/autopilot-watchdog.sh --fix --state-dir "$AUTOPILOT_HOME" --tasks tasks.yaml
bin/autopilot-watchdog.sh --loop 300 --state-dir "$AUTOPILOT_HOME" --tasks tasks.yaml
.venv/bin/autopilot health --state-dir "$AUTOPILOT_HOME" --json
.venv/bin/autopilot health --state-dir "$AUTOPILOT_HOME" --serve

# Operator controls
.venv/bin/autopilot stop --state-dir "$AUTOPILOT_HOME" --reason "pause"
.venv/bin/autopilot cost-brake --state-dir "$AUTOPILOT_HOME" --reason "budget"
.venv/bin/autopilot restart-stalled --state-dir "$AUTOPILOT_HOME"

# Release gate
bin/autopilot-check                  # or: autopilot check --root .
autopilot check --list               # list steps
autopilot check --only lockfile,unit # run selected steps
```

- The release gate prints `GATE: ALL GREEN` on success. It covers lockfile,
  supervision config, unit suite, CLI help/dry-run/real run, state assertions,
  watchdog, health endpoint, console entry point, TUI snapshot, and install
  dry-run.
- Headless exit codes: `0` completed, `1` partial failure/blocked, `2` config
  error, `3` cost stop, `4` STOP, `5` other error (including stalled).
- The sample fixture intentionally fails its third task, so a real run exits
  `1`.

## Tests

- The suite uses Python's standard-library `unittest` (not pytest).
- Run the unit suite directly:

  ```bash
  PYTHONPATH=src python3 -m unittest discover -s src/tests
  ```

- Current count: **359 tests** (`Ran 359 tests ... OK` with the pinned deps in
  `.venv`).
- Run the full release gate after changes: `bin/autopilot-check`.
- CI (`.github/workflows/ci.yml`) installs from the hashed lock and runs
  `bin/autopilot-check` on pushes/PRs to `main`.
- Add or update tests under `src/tests/` for behavior changes; do not weaken
  assertions or skip failing tests to hide bugs.

## Conventions

- **License:** Apache-2.0. Source files carry
  `SPDX-License-Identifier: Apache-2.0` (use `#` in Python/shell, `<!-- -->` in
  Markdown).
- **Python:** 3.11+; `src/` layout. Runtime dependencies are pinned in
  `pyproject.toml` and `src/requirements.lock` (PyYAML, Textual); prefer stdlib.
- **Import boundaries:** keep modules inward-only (`core` <- `providers`/`harness`,
  `core` <- `supervision`; TUI reads state/ledger projections only); see
  `src/tests/test_import_boundaries.py`.
- **Secrets:** environment-only (BYOK). No hard-coded providers or inline
  secrets; provider/profile config references env var names (`api_key_env`,
  `{env:NAME}`). Redaction applies to logs, ledger, alerts, errors, and TUI.
- **Docs:** English. `README.de.md` is the German translation; keep it in sync
  when changing `README.md`. Product docs live under `docs/`.
- **Commits:** conventional-commit style, e.g. `feat(scope): ...`,
  `fix(scope): ...`, `docs: ...`.
- **Verification before finishing:** syntax-check touched files, run the unit
  suite, and run `bin/autopilot-check`.

## Gotchas

- **State dir:** set `AUTOPILOT_HOME` or pass `--state-dir` (default
  `~/.local/state/autopilot`). It holds `state.json`, `ledger.jsonl`, `STOP`,
  PID/lock files, alerts, and logs. Never commit it; `src/uninstall.sh` removes
  only the project venv and generated systemd units, never state, ledger, logs,
  STOP, tasks, repositories, or secrets.
- **Never commit secrets** (API keys, `.env` files, tokens). Use env vars and
  `{env:NAME}` placeholders only.
- **Branches:** `main` is the release branch; `experimental` is the development
  branch. Autonomous runs refuse `main`/`master` as a baseline `branch` in
  `tasks.yaml`.
- **Health bind:** defaults to `127.0.0.1:18765` (not a common dev/proxy port).
  Override only explicitly via `--host`/`--port` or
  `AUTOPILOT_HEALTH_HOST`/`AUTOPILOT_HEALTH_PORT`.
- **STOP:** blocks new claims and is honored by the watchdog; the watchdog never
  clears STOP. A cost brake stops paid work and is observable in state/ledger.
