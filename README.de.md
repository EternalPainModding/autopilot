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
  <strong>Autopilot erledigt deine Computer-Aufgaben automatisch. Du schreibst auf, was gemacht werden soll — Autopilot macht's.</strong>
</p>

<p align="center">
  <img src="docs/media/tui-queue.png" alt="Autopilot im Terminal mit einer Liste von Aufgaben" width="780">
</p>
<p align="center">
  <sub>So sieht Autopilot im Terminal aus (dem schwarzen Textfenster): Du siehst alle Aufgaben und was gerade passiert.</sub>
</p>

## Was es für dich tut

- **Du sagst, was du willst.** Schreibe deine Aufgaben in eine einfache Liste.
- **Autopilot arbeitet sie ab.** Eine Aufgabe nach der anderen, ohne dass du daneben sitzen musst.
- **Es prüft, ob es geklappt hat.** Nur wenn ein Test klappt, wird die Änderung gespeichert.

## So startest du

### 1. Installieren

<p align="center">
  <img src="docs/media/quickstart-install.png" alt="Terminal: Autopilot installieren" width="820">
</p>

```bash
git clone <dein-projekt-link> autopilot && cd autopilot && export AUTOPILOT_HOME="$PWD/.autopilot-state" && ./src/install.sh
```

Ein Befehl holt Autopilot und richtet alles ein.

### 2. Schlüssel eintragen

<p align="center">
  <img src="docs/media/quickstart-provider.png" alt="Terminal: Anbieter-Schlüssel eintragen" width="820">
</p>

```bash
export PROVIDER_A_KEY="dein-schlüssel"
```

Schreibe deinen Schlüssel (wie ein Passwort für deinen Anbieter) in diese Zeile — er bleibt nur in deinem Terminal.

### 3. Starten

<p align="center">
  <img src="docs/media/quickstart-tui.png" alt="Autopilot im Terminal starten" width="880">
</p>

```bash
.venv/bin/autopilot tui --state-dir "$AUTOPILOT_HOME"
```

Ein Befehl öffnet Autopilot im Terminal.

## Mehr wissen?

Für Interessierte → ganze technische Doku:

- [Kurzanleitung](docs/PRODUCT_QUICKSTART.md) (`PRODUCT_QUICKSTART`)
- [Betrieb](docs/PRODUCT_OPERATIONS.md) (`PRODUCT_OPERATIONS`)
- [Produktplan](docs/PRODUCT_PLAN.md) (`PRODUCT_PLAN`)
- [Roadmap](docs/PRODUCT_ROADMAP.md) (`PRODUCT_ROADMAP`)
- [Notizen](src/NOTES.md) (`NOTES`)
- [Änderungen](src/CHANGELOG.md) (`CHANGELOG`)
