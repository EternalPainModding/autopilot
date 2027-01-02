<!-- SPDX-License-Identifier: Apache-2.0 -->
# Autopilot release status

> **Internal engineering document.** This is not a user-facing guide. For users see
> [README.md](../README.md), [docs/PRODUCT_QUICKSTART.md](../docs/PRODUCT_QUICKSTART.md),
> and [docs/PRODUCT_OPERATIONS.md](../docs/PRODUCT_OPERATIONS.md).

Status date: 2027-01-01 (v0.2.1 review-fix release)
Branch: `main`
Version: **0.2.1** (`pyproject.toml`, `src/autopilot/__init__.py`,
`src/CHANGELOG.md`)

## Current verdict

**Release candidate — fixes from three independent adversarial reviews are
implemented and covered by tests, but the product is not yet validated by an
independent second user and several limitations remain.** This page replaces
the earlier overconfident "clean" verdict, which overstated the validated
surface.

v0.2.1 addresses the P0/P1/P2/P3 findings:

- **Git safety:** protected baseline branches (`main`/`master`) are refused
  unless `AUTOPILOT_ALLOW_PROTECTED_BRANCH=1`; `task.branch` is checked
  out/created before work; commits stage only task-owned paths (never blind
  `git add -A`), leave pre-existing dirty/untracked files alone, and exclude
  the state directory; the actual branch is verified before commit and push.
- **Verify fail-closed:** `verify: true` with empty `verify_commands` is a
  hard failure unless explicitly disabled (`verify: false` or
  `AUTOPILOT_REQUIRE_VERIFY=0`). Verify failures with zero retries report
  `verify_failed` with command/output, not `blocked`/`retries_exhausted`.
- **Provider/BYOK honesty:** OpenCode owns provider endpoint/auth
  configuration; Autopilot's provider registry is metadata/status and passes
  only the model id plus a minimal allowlisted environment. Resolved
  `{env:NAME}` provider/profile values are not persisted into `state.json`.
- **Cost cap:** unknown pre-claim estimates are non-fatal by default;
  `AUTOPILOT_COST_CAP_REQUIRE_ESTIMATE=1` opts into fail-closed blocking. The
  cap is enforced on reported cost; spend already over the cap is enforced
  pre-claim, so a cost-blocked task is not re-claimed for another paid
  attempt.
- **First run:** installer runs an `opencode` preflight; `install.sh --dry-run`
  works without PyYAML or `.venv`; docs standardize on `.venv/bin/autopilot`
  and `autopilot run`; missing harness binary is exit `2`; `autopilot run`
  without a tasks file is exit `2`; `--version` exists; CI has a
  clean-container quickstart job.
- **Recovery/controls:** `autopilot retry` requeues blocked/failed tasks;
  `autopilot stop` atomically marks queued tasks stopped; missing `{env:NAME}`
  placeholders are exit `2`; push failure is a non-success outcome (exit `1`);
  STOP is documented and surfaced as cooperative.
- **Docs/hygiene:** README EN/DE updated (audience, OpenCode/Aider/OpenHands
  relation, full-loop demo GIF, limitations, exit codes, cooperative STOP,
  real clone URL); 7 unreferenced images removed; `.gitignore`,
  `CONTRIBUTING.md`, `SECURITY.md` added; internal docs labeled; PRODUCT_PLAN
  corrected (no pre-push gate, no `prime-agent` adapter, OpenCode runtime
  requirement).

## Known limitations

- **Harness support:** OpenCode is the only real harness; `stub` is for
  tests/demos. No `prime-agent` or other third-party adapter is shipped or
  validated. The adapter interface is documented but not yet community-tested.
- **No pre-push gate:** verification runs before commit only. Push requires
  `AUTOPILOT_ALLOW_PUSH=1`, never force-pushes, and a failed push exits `1`.
- **Cost cap coverage:** enforced on harness-reported cost. If the harness
  reports no cost, the cap cannot be enforced for that run (recorded as
  `unknown`). OpenCode has no reliable pre-run estimate, so unknown estimates
  are allowed unless `AUTOPILOT_COST_CAP_REQUIRE_ESTIMATE=1`.
- **STOP is cooperative:** the active task runs to completion and can commit;
  queued tasks are stopped atomically. There is no forced abort of an
  in-flight agent.
- **Provider configuration:** endpoints/keys are configured in OpenCode itself;
  Autopilot's registry does not proxy provider requests or validate provider
  connectivity.
- **Verification quality:** verify commands are user-defined and may be
  incomplete; Autopilot does not sandbox untrusted repositories or agent
  output and does not replace human review.
- **Operator UI:** the TUI is a read-only projection plus policy-mediated
  controls (STOP, cost brake, restart stalled); there is no web UI and no task
  editing from the TUI.
- **Platform support:** Linux/WSL2/containers are primary; Windows/macOS are
  limited and not part of the validated path.

## Unvalidated paths

- Real OpenCode run against a real provider endpoint/API key (CI and the test
  suite use the deterministic `stub` harness and a fake OpenCode binary).
- Independent second-user clean-machine validation (the only human-required
  open Definition-of-Done item; see plan section 15).
- Long-running endless mode against real repositories/providers.
- systemd user units on a real booted systemd host (isolated render/install is
  tested; systemctl enable/boot behavior is not).
- Pushing to a real remote with real credentials (push success is tested only
  with local bare/failing remotes).
- Windows native and macOS paths.

## Validation evidence (local/CI)

- Unit/integration suite: `PYTHONPATH=src .venv/bin/python -m unittest discover -s src/tests`
  (593 tests, OK, zero skips with `.venv`; system Python without Textual skips
  the optional Textual tests, 23 skips).
- Release gate: `bin/autopilot-check` -> `GATE: ALL GREEN` (15 steps:
  `import`, `lockfile`, `supervision-config`, `unit`, `cli-help`, `cli-dryrun`,
  `cli-run`, `state-assert`, `watchdog-check`, `health-endpoint`, `check-list`,
  `check-only`, `console-bin`, `tui-snap`, `install-dryrun`).
- CI `.github/workflows/ci.yml`: gate job plus clean-container quickstart job
  following the documented flow verbatim.
- Clean-environment procedure: `src/CLEAN_ENV_VERIFICATION.md` (internal).
- Release-gate coverage of secrets/git/verify/cost/recovery semantics is
  extended in `src/tests/test_release_v021.py`.

## Definition of Done status (plan section 15)

| DoD item | Status | Notes |
|----------|--------|-------|
| Fresh Linux environment with documented prerequisites | partially verified | Isolated checkout + fresh venv verified; OpenCode itself is not installed in CI (fake binary/stub used). |
| User-supplied provider key; no secrets in repo/state/logs | verified | Env-only config, allowlisted child env, state masking tests. |
| Clone/install/config using generic steps and `$AUTOPILOT_HOME` | verified | README/quickstart commands tested; `install.sh --dry-run` works without PyYAML. |
| Minimal `tasks.yaml` v2 and first run | verified (stub) | Stub fixture runs and commits in tests; real OpenCode/provider run unvalidated. |
| Queue/supervisor/harness/verify/commit path | verified (stub/fake) | Git safety, fail-closed verify, commit/push policy tested. |
| Coherent ledger/state, TUI parity, STOP/cost/endless | verified | Existing suites + v0.2.1 tests. |
| Watchdog supervision and recovery | partially verified | Unit/E2E isolated tests; real systemd boot unvalidated. |
| No personal paths/names/secrets; guards/CI | verified | Guard tests and banned-pattern scans. |
| License/provenance, pinned deps, local=CI gate | verified | Apache-2.0, SPDX, hashed lockfile, gate. |
| Recovery runbook covers failure modes | verified (documented) | Includes `autopilot retry`, config-error exit 2, push failure exit 1. |
| Fully terminal, no web/GUI/account | verified | Headless runner + read-only TUI. |
| Independent second-user fresh-machine validation | **OPEN** | Not yet performed; public release remains gated on it. |

## Repository / tag note

Version 0.2.1 is prepared on `main` of the public repository (tags `v0.2` and
`v0.2.1` exist). No public release announcement should happen until an
independent second user completes the documented quickstart with their own
OpenCode/provider setup and reports either a first verified commit or an
actionable blocker.
