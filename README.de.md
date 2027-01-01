<!-- SPDX-License-Identifier: Apache-2.0 -->

<p align="center">
  <a href="README.md">🇬🇧 English</a> · 🇩🇪 Deutsch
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
  <strong>Ein Repository, eine Aufgabenliste: Autopilot lässt deinen Coding-Agenten laufen, prüft die Arbeit, committet was besteht, und macht weiter.</strong>
</p>

<p align="center">
  <img src="docs/media/tui-queue.png" alt="Autopilot Terminal-Ansicht — Batch/Queue" width="780">
</p>
<p align="center">
  <sub>Terminal-Ansicht: Live-Queue, Ledger, Kosten, Provider-Status und Health.</sub>
</p>

Autopilot ist ein selbst gehostetes, provider-unabhängiges Orchestrierungstool
für Coding-Agenten. Es arbeitet eine Aufgabenliste gegen dein Repository ab,
prüft jede Änderung mit deinen Verify-Befehlen und committet oder pusht nur,
wenn deine Policy es erlaubt.

**Self-hosted und BYOK.** Dein Repository, deine Keys, dein Endpoint, deine
Runtime und dein Stop-Knopf bleiben bei dir. Kein Cloud-Konto, keine gehostete
Control Plane, keine Telemetrie; Secrets bleiben in der Umgebung und nie in
Config, State oder Logs.

## Features

- **Batch- und Endless-Modus** — `tasks.yaml`-Queue mit Abhängigkeiten und
  Retries oder betreute Runden mit selbst gewählter Arbeit.
- **Verifizierte Commits** — Verify-Befehle müssen vor jedem Commit bestehen;
  Pushes folgen expliziter Policy.
- **Kosten- und Sicherheitskontrollen** — Kostenlimits pro Task,
  Modell-Fallback-Ketten, aktivitätsbasierte Stall-Erkennung, sauberer STOP und
  Kostenbremse.
- **Terminal-first TUI** — Queue, Ledger, Kosten, Provider-Status und Health in
  einer Ansicht, plus Headless-Modus für Cron und CI.
- **Neutrale Supervision** — Watchdog mit `--check`, `--fix` und `--loop`,
  lokaler Health-Endpoint, optionale systemd-User-Units und redigierte Alerts.
- **Provider-unabhängig** — jeder OpenAI-kompatible Endpoint; Provider- und
  Modellprofile referenzieren Umgebungsvariablen, nie inline Secrets.

## Loslegen

Linux, WSL2 oder Container mit `bash`, `git`, Python 3.11+ und einem
OpenAI-kompatiblen Provider-Endpoint.

### 1. Installieren

<p align="center">
  <img src="docs/media/quickstart-install.png" alt="Autopilot im Terminal installieren" width="820">
</p>

```bash
git clone <dein-repo-link> autopilot
cd autopilot
export AUTOPILOT_HOME="$PWD/.autopilot-state"
./src/install.sh
```

Der Installer baut `.venv` aus der gehashten Lockdatei und prüft die CLI. Er
liest und schreibt keine Secrets.

### 2. Provider konfigurieren

<p align="center">
  <img src="docs/media/quickstart-provider.png" alt="Provider und Modellprofil konfigurieren" width="820">
</p>

```bash
export PROVIDER_A_KEY="<dein-api-key>"
```

Provider- und Modellprofil-Dateien referenzieren Variablennamen wie
`PROVIDER_A_KEY`. Vollständige Beispiele stehen im
[Quickstart](docs/PRODUCT_QUICKSTART.md).

### 3. Aufgabenliste schreiben

```yaml
version: 2
defaults:
  repo: <dein-repo>
  branch: work/autopilot
  model: provider-a/model-a
  verify: true
tasks:
  - id: t1
    title: Erste verifizierte Aufgabe
    prompt: Mach eine kleine, fokussierte Änderung.
    verify_commands:
      - "python3 -m unittest discover -s tests"
```

### 4. Starten

<p align="center">
  <img src="docs/media/quickstart-tui.png" alt="Autopilot im Terminal starten" width="880">
</p>

```bash
.venv/bin/autopilot tui --state-dir "$AUTOPILOT_HOME"
```

Headless läuft es mit
`autopilot run --tasks tasks.yaml --state-dir "$AUTOPILOT_HOME"`.
TUI-Tasten, Supervisionsbefehle und das vollständige Task-Schema stehen im
[Quickstart](docs/PRODUCT_QUICKSTART.md).

## Dokumentation

- [Quickstart](docs/PRODUCT_QUICKSTART.md) — erster Lauf, Provider- und
  Profilkonfiguration, Task-Schema, TUI-Tasten.
- [Betrieb](docs/PRODUCT_OPERATIONS.md) — Supervision, Konfigurationsreferenz,
  Recovery-Runbook, Upgrade und Deinstallation.
- [Produktplan](docs/PRODUCT_PLAN.md) — Architektur und Design-Grenzen.
- [Roadmap](docs/PRODUCT_ROADMAP.md) — Meilensteine und weitere Entwicklung.
- [Notizen](src/NOTES.md) — Engineering-Notizen.
- [Changelog](src/CHANGELOG.md) — Release Notes und Versionshistorie.

## Lizenz

Apache-2.0. Siehe [LICENSE](LICENSE).
