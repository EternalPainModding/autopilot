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
  <strong>Autopilot does your computer chores for you. You write down what you want done — Autopilot does it.</strong>
</p>

<p align="center">
  <img src="docs/media/tui-queue.png" alt="Autopilot in the terminal with a list of tasks" width="780">
</p>
<p align="center">
  <sub>This is Autopilot in the terminal (the black text window). It shows all your tasks and what's happening.</sub>
</p>

## What it does for you

- **You say what you want.** Write your tasks in a simple list.
- **Autopilot does them.** One task after another, without you sitting next to it.
- **It checks if it worked.** Only when a test passes is the change saved.

## How to get started

### 1. Install

<p align="center">
  <img src="docs/media/quickstart-install.png" alt="Terminal: install Autopilot" width="820">
</p>

```bash
git clone <your-project-link> autopilot && cd autopilot && export AUTOPILOT_HOME="$PWD/.autopilot-state" && ./src/install.sh
```

One command gets Autopilot and sets everything up.

### 2. Add your key

<p align="center">
  <img src="docs/media/quickstart-provider.png" alt="Terminal: add your provider key" width="820">
</p>

```bash
export PROVIDER_A_KEY="<your-api-key>"
```

Write your key (like a password for your AI provider) in this line — it stays only in your terminal.

### 3. Start

<p align="center">
  <img src="docs/media/quickstart-tui.png" alt="Start Autopilot in the terminal" width="880">
</p>

```bash
.venv/bin/autopilot tui --state-dir "$AUTOPILOT_HOME"
```

One command opens Autopilot in the terminal.

## Want to know more?

For curious people → the full technical docs:

- [Quickstart](docs/PRODUCT_QUICKSTART.md) (`PRODUCT_QUICKSTART`)
- [Operations](docs/PRODUCT_OPERATIONS.md) (`PRODUCT_OPERATIONS`)
- [Product plan](docs/PRODUCT_PLAN.md) (`PRODUCT_PLAN`)
- [Roadmap](docs/PRODUCT_ROADMAP.md) (`PRODUCT_ROADMAP`)
- [Notes](src/NOTES.md) (`NOTES`)
- [Changes](src/CHANGELOG.md) (`CHANGELOG`)
