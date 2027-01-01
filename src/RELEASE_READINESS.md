<!-- SPDX-License-Identifier: Apache-2.0 -->
# Autopilot release readiness (v0.2)

Status date: 2027-01-01 (R17 final bughunt sweep — CLEAN)
Branch: `main`
Release status: tag `v0.2` cut in the private repository; public release
pending independent second-user validation.

## Version decision

- Final release version: **0.2.0** (CHANGELOG trajectory v0.2).
- Package metadata (`pyproject.toml`) and `autopilot.__version__` are `0.2.0`.
  Evidence: `pyproject.toml`, `src/autopilot/__init__.py`,
  `src/tests/test_release_readiness.py::ReleaseMetadataTests`.
- `src/CHANGELOG.md` is finalized as `[0.2.0]` for release `v0.2`.
  Evidence: `src/CHANGELOG.md`, `src/NOTES.md` (R6/R7 sections).
- Tag `v0.2` and release `v0.2` were cut on `main` in the private repository by
  owner direction. The independent second-user clean-machine validation remains
  open for a future public release. Evidence: `src/CHANGELOG.md`, this file,
  private repository tag `v0.2`.

## Workstream status

- **WS-5 — Supply-chain pinning:** `src/requirements.lock` pins `pyyaml==6.0.4`,
  `textual==8.2.8`, and all transitive dependencies with published SHA-256
  hashes. `src/install.sh` and CI install with
  `pip install --require-hashes -r src/requirements.lock` then editable
  `--no-deps`. The shared gate step `lockfile` verifies exact pins, hashes,
  `pyproject.toml` direct pins, installed versions, and transitive closure.
  `src/THIRD_PARTY_NOTICES.md` records dependency licenses/sources; lockfile
  rollback is documented in `docs/PRODUCT_OPERATIONS.md`.
  Evidence: `src/requirements.lock`, `src/autopilot/cli/lockfile.py`,
  `src/autopilot/cli/check.py` (`lockfile` step), `.github/workflows/ci.yml`,
  `src/tests/test_release_readiness.py::LockfileParserTests`.
- **WS-7 — `install.sh` hardening + supervision config:** `src/install.sh`
  checks Python 3.11+, creates/reuses `.venv`, creates `$AUTOPILOT_HOME/logs`,
  installs from the hashed lock, never touches secrets, handles existing
  installs idempotently, optionally renders systemd user units (timer cadence
  from `config/supervision.json`), and runs a post-install CLI check.
  Rollback/uninstall is documented and `src/uninstall.sh` preserves user data.
  The central `config/supervision.json` drives watchdog intervals/failure
  bound, health host/port (safe default `127.0.0.1:18765`, not a common
  dev/proxy port), alert dedupe window/delivery hooks, and TUI banner default;
  gate step `supervision-config` validates it.
  Evidence: `src/install.sh`, `src/uninstall.sh`, `config/supervision.json`,
  `src/autopilot/supervision/config.py`, `src/autopilot/supervision/{watchdog,health,alerts}.py`,
  `src/autopilot/tui/config.py`, `src/tests/test_install_and_gate.py`,
  `src/tests/test_supervision_config.py`, `src/CLEAN_ENV_VERIFICATION.md`.
- **WS-9 — Documentation alignment:** `README.md` is a concise product
  frontpage (what Autopilot is, minimal quickstart, core features at a glance,
  lineage note, and links to deep documentation; placeholders only). Product
  docs are `docs/PRODUCT_QUICKSTART.md`, `docs/PRODUCT_OPERATIONS.md`,
  `docs/PRODUCT_PLAN.md`, and `docs/PRODUCT_ROADMAP.md`. `src/NOTES.md` records
  the layout choice and R7 config/port/TUI decisions.
  Evidence: `README.md`, `docs/PRODUCT_QUICKSTART.md`,
  `docs/PRODUCT_OPERATIONS.md`, `docs/PRODUCT_PLAN.md`,
  `docs/PRODUCT_ROADMAP.md`, `src/NOTES.md`,
  `src/tests/test_release_readiness.py::ProductDocsTests`.
- **WS-11 — Release-readiness and private v0.2 tag:** version decision,
  finalized CHANGELOG, executed release checklist, clean-environment
  install/uninstall verification, DoD evidence pointers, and this verdict are
  documented. Tag `v0.2` is cut in the private repository; public release
  remains pending second-user validation.
  Evidence: `src/CHANGELOG.md`, `src/CLEAN_ENV_VERIFICATION.md`,
  `src/RELEASE_READINESS.md`, `src/tests/test_release_readiness.py`.
- **WS-12 — End-to-end supervision test:** unit/E2E tests cover live STOP, cost
  brake, stall restart, watchdog check/fix restart of a killed leader, fresh
  ledger events, delivered crash alert, duplicate-leader refusal, orphan
  cleanup, and dependency/import restart-failure visibility with bounded
  retries. Clean-environment verification (isolated fresh checkout + fresh venv,
  container-equivalent because no container daemon is available) proved install
  -> gate -> first run -> watchdog check -> simulated crash -> `--fix` restart
  -> uninstall clean; commands/results are in `src/CLEAN_ENV_VERIFICATION.md`.
  Evidence: `src/tests/test_supervision_e2e.py`,
  `src/tests/test_watchdog_supervision.py`, `bin/autopilot-watchdog.sh`,
  `src/CLEAN_ENV_VERIFICATION.md`.
- **WS-14 — TUI finish:** five views, four-region layout, keymap consistency
  (1–5, Tab/Shift-Tab, `?`, `Esc`, `q`, j/k/arrows, Enter, policy-mediated
  s/b/r), Status view with health details/endpoint and alert dedupe/counts/
  last event/delivery failures; ASCII banner remains optional and off by
  default (config/env/flag).
  Evidence: `src/autopilot/tui/{app,keymap,views,config,status}.py`,
  `src/tests/test_tui_views.py`, `src/tests/test_tui_parity.py`,
  `src/tests/test_tui_controls.py`, `src/tests/test_supervision_config.py`.
- **R15 — Final UX polish + DoD verification:** unified view title/spacing/
  section-marker/header/footer rendering across the plain and Textual
  renderers; semantic palette centralized for states and ledger events
  (sage success, amber warning, terracotta error, teal info); banner-on is
  AUTOPILOT-only amber with no legacy brand, banner-off is clean by default,
  and small terminals fall back to the compact AUTOPILOT wordmark; friendly
  empty states in every view (including detail drill-downs); actionable
  corrupt/unreadable `state.json` error state (read-only, with rebuild
  guidance) surfaced in header, Queue and Status; complete context-sensitive
  help overlay shared by both renderers; responsive accessibility from R14
  preserved. All 11 technical DoD items re-verified; second-user validation
  remains the only open human gate.
  Evidence: `src/autopilot/tui/{views,render,keymap,theme,app}.py`,
  `src/tests/test_tui_ux_r15.py` (12 tests; full suite 308 tests green),
  `bin/autopilot-check` -> `GATE: ALL GREEN` (15 steps).

## Bug-Hunt Status: CLEAN (R10–R17)

Final verdict of the four-round bughunt series: **CLEAN — zero known open
bugs**. Every finding from R10–R16 is fixed with a reproducing test, and the
R17 adversarial fuzz sweep found only edge-case parser bugs which were fixed
in the same round.

| Round | Focus | Outcome |
|-------|-------|---------|
| R10 | Core, supervision, TUI errors | fixed, regression tests green |
| R11 | Harness, provider, verify, supervision integration | fixed, regression tests green |
| R16 | Fresh-eyes audit, redaction/config/state/health/watchdog/alerts | 31 regression tests, 8 residual findings handed to R17 |
| R17 | Final fuzz sweep + R16 residuals | 20 new tests; all 8 residuals fixed; 3 fuzz findings fixed; **remaining findings: none** |

R17 verification evidence: `src/tests/test_bughunt_r17.py` (fuzz corpus over
registry/YAML, ledger, state, and JSON config loaders plus one reproducing test
per R16 residual); full suite **359 tests, `OK`** with `.venv` (zero
failures/errors/skips); `bin/autopilot-check` -> **`GATE: ALL GREEN`** (15
steps); `py_compile` and `bash -n` clean; TUI screenshots re-rendered to the
R17 scratch output directory (`ap-shots-r17/`). Details and file:line
references are recorded in `src/NOTES.md` (R17 section).

R17 fixed residuals: bounded git timeout with process-group kill
(`supervisor/commit.py`), fail-closed TUI config (`tui/config.py`), unique
atomic pid-file temp files (`core/process.py`), isolated gate `state-assert`
(`cli/check.py`), bounded health ledger tail (`supervision/health.py` +
`core/ledger.py`), serialized state writes with STOP-control preservation
(`core/state.py` + `cli/controls.py` + `supervisor/runner.py`), stable legacy
alert-backfill dedupe keys (`supervision/alerts.py`), and provider
unknown-field/base-URL validation (`providers/registry.py`). R17 fuzz fixes:
null endless failure cap (`core/registry.py`), extreme JSON payloads across
ledger/state/config/TUI/alerts/watchdog (`ValueError`/`RecursionError`
contained), and extreme YAML payloads (`cli/registry.py`).

## Release checklist execution

- [x] Branch is `main`; single clean initial commit; no legacy history.
  Evidence: `git branch --show-current` -> `main`; `git log --oneline` shows
  one initial v0.2 commit.
- [x] `py_compile` on all product Python files passes.
  Evidence: `python3 -m py_compile src/autopilot/**/*.py src/tests/*.py bin/*.py`
  (R15 run, exit 0).
- [x] `bash -n` on `src/install.sh`, `src/uninstall.sh`, `bin/autopilot-check`,
      `bin/autopilot-watchdog.sh` passes.
  Evidence: `bash -n src/install.sh src/uninstall.sh bin/autopilot-check bin/autopilot-watchdog.sh`
  (R15 run, exit 0).
- [x] Hashed lockfile matches `pyproject.toml` and the installed environment
      (`lockfile` gate step).
  Evidence: `bin/autopilot-check --only lockfile` -> `OK lockfile`,
  `src/autopilot/cli/lockfile.py`, `src/tests/test_release_readiness.py`.
- [x] Central supervision config validates (`supervision-config` gate step).
  Evidence: `bin/autopilot-check --only supervision-config` -> `OK
  supervision-config`; `python3 -m autopilot.supervision.config --validate --root .`
  -> `supervision config ok`; `config/supervision.json`,
  `src/tests/test_supervision_config.py`.
- [x] `PYTHONPATH=src .venv/bin/python -m unittest discover -s src/tests`
      passes (>= 200 tests, zero failures/errors).
  Evidence: R15 run: 308 tests, `OK` with `.venv` pinned Textual (zero
  failures/errors/skips); system interpreter run skips only optional Textual
  tests explicitly; suite files under `src/tests/` including
  `src/tests/test_tui_ux_r15.py`.
- [x] `bin/autopilot-check` prints `GATE: ALL GREEN` (all 15 steps including
      `lockfile`, `supervision-config`, product-path/console-bin, TUI snapshot,
      install dry-run).
  Evidence: R15 run `bin/autopilot-check` -> `GATE: ALL GREEN` (15 steps);
  `src/autopilot/cli/check.py` (`STEP_NAMES`); `src/CLEAN_ENV_VERIFICATION.md`.
- [x] Clean-environment verification executed and documented
      (`src/CLEAN_ENV_VERIFICATION.md`): fresh checkout + fresh venv, install,
      gate green, first dry run, watchdog healthy, simulated crash, `--fix`
      restart with fresh ledger events + crash alert, uninstall clean while
      preserving state.
  Evidence: `src/CLEAN_ENV_VERIFICATION.md` (commands + exit-code table);
  `src/tests/test_install_and_gate.py`.
- [x] License/provenance: Apache-2.0 `LICENSE`, SPDX headers on new/product
      files, `src/THIRD_PARTY_NOTICES.md`, import-boundary/guard tests pass.
  Evidence: `LICENSE`, `src/THIRD_PARTY_NOTICES.md`,
  `src/tests/test_import_boundaries.py`, `src/tests/test_install_and_gate.py::NewShippedSurfaceGuardTests`,
  `src/tests/test_release_readiness.py`.
- [x] No personal paths, vendor names, service assumptions, or embedded secrets
      in the shipped product surface (`README.md`, product docs, scripts,
      templates, source, lockfile, supervision config).
  Evidence: `src/tests/test_import_boundaries.py`,
  `src/tests/test_install_and_gate.py`, `src/tests/test_release_readiness.py`
  banned-pattern scans; `config/supervision.json` hook values are null or
  `{env:NAME}` placeholders only.
- [x] Release tag `v0.2` cut in the private repository (owner decision);
      public release remains pending second-user validation.
  Evidence: `src/CHANGELOG.md`, this file; private repository tag `v0.2`.

## Definition of Done (plan section 15)

- [x] **Fresh Linux environment with only `python3` prerequisites; no author
      machine/profile/secret/cron/personal service.**
      Evidence: `src/CLEAN_ENV_VERIFICATION.md` (isolated checkout + fresh
      `HOME`/`XDG_CONFIG_HOME`/`AUTOPILOT_HOME` + fresh venv, container-equivalent
      because `docker info`/`podman` unavailable); `src/install.sh`;
      `src/tests/test_install_and_gate.py::InstallScriptTests`.
- [x] **User supplies own provider key/environment; no built-in accounts or
      credentials in repo/examples/docs.**
      Evidence: env-only provider config (`api_key_env`), `{env:NAME}`
      resolution in `src/autopilot/providers/config.py` and
      `src/autopilot/supervision/config.py`; inline-secret rejection/redaction
      tests in `src/tests/test_provider_wiring.py`,
      `src/tests/test_providers_harness_supervision.py`,
      `src/tests/test_alerts.py`, `src/tests/test_tui_views.py`; placeholder-only
      docs in `README.md`, `docs/PRODUCT_QUICKSTART.md`,
      `docs/PRODUCT_OPERATIONS.md`.
- [x] **Clone, install, and configure using documented generic steps and
      `$AUTOPILOT_HOME`.**
      Evidence: `README.md` (Quickstart/Configuration),
      `docs/PRODUCT_QUICKSTART.md` (§1–§3), `docs/PRODUCT_OPERATIONS.md`
      (Configuration reference); clean-environment install + dry-run results in
      `src/CLEAN_ENV_VERIFICATION.md`.
- [x] **Create a minimal `tasks.yaml` v2 with placeholder repo/endpoint and
      model profile; run one task.**
      Evidence: sample in `README.md` / `docs/PRODUCT_QUICKSTART.md` (§3),
      fixture `src/tests/fixtures/sample-tasks.yaml`, gate steps `cli-dryrun`,
      `cli-run`, `state-assert`, tests in
      `src/tests/test_cli_headless.py` and
      `src/tests/test_tui_parity.py`; clean-environment first dry run and live
      stub run in `src/CLEAN_ENV_VERIFICATION.md`.
- [x] **Queue claims work, supervisor/harness/provider path executes, verify
      gates run, outcome is safe commit/push or clear blocked/error state.**
      Evidence: `src/autopilot/core/queue.py`, `src/autopilot/supervisor/`,
      `src/autopilot/harness/`, `src/autopilot/providers/`;
      `src/tests/test_supervisor_headless.py`,
      `src/tests/test_cli_headless.py`, `src/tests/test_real_harness.py`,
      `src/tests/test_supervision_e2e.py`; gate `cli-run` + `state-assert`.
- [x] **Ledger and state are coherent; TUI view matches state/ledger; STOP and
      cost caps behave; endless mode has no hidden time limits.**
      Evidence: `src/tests/test_tui_parity.py`, `src/tests/test_tui_views.py`,
      `src/tests/test_tui_controls.py`, `src/tests/test_state_recovery.py`,
      `src/tests/test_state_ledger_policy.py`,
      `src/tests/test_endless_phase.py`, `src/tests/test_stall_detection.py`,
      live STOP/cost E2E in `src/tests/test_supervision_e2e.py`; Status view
      health/alert detail tests in `src/tests/test_supervision_config.py`;
      R15 view consistency/semantic-color/empty-state/help tests in
      `src/tests/test_tui_ux_r15.py`.
- [x] **Watchdog/supervision mode restarts and recovers without vendor-specific
      requirements; orphan cleanup and PID-safe restarts demonstrated.**
      Evidence: `src/tests/test_watchdog_supervision.py`,
      `src/tests/test_supervision_e2e.py`, clean-environment simulated crash +
      `--fix` restart (new PID, fresh `watchdog_restart`/`stale_lease_recovered`/
      `watchdog_stale_pid_cleared` ledger events and `crash` alert) in
      `src/CLEAN_ENV_VERIFICATION.md`; neutral shell entry
      `bin/autopilot-watchdog.sh`; central config read in
      `src/autopilot/supervision/watchdog.py` and
      `src/tests/test_supervision_config.py`.
- [x] **No personal paths, names, services, or secrets in shipped
      code/scripts/docs; guard tests and CI pass.**
      Evidence: `src/tests/test_import_boundaries.py`,
      `src/tests/test_install_and_gate.py`,
      `src/tests/test_release_readiness.py` banned-pattern scans over
      README/product docs/new surface and `config/supervision.json`; CI workflow
      `.github/workflows/ci.yml` installs from lock and runs
      `bin/autopilot-check`.
- [x] **License/provenance checks pass; dependencies pinned; release gate
      passes; users run same gates locally.**
      Evidence: `LICENSE` (Apache-2.0), SPDX headers, `src/THIRD_PARTY_NOTICES.md`,
      hashed `src/requirements.lock`, gate steps `lockfile` +
      `supervision-config`, `bin/autopilot-check` -> `GATE: ALL GREEN`; documented
      local commands equal CI commands (`README.md`, `.github/workflows/ci.yml`).
- [x] **Recovery runbook works for stale lease, crash, partial commit, failed
      gate, cost-burn stop, and state/ledger rebuild.**
      Evidence: "Recovery runbook" in `docs/PRODUCT_OPERATIONS.md`; tests
      `src/tests/test_state_recovery.py`, `src/tests/test_cli_headless.py`,
      `src/tests/test_supervision_e2e.py`,
      `src/tests/test_watchdog_supervision.py`,
      `src/tests/test_real_harness.py` (commit/verify paths); R15 corrupt-state
      TUI error-state guidance in `src/tests/test_tui_ux_r15.py`.
- [x] **Program runs fully in the terminal (headless runner + TUI operator
      view); no web server, account, or GUI required.**
      Evidence: `autopilot run`, `autopilot tui`, `--export-snapshot` in
      `src/autopilot/cli/main.py` and `src/autopilot/tui/`;
      `src/tests/test_tui_views.py`, `src/tests/test_tui_controls.py`,
      `src/tests/test_tui_cli_skeleton.py`, `src/tests/test_tui_ux_r15.py`;
      headless/CI gate steps; health server is local-only and optional (safe
      default `127.0.0.1:18765` from `config/supervision.json`).
- [ ] **Second user, without the author, completes the fresh-machine flow and
      reports a first verified commit or an explicit, actionable blocker.**
      Status: **OPEN — this is the ONLY human-required open DoD item.** All
      other 11 DoD items are verified above with reproducible evidence; this
      one cannot be self-certified by the author and is the gating item before
      any public release (the private `v0.2` tag is already cut by owner
      direction). Evidence: pending independent second-user report (report
      template in the runbook below). Exact runbook:
      [Fresh-machine runbook (second user)](#fresh-machine-runbook-second-user).

### R15 DoD verification summary (2027-01-01)

| DoD point | Status | Evidence (fresh R15 run) |
|-----------|--------|--------------------------|
| 1. Fresh Linux environment, only `python3` prerequisites | erfüllt | `src/CLEAN_ENV_VERIFICATION.md`; `src/tests/test_install_and_gate.py`; `bin/autopilot-check` 15/15 green |
| 2. User-supplied provider key; no built-in accounts/secrets | erfüllt | env-only config + inline-secret rejection/redaction tests; `src/tests/test_tui_ux_r15.py` corrupt-state/error display read-only; banned-pattern scans |
| 3. Generic clone/install/config with `$AUTOPILOT_HOME` | erfüllt | `README.md`, `docs/PRODUCT_QUICKSTART.md`, `docs/PRODUCT_OPERATIONS.md`; `src/tests/test_install_and_gate.py`; `src/CLEAN_ENV_VERIFICATION.md` |
| 4. Minimal `tasks.yaml` v2 + one task run | erfüllt | `src/tests/fixtures/sample-tasks.yaml`; gate `cli-dryrun`/`cli-run`/`state-assert`; `src/tests/test_cli_headless.py` |
| 5. Queue/supervisor/harness/provider/verify/commit path | erfüllt | `src/tests/test_supervisor_headless.py`, `test_cli_headless.py`, `test_real_harness.py`, `test_supervision_e2e.py`; gate `cli-run` + `state-assert` |
| 6. Coherent ledger/state; TUI matches; STOP/cost/endless | erfüllt | `src/tests/test_tui_parity.py`, `test_state_recovery.py`, `test_endless_phase.py`, `test_supervision_e2e.py`, `test_tui_ux_r15.py`; 308 tests green |
| 7. Watchdog supervision restarts/recovery, orphan/PID safety | erfüllt | `src/tests/test_watchdog_supervision.py`, `test_supervision_e2e.py`; `src/CLEAN_ENV_VERIFICATION.md` crash/`--fix` run; gate `watchdog-check` |
| 8. No personal paths/names/services/secrets; guards/CI pass | erfüllt | `src/tests/test_import_boundaries.py`, `test_install_and_gate.py`, `test_release_readiness.py`; CI workflow; R15 tests |
| 9. License/provenance, pinned deps, local=CI gate | erfüllt | Apache-2.0 `LICENSE` + SPDX; `src/THIRD_PARTY_NOTICES.md`; hashed `src/requirements.lock`; gate `lockfile` + `GATE: ALL GREEN` |
| 10. Recovery runbook covers all failure modes | erfüllt | `docs/PRODUCT_OPERATIONS.md` Recovery runbook; `test_state_recovery.py`, `test_cli_headless.py`, `test_supervision_e2e.py`, `test_watchdog_supervision.py`, `test_tui_ux_r15.py` |
| 11. Fully terminal (headless runner + TUI); no web/GUI/account | erfüllt | `autopilot run`, `autopilot tui`, `--export-snapshot`; `src/tests/test_tui_ux_r15.py`; R15 screenshots of all 5 views/help/banner/empty/error states |
| 12. Independent second-user fresh-machine validation | **offen** | Only human-required gate; exact runbook below; private `v0.2` tag cut, public release pending |

## Fresh-machine runbook (second user — the ONLY human-required open item)

Audience: an independent person on a clean Linux machine/WSL2/container with
`python3` (3.11+), `bash`, `git`, and their **own** provider API key. Time
needed: about 5–15 minutes. No author services, personal paths, or pre-existing
Autopilot state are used. Replace every `<...>` placeholder.

```bash
# 1. Clone and enter the product checkout (default branch: main)
git clone <your-repo-url> autopilot
cd autopilot

# 2. Fresh isolated state + install (no secrets touched by the installer)
export AUTOPILOT_HOME="$PWD/.autopilot-state"
./src/install.sh --dry-run
./src/install.sh
bin/autopilot-check                 # expect: GATE: ALL GREEN

# 3. Configure your own provider key (environment-only) and model profile
export PROVIDER_A_KEY="<your-own-api-key>"
cat > "$AUTOPILOT_HOME/providers.json" <<'JSON'
{
  "providers": [
    {
      "name": "provider-a",
      "base_url": "https://<your-endpoint>/v1",
      "api_key_env": "PROVIDER_A_KEY",
      "default_model_profile": "profile-a",
      "capabilities": ["chat", "tools"]
    }
  ]
}
JSON
cat > "$AUTOPILOT_HOME/model_profiles.json" <<'JSON'
{
  "profiles": {
    "profile-a": {
      "model": "provider-a/<your-model-id>",
      "provider": "provider-a",
      "source": "vendor documentation"
    }
  }
}
JSON
export AUTOPILOT_PROVIDERS_CONFIG="$AUTOPILOT_HOME/providers.json"
export AUTOPILOT_MODEL_PROFILES="$AUTOPILOT_HOME/model_profiles.json"

# 4. Create a scratch target repo and a minimal tasks.yaml v2
mkdir -p "$AUTOPILOT_HOME/demo-repo"
git -C "$AUTOPILOT_HOME/demo-repo" init -b experimental
git -C "$AUTOPILOT_HOME/demo-repo" config user.email "second-user@example.invalid"
git -C "$AUTOPILOT_HOME/demo-repo" config user.name "Second User"
printf 'seed\n' > "$AUTOPILOT_HOME/demo-repo/README.md"
git -C "$AUTOPILOT_HOME/demo-repo" add README.md
git -C "$AUTOPILOT_HOME/demo-repo" commit -m "chore: seed"

cat > "$AUTOPILOT_HOME/tasks.yaml" <<'YAML'
version: 2
defaults:
  repo: <absolute-path-to-your-demo-repo>
  branch: experimental
  model: profile-a
  harness: opencode
  verify: true
  commit_required: true
  retries: 1
  stall_seconds: 600
  lease_seconds: 600
stop_after: t1
tasks:
  - id: t1
    title: First verified change
    prompt: >-
      Add a short note to README.md explaining that this repository was used
      for the Autopilot second-user validation, then stop.
    verify_commands:
      - "test -f README.md"
      - "grep -q Autopilot README.md"
YAML

# 5. First verified task (real provider, real commit; expect exit 0)
.venv/bin/autopilot run --tasks "$AUTOPILOT_HOME/tasks.yaml" \
  --state-dir "$AUTOPILOT_HOME"
echo "run_exit=$?"                 # expect: run_exit=0
git -C "$AUTOPILOT_HOME/demo-repo" log --oneline -2
# expect a commit authored by Autopilot or the harness touching README.md

# 6. Operator checks (terminal-only; no web server/account required)
.venv/bin/autopilot health --state-dir "$AUTOPILOT_HOME" --json
.venv/bin/autopilot tui --state-dir "$AUTOPILOT_HOME" --export-snapshot \
  --view status
bin/autopilot-watchdog.sh --check --state-dir "$AUTOPILOT_HOME" \
  --log-file "$AUTOPILOT_HOME/logs/watchdog.log"
echo "watchdog_exit=$?"            # expect: watchdog_exit=0

# 7. Optional: clean up the project venv; user data stays under $AUTOPILOT_HOME
./src/uninstall.sh --dry-run
```

Report back to the owner (copy-paste template):

```text
Second-user validation
Date/UTC:
Machine/OS/container:
python3 --version:
Branch/commit tested:
Provider/model (no keys!):
Step 2 install/gate: exit __ (gate: ALL GREEN yes/no)
Step 5 run: exit __; task state __; commit hash __ (or blocker: __)
Step 6 health status __; TUI snapshot rendered __; watchdog exit __
Blockers (actionable, with exact command/error): __
```

Acceptance by the owner: mark the final DoD checkbox in this file only after
the second user reports either (a) exit 0 with a first verified commit hash, or
(b) an explicit actionable blocker that the owner fixes and re-runs. The
private `v0.2` tag is cut by owner direction; keep any future public release
pending this report.

## Verdict

**v0.2 released as private tag `v0.2` (R15 polish + R17 final bughunt CLEAN);
public release pending second-user validation.**
All 11 technical DoD items are verified with fresh evidence (359 tests,
`GATE: ALL GREEN` on all 15 steps, py_compile/bash -n clean, TUI screenshots
rendered for all views/help/banner/empty/error states). Bug-hunt series
R10–R17 is **CLEAN** with zero known open bugs. The only open DoD item is the
independent second-user fresh-machine validation with their own provider key —
the **sole human-required gate** before any public release.
