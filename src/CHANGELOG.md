<!-- SPDX-License-Identifier: Apache-2.0 -->
# Changelog — Autopilot (clean-room product)

All notable changes to Autopilot. Autopilot began as a private tool (v0.1)
that proved the approach in daily use; v0.2 is the clean, self-hosted,
community-ready rewrite.

## [0.2.0] — 2027-01-01

Released as tag `v0.2` in the private repository. Release-readiness evidence is
documented in `src/RELEASE_READINESS.md`; the independent second-user
clean-machine validation remains open for a future public release (plan
section 15, final DoD item). Version decision: final version `0.2.0` (package
metadata and `autopilot.__version__`).

### Added

- **Headless core and batch mode**: typed `tasks.yaml` v2 registry
  (`defaults`, `tasks`, `deps`, `stop_after`, `endless`), stdlib-only queue
  state machine with explicit transitions, retries, dependency blocking,
  leases, hard per-task cost caps, and STOP semantics.
- **Supervisor execution path**: claim -> harness -> verification commands ->
  commit/push policy -> ledger, deterministic exit codes (`0` ok, `1` partial
  failure, `2` config error, `3` cost stop, `4` STOP, `5` other error).
- **Harness abstraction and real adapter**: OpenCode default adapter contract
  plus deterministic stub adapter, process-group tracking, event/cost/diff
  reporting, and an extension path for additional harnesses.
- **Endless phase**: theme rotation, persistent endless memory, pre-start
  snapshots, progress checks, consecutive-failure limit, and no hidden global
  time limit.
- **Stall detection**: activity-window detection from process-group CPU, harness
  output/events, and workspace fingerprints; policies `wait`,
  `checkpoint_request`, `stop_process_group` (default), and `end_run`.
- **Fallback chains**: ordered per-task model fallback with failure
  classification (transient quota/rate-limit/timeout/capability only; auth and
  config fail fast) and model profiles with required source attribution.
- **Terminal operator view (TUI)**: Textual app with five keypress-switchable
  views (Batch/Queue, Live Ledger, Run & Cost, Provider Status, Status), help
  overlay, optional ASCII banner, read-only projection parity with headless
  summary, policy-mediated STOP/cost-brake/restart controls, and
  `--export-snapshot` for CI.
- **Supervision and alerting**: neutral `bin/autopilot-watchdog.sh`
  (`--check`, `--fix`, `--loop`), PID-safe leader lock and start-tick identity,
  duplicate-leader refusal, orphan process-group cleanup, stale-lease recovery,
  bounded restart failure handling, local health endpoint, and deduplicated
  redacted alerts (file, stdout, optional command/webhook hooks).
- **Clean-room install/uninstall**: `src/install.sh` (venv, hashed lock install,
  editable package, optional systemd user units, post-install check) and
  `src/uninstall.sh` (removes only venv and generated units; never touches state
  or secrets).
- **Shared release gate**: `bin/autopilot-check` / `autopilot check` with
  `--list` and `--only`, covering import, lockfile, unit suite, CLI smoke,
  state assertions, watchdog, health endpoint, console entry point, TUI
  snapshot, and install dry-run; the same gate runs in CI.
- **Supply-chain lockfile**: `src/requirements.lock` pins `pyyaml==6.0.4`,
  `textual==8.2.8`, and all transitive dependencies with SHA-256 hashes; the
  gate verifies exact direct pins, installed versions, and closure.
- **Product documentation**: concise root `README.md` (frontpage, quickstart,
  feature overview, lineage note, documentation links),
  `docs/PRODUCT_QUICKSTART.md`,
  `docs/PRODUCT_OPERATIONS.md` (operations, config, recovery, upgrade),
  `src/RELEASE_READINESS.md`, `src/CLEAN_ENV_VERIFICATION.md`, and
  `src/THIRD_PARTY_NOTICES.md`.
- **Clean-environment verification**: fresh isolated checkout + fresh venv
  verified install -> gate green -> first dry run -> watchdog check -> simulated
  crash -> `--fix` restart -> uninstall clean; commands and results recorded in
  `src/CLEAN_ENV_VERIFICATION.md`.

### Changed

- Added the central supervision config `config/supervision.json` (JSON,
  stdlib-only) read by watchdog, health, alerting, and TUI: watchdog interval/
  startup wait/failure bound/log path, health host/port, alert dedupe window/
  delivery hooks/timeouts, and TUI banner default. Resolution: explicit
  `--supervision-config` > `AUTOPILOT_SUPERVISION_CONFIG` >
  `<state_dir>/supervision.json` > repo `config/supervision.json` > defaults.
- Health endpoint default moved to the safe loopback port `127.0.0.1:18765`
  (configurable via config, `--host`/`--port`, and health env vars; avoids
  common dev/proxy port collisions). TUI Status view now shows health
  details/endpoint plus alert dedupe/counts/last event/delivery failures.
- Package version finalized from `0.2.0.dev0` to `0.2.0` (release `v0.2`).
- `pyproject.toml` now references the root product `README.md` as its readme.
- `src/install.sh` and CI install the hashed lock with
  `pip --require-hashes` before editable `--no-deps` installation.
- Product docs and scripts use placeholders only (`<your-repo>`,
  `$AUTOPILOT_HOME`, `provider-a/model-a`) with env-only secrets.
- Final TUI polish (R15): unified title/spacing/section-marker/header/footer
  rendering across plain and Textual renderers; semantic palette for task
  states and ledger events (sage success, amber warning, terracotta error,
  teal info); banner-on stays AUTOPILOT-only amber and falls back to a compact
  wordmark on small terminals; friendly empty states in all views and detail
  drill-downs; actionable read-only corrupt-state error state with rebuild
  guidance; complete context-sensitive help overlay shared by both renderers.

### Fixed

- Bughunt R16: ledger free-text/secret-shape redaction hardened, malformed `{env:...}` placeholders and invalid hosts fail closed, TUI accessibility config keys accepted, health bind/corrupt-state errors contained, alert rate-limit/dedupe concurrency fixed, corrupt-state rebuild quarantines, wait-stall projections resolve after completion, watchdog `--fix` serialized, and install/uninstall target safety hardened.
- Release gate now includes the `supervision-config` step validating the
  shipped supervision config; systemd watchdog timer cadence is rendered from
  the same config.
- Release gate product-path detection accepts either the repository `.venv`
  console script or an editable install on `PATH`, preserving CI behavior.
- State load sanitizes malformed/partial state and quarantines corrupt files
  instead of trusting a single file; ledger reads skip malformed lines.
- Alert dedupe/rate-limit/redaction paths are covered by tests and delivery
  failures are recorded rather than silent.

### Security

- Apache-2.0 license with SPDX headers on product source, scripts, packaging
  templates, docs, lockfile, and tests; clean-room boundary enforced by import
  tests; no personal paths, vendor names, or embedded secrets in the shipped
  product surface.
- Environment-only secrets, `{env:NAME}` placeholders with rejection of inline
  secret fields, recursive ledger/log/alert/TUI redaction, fail-closed push
  policy (no force-push, protected branches opt-in), and hashed dependency
  pinning with a gate scan.
