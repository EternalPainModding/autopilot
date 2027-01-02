---
title: Autopilot
---

<p align="center">
  <img src="media/banner.png" alt="Autopilot — self-hosted coding-agent orchestration" width="820">
</p>

# Autopilot

**Self-hosted, provider-agnostic coding-agent orchestration.**

<p>
  <a href="https://github.com/EternalPainModding/autopilot/blob/main/LICENSE"><img src="https://img.shields.io/badge/License-Apache_2.0-e8a33d?style=flat-square&labelColor=2f333a" alt="License: Apache-2.0"></a>
  <a href="https://github.com/EternalPainModding/autopilot/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/EternalPainModding/autopilot/ci.yml?branch=main&style=flat-square&label=CI&labelColor=2f333a" alt="CI"></a>
  <img src="https://img.shields.io/badge/Python-3.11%2B-7fb4b8?style=flat-square&labelColor=2f333a" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/Self--hosted-BYOK-e8a33d?style=flat-square&labelColor=2f333a" alt="Self-hosted, BYOK">
</p>

Give it a repository and a task list. It runs your coding agent, **verifies the
work**, commits what passes, and moves on. No cloud account, no hosted control
plane, no built-in account system — bring your own key (BYOK).

---

## See it work

<p align="center">
  <img src="media/demo-queue.png" alt="Autopilot TUI — Batch/Queue view: task t1 done and verified, t2 running, t3 pending, t4 blocked by a failed verify" width="900">
</p>
<p align="center">
  <sub>The read-only operator view (TUI): every task with state, model, verify result, cost and runtime.
  Verified work is committed — a failed verify blocks the task instead.</sub>
</p>

<p align="center">
  <img src="media/demo-ledger.png" alt="Autopilot TUI — Live Ledger view: start, verify_result, completed and push events for a task" width="900">
</p>
<p align="center">
  <sub>The live ledger is the auditable record of every round: start → verify → completed → push.</sub>
</p>

---

## How it works

<p align="center">
  <img src="media/flow.png" alt="How a task flows: tasks.yaml → claim → agent runs → verify gate → commit (push opt-in); a failed verify blocks the task" width="940">
</p>

1. **Runs your agent** — OpenCode by default, other harnesses pluggable.
2. **Verifies the work** — your own commands decide pass or fail.
3. **Commits what passes** — only verified, task-scoped changes on the task branch.
4. **Moves on** — batch mode over a fixed list, or endless mode with self-chosen rounds.

---

## Install once

<p align="center">
  <img src="media/quickstart-install.png" alt="Terminal: clone the tool checkout, export AUTOPILOT_HOME, run ./src/install.sh --dry-run, then ./src/install.sh" width="900">
</p>

```bash
git clone https://github.com/EternalPainModding/autopilot.git ~/autopilot
cd ~/autopilot
export AUTOPILOT_HOME="$PWD/.autopilot-state"
./src/install.sh --dry-run   # preview only; works without PyYAML or .venv
./src/install.sh
```

The installer checks Python 3.11+, prints an `opencode` preflight (a missing
binary is only a warning), builds `.venv` from the hashed lockfile, installs
the CLI and verifies it. **It never reads or writes secrets.** Autopilot is a
tool checkout — it runs against *your* repository, a separate git checkout.

---

## What keeps it safe

| | |
|---|---|
| **Verify fail-closed** | `verify: true` with no commands is a hard failure; a failed verify never commits. |
| **Scoped commits** | only paths the task changed or created are staged — never a blind `git add -A`. |
| **Push opt-in** | pushes require `AUTOPILOT_ALLOW_PUSH=1`, never force-push; `main`/`master` are protected. |
| **Cooperative STOP** | queued tasks are marked stopped; the active task runs to completion and can commit. |
| **Cost guards** | per-task caps on reported cost; spend over the cap blocks further claims. |
| **BYOK & env-only secrets** | keys stay in the environment — never in config, state, or logs. |

---

## Start here

| Document | What's in it |
|---|---|
| [**Quickstart**](https://github.com/EternalPainModding/autopilot/blob/main/docs/PRODUCT_QUICKSTART.md) | Install, configure OpenCode, first verified task |
| [Product plan](https://github.com/EternalPainModding/autopilot/blob/main/docs/PRODUCT_PLAN.md) | Architecture, modes, policy and safety model |
| [Operations](https://github.com/EternalPainModding/autopilot/blob/main/docs/PRODUCT_OPERATIONS.md) | Running it, STOP, recovery, environment variables |
| [Roadmap](https://github.com/EternalPainModding/autopilot/blob/main/docs/PRODUCT_ROADMAP.md) | What's next |
| [AGENTS.md](https://github.com/EternalPainModding/autopilot/blob/main/AGENTS.md) | Guide for coding agents working on this repo |
| [Releases](https://github.com/EternalPainModding/autopilot/releases) | v0.2, v0.2.1 |

---

## Requirements

- Linux (or any machine with Python 3.11+, no service manager required)
- The [OpenCode](https://opencode.ai) CLI for the default real harness
- An OpenAI-compatible LLM endpoint and your own key

## License

Apache-2.0 — see [LICENSE](https://github.com/EternalPainModding/autopilot/blob/main/LICENSE).
