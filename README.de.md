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
einem Task-Branch. Pushes folgen expliziter Policy. Jeder echte Lauf (ohne
`--dry-run`) hinterlässt einen lokalen State und ein Append-only-Ledger.

**Self-hosted und BYOK.** Dein Repository, deine Keys, deine Runtime und dein
Stop-Knopf bleiben bei dir. Kein Cloud-Konto, keine gehostete Control Plane,
keine Telemetrie; Secrets bleiben in der Umgebung und werden nie in Config,
State oder Logs geschrieben.

## Demo: der verifizierte Loop

<p align="center">
  <img src="docs/media/demo-step1-run.png" alt="Terminal: autopilot run --tasks tasks.yaml --state-dir autopilot-state" width="820">
</p>
<p align="center">
  <sub><b>1 &mdash; starten</b>: Repository und Aufgabenliste übergeben.</sub>
</p>

<p align="center">
  <img src="docs/media/demo-step2-result.png" alt="Terminal: nach dem Lauf — die verifizierte Aufgabe ist ein Commit auf dem Task-Branch" width="820">
</p>
<p align="center">
  <sub><b>2 &mdash; verifiziert und committet</b>: die Aufgabe besteht ihr Verify-Gate und landet
  als Commit auf dem Task-Branch. Arbeit, die die Verifikation nicht besteht, wird nie committet.</sub>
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
- Wer eine Browser-UI will: Die Bedienoberfläche ist ein Terminal-TUI, eine
  schreibgeschützte Projektion von State/Ledger mit policy-vermittelten
  Controls.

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
  Task-Branch und nur mit task-eigenen Pfaden.
- **Git- und Push-Sicherheit** — geschützte Basis-Branches (`main`/`master`)
  werden abgelehnt, außer `AUTOPILOT_ALLOW_PROTECTED_BRANCH=1` ist explizit gesetzt; der Task-Branch wird vor der Arbeit
  ausgecheckt/erstellt; Pushes brauchen explizites Opt-in, nie Force-Push, und
  ein Push-Fehler ist ein Nicht-Erfolgs-Ergebnis.
- **Kosten- und Sicherheitskontrollen** — Task-Kostenlimits auf Basis
  gemeldeter Kosten, Modell-Fallback-Ketten, aktivitätsbasierte
  Stall-Erkennung, kooperativer STOP und Kostenbremse.
- **Terminal-first TUI** — Queue, Ledger, Kosten, Provider-Status und Health in
  einer schreibgeschützten Projektion mit policy-vermittelten Controls (STOP,
  Kostenbremse, gestoppten Task neu starten), plus Headless-Modus für Cron und
  CI.
- **Neutrale Supervision** — Watchdog mit `--check`, `--fix` und `--loop`,
  lokaler Health-Endpoint, optionale systemd-User-Units und redigierte Alerts.
- **BYOK, Secrets nur in Env** — Provider- und Modellprofile referenzieren
  Umgebungsvariablennamen, nie Inline-Secrets. Aufgelöste `{env:NAME}`-Werte
  werden nicht in `state.json` persistiert.

## Loslegen

Autopilot ist ein **Tool**, das du einmal installierst. Danach arbeitet es
gegen **dein Repository** — ein separates Git-Checkout mit dem Code, den du
ändern willst. Nichts unten ändert dein Projekt, bis du einen Task startest,
und das Autopilot-Checkout ist nicht dein Arbeits-Repository.

### 1. Voraussetzungen

- Linux, WSL2 oder ein Container mit `bash` und `git`.
- Python 3.11+ (`python3 --version`).
- Für echte Läufe: die **OpenCode-CLI, installiert mit einem konfigurierten
  Modell** (Schritt 3). Der optionale Stub-Smoke in Schritt 6 braucht kein
  OpenCode, kein Netzwerk und keinen API-Key.

### 2. Teil A — Das Autopilot-Tool installieren (einmalig)

<p align="center">
  <img src="docs/media/quickstart-install.png" alt="Autopilot im Terminal installieren" width="820">
</p>

```bash
git clone https://github.com/EternalPainModding/autopilot.git ~/autopilot
cd ~/autopilot
export AUTOPILOT_HOME="$PWD/.autopilot-state"
./src/install.sh --dry-run   # nur Vorschau; funktioniert ohne PyYAML oder .venv
./src/install.sh
```

Der Installer prüft Python 3.11+, gibt einen `opencode`-Preflight aus (ein
fehlendes Binary ist bei der Installation nur eine Warnung), baut `.venv` aus
der gehashten Lockdatei, installiert die CLI und prüft sie. Er liest und
schreibt keine Secrets. Nutze `.venv/bin/autopilot` explizit oder
`source .venv/bin/activate`.

### 3. OpenCode vorbereiten

OpenCode ist der Standard-Harness für echte Läufe. Er besitzt Provider-Endpoints
und Auth in **seiner eigenen** Config; Autopilot übergibt nur die Modell-ID aus
`tasks.yaml`.

1. Installiere die OpenCode-CLI nach der offiziellen Anleitung:
   <https://opencode.ai/docs/>. Unter Linux/WSL2 ist der aktuelle
   Curl-Installer:

   ```bash
   curl -fsSL https://opencode.ai/install | bash
   ```

2. Verbinde einen Provider und wähle ein Modell in OpenCode. Starte `opencode`,
   nutze `/connect` für die Provider-Zugangsdaten und `/models` für die
   Modellauswahl (siehe <https://opencode.ai/docs/providers/> und
   <https://opencode.ai/docs/models/>). Um es als OpenCode-Standard zu setzen,
   trage die ID in `~/.config/opencode/opencode.json` ein:

   ```jsonc
   {
     "$schema": "https://opencode.ai/config.json",
     "model": "provider/model"
   }
   ```

   Ersetze `provider/model` durch die exakte ID, die `/models` für deinen
   verbundenen Provider zeigt.

3. Bestätige, dass die CLI im `PATH` liegt:

   ```bash
   opencode --version
   ```

Liegt `opencode` nicht im `PATH`, setze `AUTOPILOT_OPENCODE_BIN` auf den
absoluten Pfad. Ein echter Lauf mit fehlendem Harness-Binary endet mit Exit `2`
und einer klaren Meldung.

### 4. Teil B — Autopilot auf dein Repository zeigen lassen

Erstelle `~/autopilot/tasks.yaml`. Diese Datei konfiguriert das Tool; sie
gehört **nicht** in dein Ziel-Repository. Setze `repo:` auf den Pfad des
Repositories, das Autopilot bearbeiten soll (ein Git-Checkout), zum Beispiel
`~/code/my-app`:

```yaml
version: 2
defaults:
  repo: ~/code/my-app                # Pfad zu DEINEM Repository, nicht Autopilot
  branch: work/autopilot
  model: provider/model              # die exakte ID aus OpenCode in Schritt 3
  harness: opencode
  verify: true
tasks:
  - id: t1
    title: Erste verifizierte Aufgabe
    prompt: Mach eine kleine, fokussierte Änderung und fasse sie in einem Satz zusammen.
    verify_commands:
      - "python3 -m unittest discover -s tests"
```

- Ersetze `~/code/my-app` durch den tatsächlichen Pfad zu deinem Repository
  (absolute Pfade funktionieren ebenfalls).
- Ersetze das Beispiel-`model` durch die exakte `provider/model`-ID, die du in
  Schritt 3 konfiguriert hast.
- Ersetze den Beispiel-eintrag in `verify_commands` durch den echten Test- oder
  Lint-Befehl deines Projekts. Er läuft vor dem Commit in deinem Repository;
  `verify: true` mit leerer Liste scheitert statt zu committen.
- `branch` wird vor der Arbeit in deinem Repository erstellt oder ausgecheckt.
  Geschützte Basis-Branches (`main`/`master`) werden abgelehnt, außer
  `AUTOPILOT_ALLOW_PROTECTED_BRANCH=1` ist explizit gesetzt.

### 5. Starten

Aus `~/autopilot`:

```bash
.venv/bin/autopilot run --tasks tasks.yaml --state-dir "$AUTOPILOT_HOME"
```

Beobachte das Append-only-Ledger in einem anderen Terminal:

```bash
tail -f "$AUTOPILOT_HOME/ledger.jsonl"
```

Danach die Terminal-Bedienansicht (TUI) öffnen:

<p align="center">
  <img src="docs/media/quickstart-tui.png" alt="Schreibgeschützte Autopilot-Terminal-Ansicht" width="820">
</p>

```bash
.venv/bin/autopilot tui --state-dir "$AUTOPILOT_HOME"
```

`run` übernimmt Tasks, startet OpenCode in deinem Repository, prüft und
committet nur verifizierte Arbeit auf dem Task-Branch. Das TUI ist eine
schreibgeschützte Projektion desselben States und Ledgers plus
policy-vermittelte Controls (STOP, Kostenbremse, gestoppten Task neu starten);
es führt keine Tasks aus und bearbeitet keine Tasks. Pushes sind
standardmäßig aus; `AUTOPILOT_ALLOW_PUSH=1` erlaubt sie (nie Force-Push). STOP
ist kooperativ: `.venv/bin/autopilot stop --state-dir "$AUTOPILOT_HOME"`
blockiert neue Claims und markiert wartende Tasks als `stopped`; der aktive
Task läuft zu Ende und kann committen.

### 6. Optional: Nachweis ohne Einrichtung

Das deterministische Stub-Fixture läuft aus dem Autopilot-Checkout und braucht
kein OpenCode, kein Netzwerk und keinen API-Key:

```bash
.venv/bin/autopilot run --dry-run --tasks src/tests/fixtures/sample-tasks.yaml \
  --state-dir "$AUTOPILOT_HOME"
.venv/bin/autopilot run --tasks src/tests/fixtures/sample-tasks.yaml \
  --state-dir "$AUTOPILOT_HOME"   # Exit 1: dritter Task scheitert am Verify-Gate
```

### Fortgeschritten: Provider-Registry (BYOK) — nicht fürs Loslegen nötig

In v0.2.1 ist die optionale Provider-Registry (`providers.json`,
`AUTOPILOT_PROVIDERS_CONFIG`) nur Validierungs-/Status-Metadaten. Sie
konfiguriert keinen Provider-Zugang: OpenCode besitzt weiterhin Endpoints und
Auth. Autopilot übergibt die Modell-ID plus eine Allowlist-Umgebung, die die
Provider-Env-Namen aus deiner Registry enthält. Die von `api_key_env` benannte
Variable (z. B. `PROVIDER_A_KEY`) zu setzen macht sie nur für den Harness
verfügbar; sie konfiguriert nicht die Provider-Auth von OpenCode selbst.
TUI-Tasten, Supervisionsbefehle, Recovery (`autopilot retry`) und das
vollständige Task-Schema stehen im [Quickstart](docs/PRODUCT_QUICKSTART.md).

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
- Das TUI ist eine schreibgeschützte Projektion mit policy-vermittelten
  Controls (STOP, Kostenbremse, gestoppten Task neu starten); es gibt keine
  Task-Bearbeitung und keine Web-UI. Windows/macOS werden nur eingeschränkt
  unterstützt (Linux/WSL2/Container sind das Hauptziel).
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

- [Quickstart](docs/PRODUCT_QUICKSTART.md) — erster Lauf, OpenCode-Einrichtung,
  Task-Schema, TUI-Tasten, Recovery.
- [Betrieb](docs/PRODUCT_OPERATIONS.md) — Supervision, Konfigurationsreferenz,
  Recovery-Runbook, Upgrade und Deinstallation.
- [Produktplan](docs/PRODUCT_PLAN.md) — Architektur und Design-Grenzen.
- [Roadmap](docs/PRODUCT_ROADMAP.md) — Meilensteine und weitere Entwicklung.
- [Changelog](src/CHANGELOG.md) — Release Notes und Versionshistorie.
- [Contributing](CONTRIBUTING.md) und [Security](SECURITY.md).

Single Source of Truth: das Verhalten ist durch den Code definiert; erste
Schritte, Task-Schema und TUI-Tasten stehen im Quickstart; Supervision,
Konfiguration, Recovery und Upgrade in Operations; Architektur und
Design-Grenzen im Produktplan; Release Notes im Changelog. Interne Engineering-Dokumente
(keine Nutzer-Guides): `src/NOTES.md`, `src/RELEASE_READINESS.md`,
`src/CLEAN_ENV_VERIFICATION.md`.

## Lizenz

Apache-2.0. Siehe [LICENSE](LICENSE).
