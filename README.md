<!-- SPDX-License-Identifier: Apache-2.0 -->
# Autopilot

Autopilot is a self-hosted, provider-agnostic orchestration tool for coding
agents. Give it a repository and a task list; it runs your agent harness, runs
your verification commands, commits only verified work, pushes only when your
policy allows it, and moves on to the next task.

**Yours by design:** your repository, keys, endpoint, runtime, and stop button
stay yours. There is no cloud account, no hosted control plane, and no
telemetry. Secrets are **env-only** and never stored in config, state, or logs.

> **Lineage:** Autopilot began as a private tool (v0.1) that proved the approach
> in daily use. v0.2 is the clean, self-hosted, community-ready rewrite.

## Core features at a glance

- **Batch mode** over `tasks.yaml` v2: ordering, dependencies, bounded retries,
  and an optional `stop_after` boundary.
- **Endless mode**: supervised rounds with theme rotation, persistent memory,
  pre-start snapshots, and a consecutive-failure limit.
- **Safe by default**: verification gates before commit, policy-gated commit and
  push, hard per-task cost caps, model fallback chains, and activity-window
  stall detection.
- **Crash-tolerant state**: atomic `state.json`, append-only `ledger.jsonl`,
  quarantine/rebuild, and a policy-mediated STOP sentinel plus cost brake.
- **Terminal-first operator view (TUI)** with five switchable panels, plus
  headless/CI mode with deterministic exit codes.
- **Neutral supervision**: watchdog (`--check`, `--fix`, `--loop`), optional
  systemd user units, cron mode, local health endpoint, and deduplicated,
  redacted alerts.

## Requirements

- Linux (or WSL2/containers) with `bash`, `git`, and Python **3.11+**.
- A provider endpoint and your own API key in the environment (or a local
  OpenAI-compatible server with no key), plus the configured harness binary
  (OpenCode is the default).
- Runtime dependencies are pinned with hashes in `src/requirements.lock`.

## Quickstart

```bash
git clone <your-repo-url> autopilot
cd autopilot
export AUTOPILOT_HOME="$PWD/.autopilot-state"
./src/install.sh --dry-run        # preview, no changes
./src/install.sh                  # creates .venv, installs from hashed lock
```

`src/install.sh` never reads or writes secrets. It creates `.venv`, installs
the pinned dependencies and the editable package, creates
`$AUTOPILOT_HOME/logs`, and verifies the CLI.

### 1. Configure your provider (BYOK, env-only)

```bash
export PROVIDER_A_KEY="<your-api-key>"
export AUTOPILOT_PROVIDERS_CONFIG="$PWD/providers.json"
export AUTOPILOT_MODEL_PROFILES="$PWD/model_profiles.json"
```

Provider and model-profile JSON use placeholders such as
`"api_key_env": "PROVIDER_A_KEY"`; inline secret fields are rejected. See
[`docs/PRODUCT_QUICKSTART.md`](docs/PRODUCT_QUICKSTART.md) for complete examples.

### 2. Write a task list (`tasks.yaml` v2)

```yaml
version: 2
defaults:
  repo: <your-repo>                 # path to your local checkout
  branch: work/autopilot            # main/master are refused for autonomous runs
  model: provider-a/model-a
  harness: opencode                 # or "stub" for a deterministic smoke run
  verify: true
  commit_required: true
  retries: 1
tasks:
  - id: t1
    title: First verified task
    prompt: Make a small, focused change described here.
    verify_commands:
      - "python3 -m unittest discover -s tests"
```

### 3. Run it

```bash
# safe smoke path (deterministic stub harness, no network/key)
autopilot run --dry-run --tasks src/tests/fixtures/sample-tasks.yaml \
  --state-dir "$AUTOPILOT_HOME"
autopilot run --tasks src/tests/fixtures/sample-tasks.yaml \
  --state-dir "$AUTOPILOT_HOME"

# your own tasks, headless (cron/systemd/CI friendly)
autopilot run --tasks tasks.yaml --state-dir "$AUTOPILOT_HOME"

# terminal operator view
autopilot tui --state-dir "$AUTOPILOT_HOME"
```

TUI keys: `1`–`5` switch views (Batch/Queue, Live Ledger, Run & Cost, Provider
Status, Status), `Tab`/`Shift-Tab` cycle, `j`/`k`/arrows move, `Enter` opens
detail, `Esc` backs out, `?` shows help, `q` quits, `s` requests STOP, `b`
engages the cost brake, `r` requeues a stalled task.

Exit codes: `0` completed, `1` partial failure/blocked, `2` configuration error,
`3` cost stop, `4` STOP, `5` other error (including stalled).

## Supervision

```bash
bin/autopilot-watchdog.sh --check --state-dir "$AUTOPILOT_HOME"
bin/autopilot-watchdog.sh --fix --state-dir "$AUTOPILOT_HOME" --tasks tasks.yaml
bin/autopilot-watchdog.sh --loop 300 --state-dir "$AUTOPILOT_HOME" --tasks tasks.yaml

# optional systemd user units (or use cron)
./src/install.sh --with-systemd --home "$AUTOPILOT_HOME"

# local health report / loopback health server (127.0.0.1:18765 by default)
autopilot health --state-dir "$AUTOPILOT_HOME" --json
autopilot health --state-dir "$AUTOPILOT_HOME" --serve
```

The watchdog is PID-safe, refuses duplicate leaders, cleans up orphan process
groups, requeues stale leases, honors STOP, and bounds restart failures.

## Verify your install

```bash
bin/autopilot-check                 # shared release gate -> GATE: ALL GREEN
PYTHONPATH=src python3 -m unittest discover -s src/tests
```

`bin/autopilot-check` verifies the hashed lockfile, central supervision config,
unit suite, CLI smoke, state assertions, watchdog, health endpoint, console
entry point, TUI snapshot, and install dry-run. The same gate runs in CI.

## Documentation

- [`docs/PRODUCT_QUICKSTART.md`](docs/PRODUCT_QUICKSTART.md) — first run, task
  schema, provider and profile config.
- [`docs/PRODUCT_OPERATIONS.md`](docs/PRODUCT_OPERATIONS.md) — supervision,
  configuration reference, recovery runbook, upgrade and uninstall.
- [`docs/PRODUCT_PLAN.md`](docs/PRODUCT_PLAN.md) — full product plan and
  architecture boundaries.
- [`docs/PRODUCT_ROADMAP.md`](docs/PRODUCT_ROADMAP.md) — milestones and future
  direction.
- [`src/RELEASE_READINESS.md`](src/RELEASE_READINESS.md) — verification evidence
  and Definition-of-Done status.
- [`src/CHANGELOG.md`](src/CHANGELOG.md) — release notes and version history.
- [`src/CLEAN_ENV_VERIFICATION.md`](src/CLEAN_ENV_VERIFICATION.md),
  [`src/THIRD_PARTY_NOTICES.md`](src/THIRD_PARTY_NOTICES.md),
  [`src/NOTES.md`](src/NOTES.md) — clean-environment evidence, dependency
  provenance, and engineering notes.

## License and provenance

Apache-2.0 ([`LICENSE`](LICENSE)). Product source, scripts, templates, and docs
carry `SPDX-License-Identifier: Apache-2.0`. Dependency licenses and sources are
listed in [`src/THIRD_PARTY_NOTICES.md`](src/THIRD_PARTY_NOTICES.md). Autopilot
is a clean-room implementation; no legacy or third-party implementation code is
copied.
