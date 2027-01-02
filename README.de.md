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
  <sub>Terminal-Ansicht (schreibgeschützte Projektion): Live-Queue, Ledger, Kosten, Provider-Status und Health.</sub>
</p>

Autopilot ist eine selbst gehostete Orchestrierungsschicht für Coding-Agenten.
Es arbeitet eine `tasks.yaml`-Liste gegen dein Repository ab, prüft jede
Änderung mit deinen Verify-Befehlen und committet nur verifizierte Arbeit auf
einem Task-Branch. Pushes folgen expliziter Policy. Jeder Lauf hinterlässt
einen lokalen State und ein Append-only-Ledger.

**Self-hosted und BYOK.** Dein Repository, deine Keys, deine Runtime und dein
Stop-Knopf bleiben bei dir. Kein Cloud-Konto, keine gehostete Control Plane,
keine Telemetrie; Secrets bleiben in der Umgebung und werden nie in Config,
State oder Logs geschrieben.

## Demo: kompletter Loop (Fail-Gate + Commit)

<p align="center">
  <img src="docs/media/demo-loop.gif" alt="Autopilot-Demo: Task 1 besteht Verify und wird committet; Task 2 scheitert am Verify-Gate und wird nicht committet" width="820">
</p>
<p align="center">
  <sub>Aufgezeichnet aus einem echten Lauf: Task 1 besteht Verify und wird
  committet; Task 2 scheitert am Verify-Gate und wird nicht committet (Lauf
  endet mit Exit 1).</sub>
</p>

## Für wen das ist — und für wen nicht

**Für wen**

- Entwickler und Maintainer, die wiederholbare, agentengetriebene Arbeit an
  eigenen Repositories mit lokalem Audit-Trail wollen.
- Kleine Teams, die eine gemeinsame Task-Queue ohne gehostete Control Plane
  brauchen.
- CI-/Lokalisierungs-Nutzer, die Headless-Batch-Läufe, deterministische
  Exit-Codes und explizite Push-Policy benötigen.
- Alle, die Self-hosted-BYOK bevorzugen und bereits eine Coding-Agent-CLI
  nutzen (standardmäßig OpenCode).

**Für wen nicht**

- Wer eine gehostete Agent-Plattform, ein Cloud-Dashboard, eine IDE oder einen
  Modell-Provider sucht. Autopilot ist nichts davon.
- Wer automatische Merge-/Release-Freigaben oder eine Garantie braucht, dass
  generierter Code korrekt oder sicher ist. Verify ist nutzerdefiniert und
  kann unvollständig sein; menschliches Review bleibt wichtig.
- Teams, die eine vollständige Sandbox für nicht vertrauenswürdige
  Repositories oder ein erzwungenes Abbrechen eines laufenden Agenten
  benötigen (STOP ist kooperativ).
- Wer eine Browser-UI will: Die Bedienoberfläche ist ein Terminal-TUI und eine
  schreibgeschützte Projektion von State/Ledger.

## Verhältnis zu OpenCode / Aider / OpenHands

- **OpenCode** ist der standardmäßige echte Harness. Autopilot startet
  `opencode run --standalone -m <model> <prompt>` in einer eigenen
  Prozessgruppe und überwacht Verify/Commit/Push darum herum. OpenCode besitzt
  die Provider-Konfiguration (Endpoints, Keys, Header); die
  Autopilot-Provider-Registry ist nur Metadaten/Status und reicht eine
  Allowlist-Umgebung plus die Modell-ID weiter. Autopilot ist kein Fork von
  OpenCode und ersetzt dessen TUI nicht.
- **Aider** ist git-nativ und kombiniert Architekt-/Editor-Modelle. Autopilot
  ist ergänzend: Es implementiert keinen Editor- oder Chat-Loop, sondern
  liefert Task-Queue, Verify-Gate, Commit-Grenze, Ledger und Supervision um
  jeden Harness. Git-Sicherheit (Task-Branch, nur task-eigene Pfade stagen,
  kein blindes `git add -A`) ist eingebaut.
- **OpenHands** ist eine Agent-Runtime/Control-Plane mit eigener
  Ausführungsumgebung. Autopilot ist bewusst kleiner und lokal: eine Task-Queue
  und Policy-Schicht um eine bestehende Agent-CLI, ohne gehosteten Dienst. Die
  Harness-Adapter-Schnittstelle ist der Erweiterungspunkt für andere Runtimes.

## Features

- **Batch- und Endless-Modus** — `tasks.yaml`-Queue mit Abhängigkeiten und
  begrenzten Retries oder betreute Endless-Runden mit Themes, Memory und
  Fehlerlimit.
- **Verifizierte Commits** — Verify ist fail-closed: `verify: true` mit leeren
  `verify_commands` scheitert statt zu committen. Committet wird nur auf dem
  Task-Branch und nur mit task-eigenen Pfaden; unveränderte, bereits vorhandene
  Dateien (auch dirty oder untracked) bleiben dabei ausgenommen, auch wenn sie
  während der Task zur Staging-Area hinzugefügt werden (z. B. durch ein
  `git add -A` im Harness).
- **Git- und Push-Sicherheit** — geschützte Basis-Branches (`main`/`master`)
  werden abgelehnt, außer `AUTOPILOT_ALLOW_PROTECTED_BRANCH=1` ist explizit gesetzt; der Task-Branch wird vor der Arbeit
  ausgecheckt/erstellt; Pushes brauchen explizites Opt-in, nie Force-Push, und
  ein Push-Fehler ist ein Nicht-Erfolgs-Ergebnis.
- **Kosten- und Sicherheitskontrollen** — Task-Kostenlimits auf Basis
  gemeldeter Kosten, Modell-Fallback-Ketten, aktivitätsbasierte
  Stall-Erkennung, kooperativer STOP und Kostenbremse.
- **Terminal-first TUI** — Queue, Ledger, Kosten, Provider-Status und Health in
  einer schreibgeschützten Ansicht, plus Headless-Modus für Cron und CI.
- **Neutrale Supervision** — Watchdog mit `--check`, `--fix` und `--loop`,
  lokaler Health-Endpoint, optionale systemd-User-Units und redigierte Alerts.
- **BYOK, Secrets nur in Env** — Provider- und Modellprofile referenzieren
  Umgebungsvariablennamen, nie Inline-Secrets. Aufgelöste `{env:NAME}`-Werte
  werden nicht in `state.json` persistiert.

## Loslegen

Voraussetzungen: Linux, WSL2 oder Container mit `bash`, `git`, Python 3.11+
und — für echte Läufe — der **OpenCode-CLI** im `PATH` (`opencode --version`)
oder `AUTOPILOT_OPENCODE_BIN` darauf zeigend. Tests und die deterministische
Stub-Demo brauchen kein OpenCode, kein Netzwerk und keinen API-Key.

### 1. Installieren

<p align="center">
  <img src="docs/media/quickstart-install.png" alt="Autopilot im Terminal installieren" width="820">
</p>

```bash
git clone https://github.com/EternalPainModding/autopilot.git autopilot
cd autopilot
export AUTOPILOT_HOME="$PWD/.autopilot-state"
./src/install.sh --dry-run   # funktioniert ohne PyYAML oder .venv
./src/install.sh
```

Der Installer prüft Python 3.11+, gibt einen `opencode`-Preflight aus
(`opencode --version` / `AUTOPILOT_OPENCODE_BIN`), baut `.venv` aus der
gehashten Lockdatei, installiert die CLI und prüft sie. Ein fehlendes
OpenCode-Binary ist bei der Installation eine Warnung; ein echter Lauf mit dem
Standard-Harness mappt es auf Exit-Code `2` mit handlungsfähiger Meldung. Der
Installer liest und schreibt keine Secrets. Nutze `.venv/bin/autopilot`
explizit oder `source .venv/bin/activate`.

### 2. Provider-Zugang konfigurieren

<p align="center">
  <img src="docs/media/quickstart-provider.png" alt="Provider und Modellprofil konfigurieren" width="820">
</p>

```bash
export PROVIDER_A_KEY="<dein-api-key>"
export AUTOPILOT_PROVIDERS_CONFIG="$PWD/providers.json"
```

Provider- und Modellprofil-Dateien sind Validierungs-/Status-Metadaten: Sie
nennen `api_key_env` / `{env:NAME}`-Referenzen und enthalten nie Key-Werte.
**OpenCode besitzt die eigentliche Provider-Endpoint- und Auth-Konfiguration**
(eigene Config/Env); Autopilot übergibt nur die gewählte Modell-ID plus eine
Allowlist-Umgebung, die die Provider-Env-Namen aus deiner Registry enthält.
Vollständige Beispiele stehen im [Quickstart](docs/PRODUCT_QUICKSTART.md).

### 3. Aufgabenliste schreiben

```yaml
version: 2
defaults:
  repo: <dein-repo>
  branch: work/autopilot
  model: provider-a/model-a
  harness: opencode
  verify: true
tasks:
  - id: t1
    title: Erste verifizierte Aufgabe
    prompt: Mach eine kleine, fokussierte Änderung.
    verify_commands:
      - "python3 -m unittest discover -s tests"
```

### 4. Starten (Headless) und beobachten (schreibgeschütztes TUI)

```bash
.venv/bin/autopilot run --tasks tasks.yaml --state-dir "$AUTOPILOT_HOME"
.venv/bin/autopilot tui --state-dir "$AUTOPILOT_HOME"
```

`autopilot run` ist der Runner. Das TUI ist eine schreibgeschützte Projektion
desselben States und Ledgers; es führt keine Tasks aus. Für einen
netzwerkfreien Smoke-Pfad mit dem deterministischen Stub-Fixture:

```bash
.venv/bin/autopilot run --dry-run --tasks src/tests/fixtures/sample-tasks.yaml \
  --state-dir "$AUTOPILOT_HOME"
.venv/bin/autopilot run --tasks src/tests/fixtures/sample-tasks.yaml \
  --state-dir "$AUTOPILOT_HOME"   # Exit 1: dritter Task scheitert am Gate
```

TUI-Tasten, Supervisionsbefehle, Recovery (`autopilot retry`) und das
vollständige Task-Schema stehen im
[Quickstart](docs/PRODUCT_QUICKSTART.md).

## Grenzen, Exit-Codes und STOP-Semantik

**Grenzen (ehrlicher Umfang für v0.2.1)**

- OpenCode ist der einzige echte Harness; `stub` ist für Tests/Demos. Es gibt
  keinen `prime-agent`-Adapter; neue Harnesses nutzen die
  Adapter-Schnittstelle und sind noch nicht von Dritten validiert.
- Es gibt **kein Pre-Push-Gate**. Verify läuft vor dem Commit; Push ist ein
  separates explizites Opt-in (`AUTOPILOT_ALLOW_PUSH=1`) und nie Force-Push.
  Ein fehlgeschlagener Push ist ein Nicht-Erfolgs-Ergebnis (Exit `1`).
- Das Kostenlimit greift auf **gemeldete** Kosten. OpenCode liefert keine
  verlässliche Vorab-Schätzung, daher sind unbekannte Schätzungen standardmäßig
  erlaubt (fail-closed vor dem Claim per
  `AUTOPILOT_COST_CAP_REQUIRE_ESTIMATE=1`). Meldet der Harness gar keine
  Kosten, kann das Limit für diesen Lauf nicht durchgesetzt werden.
- Provider-Endpoints/Keys werden in OpenCode konfiguriert, nicht von Autopilot
  verwaltet. Die Provider-Registry ist Metadaten/Status und
  Env-Allowlisting.
- Das TUI ist schreibgeschützt; es gibt keine Web-UI. Windows/macOS werden nur
  eingeschränkt unterstützt (Linux/WSL2/Container sind das Hauptziel).
- Echte Provider-End-to-End-Läufe und eine unabhängige
  Zweitnutzer-Validierung auf einer frischen Maschine stehen noch aus; CI
  nutzt den Stub und ein Fake-OpenCode-Binary.

**Exit-Codes (`autopilot run`)**

| Code | Bedeutung |
|------|-----------|
| `0` | Abgeschlossen (alle Tasks done oder saubere `stop_after`-Grenze). |
| `1` | Teilerfolg/Fehler: failed/blocked Task, Verify-Fehler, Push-Fehler oder `--max-tasks`-Kürzung mit verbleibender Arbeit. |
| `2` | Konfigurationsfehler: ungültige Tasks-/Provider-/Profil-/Supervision-Config, fehlende `{env:NAME}`-Variable, fehlende Tasks-Datei oder fehlendes Harness-Binary. |
| `3` | Cost-Stop (Limit oder Kostenbremse). |
| `4` | STOP aktiv (Queue-Tasks gestoppt; aktiver Task kooperativ beendet). |
| `5` | Sonstiger Fehler, inklusive `stall_policy: end_run` und verweigerter Doppel-Leader. |

Stall-Detail: `stall_policy: stop_process_group` (Standard) stoppt die
Agent-Prozessgruppe, lässt den Task failed/blocked und der Lauf meldet
partial failure (Exit `1`); `stall_policy: end_run` beendet den Lauf mit dem
Stall-Outcome (Exit `5`). `--max-tasks N` stoppt nach N Tasks; bleibt Arbeit
übrig, endet der Lauf mit `1`, nicht `0`.

**STOP ist kooperativ.** `.venv/bin/autopilot stop` (oder TUI `s`) schreibt den
STOP-Sentinel, blockiert neue Claims und markiert wartende Tasks atomar als
`stopped`. Der aktive Task läuft zu Ende und kann committen; ein erzwungenes
Abbrechen eines laufenden Agenten gibt es in diesem Release nicht. Entferne
die `STOP`-Datei, um neue Claims zu erlauben.

## Dokumentation

- [Quickstart](docs/PRODUCT_QUICKSTART.md) — erster Lauf, Provider-/Profil-
  Konfiguration, Task-Schema, TUI-Tasten, Recovery.
- [Betrieb](docs/PRODUCT_OPERATIONS.md) — Supervision, Konfigurationsreferenz,
  Recovery-Runbook, Upgrade und Deinstallation.
- [Produktplan](docs/PRODUCT_PLAN.md) — Architektur und Design-Grenzen.
- [Roadmap](docs/PRODUCT_ROADMAP.md) — Meilensteine und weitere Entwicklung.
- [Changelog](src/CHANGELOG.md) — Release Notes und Versionshistorie.
- [Contributing](CONTRIBUTING.md) und [Security](SECURITY.md).

Interne Engineering-Dokumente (keine Nutzer-Guides): `src/NOTES.md`,
`src/RELEASE_READINESS.md`, `src/CLEAN_ENV_VERIFICATION.md`.

## Lizenz

Apache-2.0. Siehe [LICENSE](LICENSE).
