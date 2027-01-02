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
  `PRODUCT_PLAN.md`, `PRODUCT_ROADMAP.md`) and media under `docs/media/`
- `src/CHANGELOG.md` — user-facing release notes
- `src/NOTES.md`, `src/RELEASE_READINESS.md`, `src/CLEAN_ENV_VERIFICATION.md` —
  internal engineering documents (not user-facing guides)
- `CONTRIBUTING.md`, `SECURITY.md`, `.gitignore` — contribution/security
  guidance and local hygiene

## Setup

```bash
export AUTOPILOT_HOME="$PWD/.autopilot-state"   # writable state dir
./src/install.sh --dry-run                      # works without PyYAML/.venv
./src/install.sh                                # creates .venv from hashed lock
```

- Requires Linux/WSL2/containers with `bash`, `git`, Python 3.11+, and (for
  real runs) OpenCode (`opencode --version` or `AUTOPILOT_OPENCODE_BIN`).
- `src/install.sh` runs an `opencode` preflight (warns if missing), creates
  `.venv`, installs from `src/requirements.lock` with `--require-hashes`,
  installs the checkout editable with `--no-deps`, creates
  `$AUTOPILOT_HOME/logs`, and verifies the CLI. It never reads or writes
  secrets. Use `.venv/bin/autopilot` explicitly or `source .venv/bin/activate`.
- A missing harness binary on a real run is exit `2` with an actionable
  message; `autopilot run` with no tasks file is also exit `2` (cron safety).
- Optional flags: `--venv DIR`, `--home DIR`, `--tasks FILE`,
  `--with-systemd`, `--unit-dir DIR`.
- Provider metadata is environment-only: point `AUTOPILOT_PROVIDERS_CONFIG` at
  your provider registry JSON and optionally `AUTOPILOT_MODEL_PROFILES` at your
  model profiles JSON; set `PROVIDER_A_KEY` (or the name named by your provider
  config) only if your harness expects it. Provider and profile files are
  metadata/status only: OpenCode owns the actual provider endpoint/auth config;
  Autopilot passes only the model id plus an allowlisted environment (including
  provider env names from the registry).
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

# Operator controls (STOP is cooperative: active task finishes and can commit)
.venv/bin/autopilot --version
.venv/bin/autopilot stop --state-dir "$AUTOPILOT_HOME" --reason "pause"
.venv/bin/autopilot cost-brake --state-dir "$AUTOPILOT_HOME" --reason "budget"
.venv/bin/autopilot restart-stalled --state-dir "$AUTOPILOT_HOME"
.venv/bin/autopilot retry --state-dir "$AUTOPILOT_HOME"   # requeue blocked/failed

# Release gate
bin/autopilot-check                  # or: autopilot check --root .
.venv/bin/autopilot check --list               # list steps
.venv/bin/autopilot check --only lockfile,unit # run selected steps
```

- The release gate prints `GATE: ALL GREEN` on success. It covers lockfile,
  supervision config, unit suite, CLI help/dry-run/real run, state assertions,
  watchdog, health endpoint, console entry point, TUI snapshot, and install
  dry-run.
- Headless exit codes: `0` completed, `1` partial failure (failed/blocked
  task, verify failure, push failure, or `--max-tasks` truncation with work
  remaining), `2` config error (including missing tasks file, missing
  `{env:NAME}` placeholder, or missing harness binary), `3` cost stop, `4`
  STOP, `5` other error (including `stall_policy: end_run`; the default
  `stop_process_group` stall fails/blocks the task and exits `1`).
- The sample fixture intentionally fails its third task, so a real run exits
  `1`.

## Tests

- The suite uses Python's standard-library `unittest` (not pytest).
- Run the full suite with the pinned deps (`.venv`):

  ```bash
  PYTHONPATH=src .venv/bin/python -m unittest discover -s src/tests
  ```

- Current count: **593 tests** (`Ran 593 tests ... OK with the pinned deps in
  `.venv`, zero skips). A system Python without Textual skips the optional
  Textual tests (23 skips); use `.venv/bin/python` for the full zero-skip
  suite.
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
  when changing `README.md` (including the language switcher). User docs live
  under `docs/`; `src/NOTES.md`, `src/RELEASE_READINESS.md`, and
  `src/CLEAN_ENV_VERIFICATION.md` are internal and must not be linked from
  user-facing guides. Source of truth: Quickstart for first-run/task schema/TUI
  keys, Operations for supervision/config/recovery, Plan for architecture,
  Changelog for release notes.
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
- **Branches/git safety:** `main` is the release branch. Runs refuse protected
  baseline branches (`main`/`master`) unless
  `AUTOPILOT_ALLOW_PROTECTED_BRANCH=1`; the task branch is checked out/created
  before work. Commits stage only task-owned paths (never blind `git add -A`),
  leave pre-existing dirty/untracked files alone, and exclude the state
  directory even inside the repo. The actual branch is re-checked before
  commit/push; push failures are non-success (exit `1`).
- **Health bind:** defaults to `127.0.0.1:18765` (not a common dev/proxy port).
  Override only explicitly via `--host`/`--port`, the supervision config
  (`health.host`/`health.port`), or
  `AUTOPILOT_HEALTH_HOST`/`AUTOPILOT_HEALTH_PORT`.
- **STOP:** cooperative — blocks new claims, atomically marks queued tasks
  stopped, and the active task runs to completion and can commit. The watchdog
  never clears STOP. A cost brake stops paid work and is observable in
  state/ledger.
- **Cost cap:** `AUTOPILOT_MAX_TASK_COST_USD` is enforced on reported cost.
  Unknown pre-claim estimates are allowed by default (OpenCode has no reliable
  estimate); `AUTOPILOT_COST_CAP_REQUIRE_ESTIMATE=1` opts into fail-closed
  pre-claim blocking. Spend already over the cap is enforced pre-claim too: a
  cost-blocked task is not re-claimed for another paid attempt. Boolean policy
  env flags reject malformed values (exit `2`) instead of silently defaulting.
- **Verify fail-closed:** `verify: true` with empty `verify_commands` fails
  unless verification is explicitly disabled (`verify: false` or
  `AUTOPILOT_REQUIRE_VERIFY=0`).
- **Secrets:** resolved `{env:NAME}` provider/profile values are not persisted
  into `state.json`; harness and verify children get a minimal allowlisted
  environment (provider env names from the registry are forwarded to the
  harness only).
