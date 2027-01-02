<!-- SPDX-License-Identifier: Apache-2.0 -->

<p align="center">
  🇬🇧 English · <a href="README.de.md">🇩🇪 Deutsch</a>
</p>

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
  <strong>Give it a repository and a task list. It runs your coding agent, verifies the work, commits what passes, and moves on.</strong>
</p>

<p align="center">
  <img src="docs/media/tui-queue.png" alt="Autopilot terminal operator view — Batch/Queue" width="780">
</p>
<p align="center">
  <sub>Terminal operator view (read-only projection): live queue, ledger, cost, provider status, and health.</sub>
</p>

Autopilot is a self-hosted orchestration layer for coding agents. It works
through a `tasks.yaml` list against your repository, gates every change on your
verification commands, and commits only verified work on a task branch. Pushes
follow explicit policy. Every run leaves a local state file and append-only
ledger.

**Self-hosted and BYOK.** Your repository, keys, runtime, and stop button stay
yours. No cloud account, no hosted control plane, no telemetry; secrets live in
the environment and are never written to config, state, or logs.

## Demo: full loop (fail gate + commit)

<p align="center">
  <img src="docs/media/demo-loop.gif" alt="Autopilot demo: task 1 passes verification and commits; task 2 fails the verify gate and is not committed" width="820">
</p>
<p align="center">
  <sub>Recorded from a real run: task 1 passes verification and is committed;
  task 2 fails the verify gate and is not committed (run exits 1).</sub>
</p>

## Who this is for — and who it is not for

**Who this is for**

- Developers and maintainers who want repeatable, agent-driven work on their
  own repositories with an auditable local record.
- Small teams that want a shared task queue without a hosted control plane.
- CI/local automation users who need headless batch runs, deterministic exit
  codes, and explicit push policy.
- Anyone who prefers self-hosted, BYOK operation and already uses a coding
  agent CLI (OpenCode by default).

**Who this is not for**

- People looking for a hosted agent platform, cloud dashboard, IDE, or model
  provider. Autopilot is not any of those.
- Anyone who needs automatic merge/release approval or a guarantee that
  generated code is correct or secure. Verification is user-defined and may be
  incomplete; human review still matters.
- Teams that need a full sandbox for untrusted repositories or forced
  cancellation of an in-flight agent process (STOP is cooperative).
- Users who want a browser UI: the operator surface is a terminal TUI, and it
  is a read-only projection of state/ledger.

## How it relates to OpenCode / Aider / OpenHands

- **OpenCode** is the default real harness. Autopilot runs
  `opencode run --standalone -m <model> <prompt>` in its own process group and
  supervises verification/commit/push around it. OpenCode owns provider
  configuration (endpoints, keys, headers); Autopilot's provider registry is
  metadata/status only and forwards an allowlisted environment plus the model
  id. Autopilot is not a fork of OpenCode and does not replace its TUI.
- **Aider** is git-native and pairs an architect/editor model loop. Autopilot
  is complementary: it does not implement an editor or chat loop, but supplies
  the task queue, verify gate, commit boundary, ledger, and supervision around
  any harness. Git safety (task branch, task-owned staging, no blind
  `git add -A`) is built in.
- **OpenHands** is an agent runtime/control plane with its own execution
  environment. Autopilot is intentionally smaller and local: a task queue and
  policy layer around an existing agent CLI, with no hosted service. Its
  harness adapter interface is the extension point for other runtimes.

## Features

- **Batch and endless modes** — run a `tasks.yaml` queue with dependencies and
  bounded retries, or supervised endless rounds with themes, memory, and a
  failure cap.
- **Verified commits** — verification is fail-closed: `verify: true` with empty
  `verify_commands` fails instead of committing. Commits happen only on the
  task branch and stage only task-owned paths; unchanged pre-existing
  dirty/untracked files are left out even when staged during the task (for
  example by a harness running `git add -A`).
- **Git and push safety** — protected baseline branches (`main`/`master`) are
  refused unless `AUTOPILOT_ALLOW_PROTECTED_BRANCH=1` is set explicitly; the task branch is checked out/created
  before work; pushes require explicit opt-in, never force-push, and a push
  failure is a non-success outcome.
- **Cost and safety controls** — per-task cost caps enforced on reported cost,
  model fallback chains, activity-based stall detection, graceful cooperative
  STOP, and a cost brake.
- **Terminal-first TUI** — live queue, ledger, cost, provider status, and
  health in one read-only view, with headless mode for cron and CI.
- **Neutral supervision** — watchdog with `--check`, `--fix`, and `--loop`,
  local health endpoint, optional systemd user units, and redacted alerts.
- **BYOK, env-only secrets** — provider and model profiles reference
  environment variable names, never inline secrets. Resolved `{env:NAME}`
  values are not persisted into `state.json`.

## Getting started

Prerequisites: Linux, WSL2, or a container with `bash`, `git`, Python 3.11+,
and — for real runs — the **OpenCode CLI** on `PATH` (`opencode --version`) or
`AUTOPILOT_OPENCODE_BIN` pointing at it. Tests and the deterministic stub
demo do not need OpenCode, a network, or an API key.

### 1. Install

<p align="center">
  <img src="docs/media/quickstart-install.png" alt="Install Autopilot in the terminal" width="820">
</p>

```bash
git clone https://github.com/EternalPainModding/autopilot.git autopilot
cd autopilot
export AUTOPILOT_HOME="$PWD/.autopilot-state"
./src/install.sh --dry-run   # works without PyYAML or .venv
./src/install.sh
```

The installer checks Python 3.11+, prints an `opencode` preflight
(`opencode --version` / `AUTOPILOT_OPENCODE_BIN`), builds `.venv` from the
hashed lockfile, installs the CLI, and verifies it. A missing OpenCode binary
is a warning at install time; a real run using the default harness maps it to
exit code `2` with an actionable message. The installer never reads or writes
secrets. Use `.venv/bin/autopilot` explicitly or run
`source .venv/bin/activate`.

### 2. Configure provider access

<p align="center">
  <img src="docs/media/quickstart-provider.png" alt="Configure a provider and model profile" width="820">
</p>

```bash
export PROVIDER_A_KEY="<your-api-key>"
export AUTOPILOT_PROVIDERS_CONFIG="$PWD/providers.json"
```

Provider and model-profile files are validation/status metadata: they name
`api_key_env` / `{env:NAME}` references and never contain key values.
**OpenCode owns the actual provider endpoint and auth configuration** (its own
config/env); Autopilot passes only the selected model id plus an allowlisted
environment that includes the provider env variable names from your registry.
See the [quickstart](docs/PRODUCT_QUICKSTART.md) for complete examples.

### 3. Write a task list

```yaml
version: 2
defaults:
  repo: <your-repo>
  branch: work/autopilot
  model: provider-a/model-a
  harness: opencode
  verify: true
tasks:
  - id: t1
    title: First verified task
    prompt: Make a small, focused change.
    verify_commands:
      - "python3 -m unittest discover -s tests"
```

### 4. Run (headless) and observe (read-only TUI)

```bash
.venv/bin/autopilot run --tasks tasks.yaml --state-dir "$AUTOPILOT_HOME"
.venv/bin/autopilot tui --state-dir "$AUTOPILOT_HOME"
```

`autopilot run` is the runner. The TUI is a read-only projection of the same
state and ledger; it does not execute tasks. For a no-network smoke path with
the deterministic stub fixture:

```bash
.venv/bin/autopilot run --dry-run --tasks src/tests/fixtures/sample-tasks.yaml \
  --state-dir "$AUTOPILOT_HOME"
.venv/bin/autopilot run --tasks src/tests/fixtures/sample-tasks.yaml \
  --state-dir "$AUTOPILOT_HOME"   # exits 1: third task fails its gate
```

See the [quickstart](docs/PRODUCT_QUICKSTART.md) for TUI keys, supervision
commands, recovery (`autopilot retry`), and the full task schema.

## Limitations, exit codes, and STOP semantics

**Limitations (honest scope for v0.2.1)**

- OpenCode is the only real harness; `stub` is for tests/demos. There is no
  `prime-agent` adapter; new harnesses use the adapter interface and are not
  yet third-party validated.
- There is **no pre-push gate**. Verification runs before commit; push is a
  separate explicit opt-in (`AUTOPILOT_ALLOW_PUSH=1`) and never force-pushes.
  A failed push is a non-success outcome (exit `1`).
- The cost cap is enforced on **reported** cost. OpenCode does not provide a
  reliable pre-run estimate, so unknown estimates are allowed by default
  (opt into fail-closed pre-claim blocking with
  `AUTOPILOT_COST_CAP_REQUIRE_ESTIMATE=1`). If the harness reports no cost at
  all, the cap cannot be enforced for that run.
- Provider endpoints/keys are configured in OpenCode, not managed by
  Autopilot. The provider registry is metadata/status and environment-var
  allowlisting.
- The TUI is read-only; there is no web UI. Windows/macOS support is limited
  (Linux/WSL2/containers are the primary target).
- Real-provider end-to-end runs and an independent second-user clean-machine
  validation remain unvalidated; CI uses the stub and a fake OpenCode binary.

**Exit codes (`autopilot run`)**

| Code | Meaning |
|------|---------|
| `0` | Completed (all tasks done, or clean `stop_after` boundary). |
| `1` | Partial failure: any failed/blocked task, verify failure, push failure, or `--max-tasks` truncation with work remaining. |
| `2` | Configuration error: invalid tasks/provider/profile/supervision config, missing `{env:NAME}` variable, missing tasks file, or missing harness binary. |
| `3` | Cost stop (cap or cost brake). |
| `4` | STOP active (queued tasks stopped; active task finished cooperatively). |
| `5` | Other error, including `stall_policy: end_run` stall outcome and duplicate-leader refusal. |

Stall detail: `stall_policy: stop_process_group` (default) stops the agent
process group, fails/blocks that task, and the run reports partial failure
(exit `1`); `stall_policy: end_run` ends the run with the stalled outcome
(exit `5`). `--max-tasks N` stops after N tasks; if ready work remains the run
exits `1`, not `0`.

**STOP is cooperative.** `.venv/bin/autopilot stop` (or TUI `s`) writes the STOP sentinel,
blocks new claims, and atomically marks queued tasks `stopped`. The active task
runs to completion and can commit; there is no forced abort of an in-flight
agent in this release. Clear the `STOP` file to allow new claims.

## Documentation

- [Quickstart](docs/PRODUCT_QUICKSTART.md) — first run, provider/profile
  config, task schema, TUI keys, recovery.
- [Operations](docs/PRODUCT_OPERATIONS.md) — supervision, configuration
  reference, recovery runbook, upgrade, and uninstall.
- [Product plan](docs/PRODUCT_PLAN.md) — architecture and design boundaries.
- [Roadmap](docs/PRODUCT_ROADMAP.md) — milestones and future direction.
- [Changelog](src/CHANGELOG.md) — release notes and version history.
- [Contributing](CONTRIBUTING.md) and [Security](SECURITY.md).

Internal engineering documents (not user-facing guides): `src/NOTES.md`,
`src/RELEASE_READINESS.md`, `src/CLEAN_ENV_VERIFICATION.md`.

## License

Apache-2.0. See [LICENSE](LICENSE).
