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
  <sub>Terminal operator view: live queue, ledger, cost, provider status, and health.</sub>
</p>

Autopilot is a self-hosted, provider-agnostic orchestration tool for coding
agents. It works through a task list against your repository, gates every
change on your verification commands, and commits or pushes only when policy
allows it.

**Self-hosted and BYOK.** Your repository, keys, endpoint, runtime, and stop
button stay yours. No cloud account, no hosted control plane, no telemetry;
secrets live in the environment and never in config, state, or logs.

## Features

- **Batch and endless modes** — run a `tasks.yaml` queue with dependencies and
  retries, or supervised rounds of self-chosen work.
- **Verified commits** — verification commands must pass before anything is
  committed; pushes follow explicit policy.
- **Cost and safety controls** — per-task cost caps, model fallback chains,
  activity-based stall detection, graceful STOP, and a cost brake.
- **Terminal-first TUI** — live queue, ledger, cost, provider status, and
  health in one view, with headless mode for cron and CI.
- **Neutral supervision** — watchdog with `--check`, `--fix`, and `--loop`,
  local health endpoint, optional systemd user units, and redacted alerts.
- **Provider-agnostic** — any OpenAI-compatible endpoint; provider and model
  profiles reference environment variable names, never inline secrets.

## Getting started

Linux, WSL2, or containers with `bash`, `git`, Python 3.11+, and an
OpenAI-compatible provider endpoint.

### 1. Install

<p align="center">
  <img src="docs/media/quickstart-install.png" alt="Install Autopilot in the terminal" width="820">
</p>

```bash
git clone <your-repo-url> autopilot
cd autopilot
export AUTOPILOT_HOME="$PWD/.autopilot-state"
./src/install.sh
```

The installer builds `.venv` from the hashed lockfile and verifies the CLI. It
never reads or writes secrets.

### 2. Configure your provider

<p align="center">
  <img src="docs/media/quickstart-provider.png" alt="Configure a provider and model profile" width="820">
</p>

```bash
export PROVIDER_A_KEY="<your-api-key>"
```

Provider and model-profile files reference env var names such as
`PROVIDER_A_KEY`. See the [quickstart](docs/PRODUCT_QUICKSTART.md) for complete
examples.

### 3. Write a task list

```yaml
version: 2
defaults:
  repo: <your-repo>
  branch: work/autopilot
  model: provider-a/model-a
  verify: true
tasks:
  - id: t1
    title: First verified task
    prompt: Make a small, focused change.
    verify_commands:
      - "python3 -m unittest discover -s tests"
```

### 4. Start

<p align="center">
  <img src="docs/media/quickstart-tui.png" alt="Start Autopilot in the terminal" width="880">
</p>

```bash
.venv/bin/autopilot tui --state-dir "$AUTOPILOT_HOME"
```

Headless runs use `autopilot run --tasks tasks.yaml --state-dir "$AUTOPILOT_HOME"`.
See the [quickstart](docs/PRODUCT_QUICKSTART.md) for TUI keys, supervision
commands, and the full task schema.

## Documentation

- [Quickstart](docs/PRODUCT_QUICKSTART.md) — first run, provider and profile
  config, task schema, TUI keys.
- [Operations](docs/PRODUCT_OPERATIONS.md) — supervision, configuration
  reference, recovery runbook, upgrade, and uninstall.
- [Product plan](docs/PRODUCT_PLAN.md) — architecture and design boundaries.
- [Roadmap](docs/PRODUCT_ROADMAP.md) — milestones and future direction.
- [Notes](src/NOTES.md) — engineering notes.
- [Changelog](src/CHANGELOG.md) — release notes and version history.

## License

Apache-2.0. See [LICENSE](LICENSE).
