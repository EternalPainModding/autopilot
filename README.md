<!-- SPDX-License-Identifier: Apache-2.0 -->

<p align="center">
  <img src="docs/media/banner.png" alt="Autopilot — self-hosted coding-agent orchestration" width="860">
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache_2.0-e8a33d?style=flat-square&labelColor=2f333a" alt="License: Apache-2.0"></a>
  <a href=".github/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/EternalPainModding/autopilot/ci.yml?branch=main&style=flat-square&label=CI&labelColor=2f333a" alt="CI status"></a>
  <img src="https://img.shields.io/badge/Python-3.11%2B-7fb4b8?style=flat-square&labelColor=2f333a" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/Self--hosted-BYOK-e8a33d?style=flat-square&labelColor=2f333a" alt="Self-hosted, BYOK">
</p>

<p align="center">
  <strong>Give it a repository and a task list. It runs your agent, verifies the work, commits only what passes, and moves on.</strong>
</p>

<p align="center">
  <img src="docs/media/tui-queue.png" alt="Autopilot terminal operator view — Batch/Queue" width="780">
</p>
<p align="center">
  <sub>The terminal operator view (TUI): live queue, ledger, cost, provider status, and health — one keypress apart.</sub>
</p>

Autopilot is a self-hosted, provider-agnostic orchestration tool for coding
agents. **Yours by design:** your repository, keys, endpoint, runtime, and stop
button stay yours — no cloud account, no hosted control plane, no telemetry.
Secrets are **env-only** and never stored in config, state, ledger, logs, or
docs.

> **Lineage:** Autopilot began as a private tool (v0.1) that proved the approach
> in daily use. v0.2 is the clean, self-hosted, community-ready rewrite.

## Core features

| | |
|:--|:--|
| **Batch & endless runs** | `tasks.yaml` v2 with ordering, dependencies, bounded retries, and `stop_after`; endless rounds with theme rotation, persistent memory, pre-start snapshots, and a consecutive-failure limit. |
| **Safe by default** | Verification gates before commit, policy-gated commit and push, hard per-task cost caps, model fallback chains, and activity-window stall detection. |
| **Crash-tolerant state** | Atomic `state.json`, append-only `ledger.jsonl`, quarantine/rebuild, policy-mediated STOP sentinel, and cost brake. |
| **Terminal-first TUI** | Five switchable panels plus headless/CI mode with deterministic exit codes. |
| **Neutral supervision** | PID-safe watchdog (`--check`, `--fix`, `--loop`), optional systemd user units, cron mode, local health endpoint, and deduplicated, redacted alerts. |
| **Provider-agnostic BYOK** | Any OpenAI-compatible endpoint; provider registry and model profiles name env vars, never inline secrets. |

## Verification, commits & cost guards

Every task passes your verification commands before anything is committed.
Commits and pushes follow explicit policy, per-task cost caps block overruns,
fallback chains cover transient provider failures, and stalls are detected by
activity windows rather than wall-clock limits.

| Live ledger | Run & cost |
|:--:|:--:|
| <img src="docs/media/tui-ledger.png" alt="Live Ledger view showing verification and cost events" width="430"> | <img src="docs/media/tui-cost.png" alt="Run & Cost view showing per-task cost" width="430"> |
| <sub>Redacted, append-only event stream</sub> | <sub>Per-task reported/estimated cost and shares</sub> |

## Supervision & health

A neutral watchdog checks health, repairs only when needed, and respects STOP.
It is PID-safe, refuses duplicate leaders, cleans up orphan process groups,
requeues stale leases, and bounds restart failures. The local health endpoint
binds loopback (`127.0.0.1:18765`) by default and remains overridable.

| Status & health | Provider status |
|:--:|:--:|
| <img src="docs/media/tui-status.png" alt="Status view with health, stall, and alert details" width="430"> | <img src="docs/media/tui-providers.png" alt="Provider Status view with provider and model profile" width="430"> |
| <sub>Health, stall, alerts, and endpoint at a glance</sub> | <sub>Providers and model profiles (env-only keys)</sub> |

## Quickstart

<p align="center">
  <sub>Linux / WSL2 / container · <code>bash</code> · <code>git</code> · Python <strong>3.11+</strong> · an OpenAI-compatible endpoint (or a local server with no key).<br>Runtime dependencies are pinned with hashes in <code>src/requirements.lock</code>.</sub>
</p>

### 1 · Install

<p align="center">
  <img src="docs/media/quickstart-install.png" alt="Annotated install terminal highlighting state directory, dry-run preview, and venv install" width="820">
</p>
<p align="center">
  <sub><strong>1</strong> state directory · <strong>2</strong> preview only · <strong>3</strong> creates <code>.venv</code> from the hashed lock — never touches secrets.</sub>
</p>

```bash
git clone <your-repo-url> autopilot && cd autopilot
export AUTOPILOT_HOME="$PWD/.autopilot-state"
./src/install.sh --dry-run        # preview, no changes
./src/install.sh                  # creates .venv, installs from hashed lock
```

### 2 · Configure your provider (BYOK, env-only)

<p align="center">
  <img src="docs/media/quickstart-provider.png" alt="Annotated provider configuration highlighting endpoint, key env name, profile, and model id" width="860">
</p>
<p align="center">
  <sub><strong>1</strong> <code>api_key_env</code> names the env var — never the key · <strong>2</strong> endpoint · <strong>3</strong> profile · <strong>4</strong> model id.</sub>
</p>

```bash
export PROVIDER_A_KEY="<your-api-key>"
export AUTOPILOT_PROVIDERS_CONFIG="$PWD/providers.json"
export AUTOPILOT_MODEL_PROFILES="$PWD/model_profiles.json"
```

Provider and model-profile JSON use placeholders such as
`"api_key_env": "PROVIDER_A_KEY"`; inline secret fields are rejected. See
[`docs/PRODUCT_QUICKSTART.md`](docs/PRODUCT_QUICKSTART.md) for complete examples.

### 3 · Write a task list (`tasks.yaml` v2)

<p align="center">
  <img src="docs/media/quickstart-tasks.png" alt="Annotated tasks.yaml v2 highlighting repo, branch, model, verify, id, prompt, and verify_commands" width="860">
</p>
<p align="center">
  <sub>Marked fields: <code>repo</code> · <code>branch</code> (main/master refused) · <code>model</code> · <code>verify</code> · <code>id</code> · <code>prompt</code> · <code>verify_commands</code>.</sub>
</p>

```yaml
version: 2
defaults:
  repo: <your-repo>                 # 1 local checkout
  branch: work/autopilot            # 2 main/master refused for autonomous runs
  model: provider-a/model-a         # 3 profile or provider/model
  harness: opencode                 #   or "stub" for a deterministic smoke run
  verify: true                      # 4 gate before commit
  commit_required: true
  retries: 1
tasks:
  - id: t1                          # 5 task identity
    title: First verified task
    prompt: Make a small, focused change described here.   # 6 agent instruction
    verify_commands:                # 7 must exit 0 before commit
      - "python3 -m unittest discover -s tests"
```

### 4 · Run it & open the TUI

<p align="center">
  <img src="docs/media/quickstart-tui.png" alt="Annotated TUI showing status header, queue, view tabs for ledger/cost/providers/status, and controls" width="880">
</p>
<p align="center">
  <sub><strong>1</strong> status header · <strong>2</strong> queue with state/verify/cost · <strong>3</strong> keys 1–5 switch Queue, Ledger, Run &amp; Cost, Providers, Status · <strong>4</strong> controls incl. STOP and cost brake.</sub>
</p>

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

### 5 · Supervise & gate (optional)

<p align="center">
  <img src="docs/media/quickstart-supervision.png" alt="Annotated supervision commands: watchdog check, fix, loop, health serve, and autopilot-check gate" width="820">
</p>
<p align="center">
  <sub><strong>1</strong> check · <strong>2</strong> repair once · <strong>3</strong> loop every 300s · <strong>4</strong> loopback health server · <strong>5</strong> release gate.</sub>
</p>

```bash
bin/autopilot-watchdog.sh --check --state-dir "$AUTOPILOT_HOME"
bin/autopilot-watchdog.sh --fix --state-dir "$AUTOPILOT_HOME" --tasks tasks.yaml
autopilot health --state-dir "$AUTOPILOT_HOME" --serve
bin/autopilot-check               # shared release gate -> GATE: ALL GREEN
```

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
