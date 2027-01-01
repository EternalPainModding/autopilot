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
follow explicit policy. Every real run (without `--dry-run`) leaves a local
state file and append-only ledger.

**Self-hosted and BYOK.** Your repository, keys, runtime, and stop button stay
yours. No cloud account, no hosted control plane, no telemetry; secrets live in
the environment and are never written to config, state, or logs.

## Demo: the verified loop

<p align="center">
  <img src="docs/media/demo-step1-run.png" alt="Terminal: autopilot run --tasks tasks.yaml --state-dir autopilot-state" width="820">
</p>
<p align="center">
  <sub><b>1 &mdash; run it</b>: give it a repository and a task list.</sub>
</p>

<p align="center">
  <img src="docs/media/demo-step2-result.png" alt="Terminal: after the run — the verified task is a commit on the task branch" width="820">
</p>
<p align="center">
  <sub><b>2 &mdash; verified and committed</b>: the task passes its verify gate and lands as
  a commit on the task branch. Work that fails verification is never committed.</sub>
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
- Users who want a browser UI: the operator surface is a terminal TUI, a
  read-only projection of state/ledger with policy-mediated controls.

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
  task branch and stage only task-owned paths.
- **Git and push safety** — protected baseline branches (`main`/`master`) are
  refused unless `AUTOPILOT_ALLOW_PROTECTED_BRANCH=1` is set explicitly; the task branch is checked out/created
  before work; pushes require explicit opt-in, never force-push, and a push
  failure is a non-success outcome.
- **Cost and safety controls** — per-task cost caps enforced on reported cost,
  model fallback chains, activity-based stall detection, graceful cooperative
  STOP, and a cost brake.
- **Terminal-first TUI** — live queue, ledger, cost, provider status, and
  health in one read-only projection with policy-mediated controls (STOP, cost
  brake, restart stalled), plus headless mode for cron and CI.
- **Neutral supervision** — watchdog with `--check`, `--fix`, and `--loop`,
  local health endpoint, optional systemd user units, and redacted alerts.
- **BYOK, env-only secrets** — provider and model profiles reference
  environment variable names, never inline secrets. Resolved `{env:NAME}`
  values are not persisted into `state.json`.

## Getting started

Autopilot is a **tool** you install once. It then runs against **your
repository** — a separate git checkout containing the code you want changed.
Nothing below edits your project until you run a task, and the Autopilot
checkout is not your working repository.

### 1. Prerequisites

- Linux, WSL2, or a container with `bash` and `git`.
- Python 3.11+ (`python3 --version`).
- For real runs: the **OpenCode CLI installed with one model configured**
  (step 3). The optional stub smoke in step 6 needs no OpenCode, network, or
  API key.

### 2. Part A — Install the Autopilot tool (once)

<p align="center">
  <img src="docs/media/quickstart-install.png" alt="Install the Autopilot tool in the terminal" width="820">
</p>

```bash
git clone https://github.com/EternalPainModding/autopilot.git ~/autopilot
cd ~/autopilot
export AUTOPILOT_HOME="$PWD/.autopilot-state"
./src/install.sh --dry-run   # preview only; works without PyYAML or .venv
./src/install.sh
```

The installer checks Python 3.11+, prints an `opencode` preflight (a missing
binary is only a warning at install time), builds `.venv` from the hashed
lockfile, installs the CLI, and verifies it. It never reads or writes secrets.
Use `.venv/bin/autopilot` explicitly or run `source .venv/bin/activate`.

### 3. Make OpenCode ready

OpenCode is the default real harness. It owns provider endpoints and auth in
**its own config**; Autopilot only passes the model id from `tasks.yaml`.

1. Install the OpenCode CLI using the official instructions:
   <https://opencode.ai/docs/>. On Linux/WSL2 the current curl installer is:

   ```bash
   curl -fsSL https://opencode.ai/install | bash
   ```

2. Connect one provider and choose one model in OpenCode. Run `opencode`, then
   use `/connect` for provider credentials and `/models` to pick a model (see
   <https://opencode.ai/docs/providers/> and
   <https://opencode.ai/docs/models/>). To make it OpenCode's default, add the
   id to `~/.config/opencode/opencode.json`:

   ```jsonc
   {
     "$schema": "https://opencode.ai/config.json",
     "model": "provider/model"
   }
   ```

   Replace `provider/model` with the exact id that `/models` shows for your
   connected provider.

3. Confirm the CLI is on `PATH`:

   ```bash
   opencode --version
   ```

If `opencode` is not on `PATH`, set `AUTOPILOT_OPENCODE_BIN` to its absolute
path. A real run with a missing harness binary exits `2` with an actionable
message.

### 4. Part B — Point Autopilot at your repository

Create `~/autopilot/tasks.yaml`. This file configures the tool; it does **not**
belong in your target repository. Set `repo:` to the path of the repository you
want Autopilot to edit (a git checkout), for example `~/code/my-app`:

```yaml
version: 2
defaults:
  repo: ~/code/my-app                # path to YOUR repository, not Autopilot
  branch: work/autopilot
  model: provider/model              # the exact id from OpenCode in step 3
  harness: opencode
  verify: true
tasks:
  - id: t1
    title: First verified task
    prompt: Make a small, focused change and summarize it in one sentence.
    verify_commands:
      - "python3 -m unittest discover -s tests"
```

- Replace `~/code/my-app` with the actual path to your repository (absolute
  paths also work).
- Replace the example `model` with the exact `provider/model` id you configured
  in step 3.
- Replace the example `verify_commands` entry with your project's real test or
  lint command. It runs in your repository before commit; `verify: true` with
  an empty list fails instead of committing.
- `branch` is created or checked out in your repository before work. Protected
  baselines (`main`/`master`) are refused unless
  `AUTOPILOT_ALLOW_PROTECTED_BRANCH=1` is set explicitly.

### 5. Run it

From `~/autopilot`:

```bash
.venv/bin/autopilot run --tasks tasks.yaml --state-dir "$AUTOPILOT_HOME"
```

Watch the append-only ledger in another terminal:

```bash
tail -f "$AUTOPILOT_HOME/ledger.jsonl"
```

Then open the terminal operator view (TUI):

<p align="center">
  <img src="docs/media/quickstart-tui.png" alt="Autopilot read-only terminal operator view" width="820">
</p>

```bash
.venv/bin/autopilot tui --state-dir "$AUTOPILOT_HOME"
```

`run` claims tasks, runs OpenCode in your repository, verifies, and commits
only verified work on the task branch. The TUI is a read-only projection of the
same state and ledger plus policy-mediated controls (STOP, cost brake, restart
stalled); it does not execute or edit tasks. Pushes are off by default; set
`AUTOPILOT_ALLOW_PUSH=1` to allow them (never force-push). STOP is cooperative:
`.venv/bin/autopilot stop --state-dir "$AUTOPILOT_HOME"` blocks new claims and
marks queued tasks stopped; the active task runs to completion and can commit.

### 6. Optional: proof with zero setup

The deterministic stub fixture runs from the Autopilot checkout and needs no
OpenCode, network, or API key:

```bash
.venv/bin/autopilot run --dry-run --tasks src/tests/fixtures/sample-tasks.yaml \
  --state-dir "$AUTOPILOT_HOME"
.venv/bin/autopilot run --tasks src/tests/fixtures/sample-tasks.yaml \
  --state-dir "$AUTOPILOT_HOME"   # exits 1: third task fails its verify gate
```

### Advanced: provider registry (BYOK) — not required for Getting Started

In v0.2.1 the optional provider registry (`providers.json`,
`AUTOPILOT_PROVIDERS_CONFIG`) is validation/status metadata only. It does not
configure provider access: OpenCode still owns endpoints and auth. Autopilot
passes the model id plus an allowlisted environment that includes the provider
env var names named by the registry. Setting the variable named by `api_key_env`
(for example `PROVIDER_A_KEY`) only makes it available to the harness; it does
not configure OpenCode's own provider auth. See the
[quickstart](docs/PRODUCT_QUICKSTART.md) for the registry and model-profile
JSON, TUI keys, supervision commands, recovery (`autopilot retry`), and the
full task schema.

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
- The TUI is a read-only projection with policy-mediated controls (STOP, cost
  brake, restart stalled); there is no task editing or web UI.
  Windows/macOS support is limited (Linux/WSL2/containers are the primary
  target).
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

- [Quickstart](docs/PRODUCT_QUICKSTART.md) — first run, OpenCode setup, task
  schema, TUI keys, recovery.
- [Operations](docs/PRODUCT_OPERATIONS.md) — supervision, configuration
  reference, recovery runbook, upgrade, and uninstall.
- [Product plan](docs/PRODUCT_PLAN.md) — architecture and design boundaries.
- [Roadmap](docs/PRODUCT_ROADMAP.md) — milestones and future direction.
- [Changelog](src/CHANGELOG.md) — release notes and version history.
- [Contributing](CONTRIBUTING.md) and [Security](SECURITY.md).

Source of truth: behavior is defined by the code; first-run steps, task schema,
and TUI keys live in the Quickstart; supervision, configuration, recovery, and
upgrade live in Operations; architecture and design boundaries live in the
Product plan; release notes live in the Changelog. Internal engineering documents
(not user-facing guides): `src/NOTES.md`,
`src/RELEASE_READINESS.md`, `src/CLEAN_ENV_VERIFICATION.md`.

## License

Apache-2.0. See [LICENSE](LICENSE).
