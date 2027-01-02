<!-- SPDX-License-Identifier: Apache-2.0 -->

> **Internal engineering document.** Not a user-facing guide; see README.md and docs/PRODUCT_*.md.
# R1 Scaffold Notes — Assumptions & Ambiguity Resolutions

Historical engineering notes for the v0.2 rewrite rounds. Each round records
the state and assumptions at the time it was written (including test counts and
then-current repository visibility such as "private repository"); do not treat
those statements as current documentation. Current release status lives in
`src/RELEASE_READINESS.md` and `src/CHANGELOG.md`.

Scope: clean-room skeleton under `src/` per `docs/PRODUCT_PLAN.md` (sections
3, 4, 5, 6, 12, 13, 15). No legacy modules are imported.

## Packaging & license

- **License**: Apache-2.0 full text in `LICENSE`; every new source file carries
  `# SPDX-License-Identifier: Apache-2.0` per plan section 13.
- **Version**: `2.0.0.dev0` follows the plan's v2.0.0 release trajectory; WS-11
  names the final version at cut time.
- **Pinned dependencies**: exactly `pyyaml==6.0.4` and `textual==8.2.8` in
  `pyproject.toml` (plan section 4/12 recommends Textual 8.2.8). Build backend
  is `setuptools>=68` with src-layout discovery (`src/autopilot`).
- **Textual is lazy-imported** in `autopilot.tui.app`. The package and test
  suite import cleanly in headless/CI environments where `textual` is not
  installed; `autopilot tui` exits with code 2 (configuration error) and a
  clear message if Textual is missing.

## Architecture boundaries (plan section 5)

- **Core** (`core/queue.py`, `state.py`, `ledger.py`, `policy.py`, `models.py`,
  `errors.py`) is stdlib-only. YAML parsing lives in the CLI config layer;
  `Queue.from_registry()` accepts an already-parsed mapping.
- **Providers/harness** may import `autopilot.core.models` and
  `autopilot.core.errors` only — never queue internals.
- **TUI** imports only `autopilot.core.state`, `autopilot.core.ledger`, and
  its own `tui` modules. It reads state via `StateStore.read_state()` so a
  corrupt state file is never quarantined/mutated by the read-only view.
- **Supervision** imports core state/policy helpers only; no provider/harness
  implementations.
- Import rules are enforced by AST-scanning contract tests in
  `src/tests/test_import_boundaries.py`.
- `src/sitecustomize.py` is a narrow import shim so `PYTHONPATH=src` resolves
  `autopilot` to `src/autopilot`. It only activates when `src` is on
  `sys.path` and never imports or modifies anything outside the package. Test
  modules also prepend `src` to `sys.path` for `unittest discover` runs.

## TUI (plan section 4)

- Five numbered views: `1` Batch/Queue, `2` Live Ledger, `3` Run & Cost,
  `4` Provider Status, `5` Status. `?` opens the help overlay (not a numbered
  view); `Esc` closes help; `Tab`/`Shift-Tab` cycle; `q` quits.
- Footer hints are generated from `tui/keymap.py` so the keymap is the single
  source of truth.
- The dezent ASCII-art banner is optional and **off by default**; enable via
  `autopilot tui --banner` (future config file wiring can expose the same flag).
- Panels are read-only projections; STOP/restart controls through the policy
  engine are deferred to the TUI control round (no TUI-side shortcuts exist).

## Queue & policy semantics

- State machine transitions are explicit in `core/models.py`
  (`ALLOWED_TRANSITIONS`); invalid transitions raise `InvalidTransition`.
- `retries` counts **additional** attempts: `retries=0` means one attempt,
  `retries=1` means two. Failure with retry budget remaining goes
  `FAILED -> READY`; exhausted retries go `FAILED -> BLOCKED` with
  `last_error="retries_exhausted"`.
- Unmet dependencies keep a task `PENDING` while the dependency is still
  active/pending; a missing or failed/blocked/stopped dependency transitions it
  to `BLOCKED` with a `missing_dependency:*` / `dependency_failed:*` reason.
- Graceful STOP (current default): `honor_stop()` moves *queued* tasks
  (pending/ready) to `STOPPED`, leaves active tasks running, and claims are
  refused with `StopRequested`. Failed/blocked/verified tasks keep their state
  and `last_error`: the resume path (`restore_state`) turns every stopped task
  back into a ready one, so stopping a non-queued task would silently resurrect
  it past the retry policy (fail-fast, exhausted retries) and the explicit
  `autopilot retry` control path. Resuming a stopped task also clears the stop
  stamp from `last_error` (a pause is not an error of the task). Active-task
  interruption remains opt-in target state for a later round.
- `stop_after`: once the boundary task reaches a terminal/failed/blocked/stopped
  state, further claims raise `StopRequested`.
- Missing required commit raises `MissingCommitError` and leaves the task
  `VERIFIED` — distinct from a verification failure (`FAILED`).
- Cost cap is a hard pre-claim stop. When a cap is configured and the cost
  estimate is `None` (unknown), the claim is blocked conservatively. Ledger
  cost events use `kind="cost"` with `amount_usd` and `cost_kind` in
  `reported|estimate|unknown`; `cost_blocked` events are counted separately.
- Push policy fails closed: push requires explicit opt-in, protected branches
  (`main`, `master`) require explicit opt-in, and force-push is always refused.
- Ledger redaction recursively replaces secret-looking keys (`*secret*`,
  `*token*`, `*password*`, `*authorization*`, `api_key`, etc.) before writing.

## State & recovery

- State directory resolution: `--state-dir` > `$AUTOPILOT_HOME` >
  `$HOME/.local/state/autopilot`. `state.json`, `ledger.jsonl`, and the `STOP`
  sentinel live there.
- Corrupt/partial `state.json` is preserved as `state.json.corrupt` (or
  `.corrupt.N`) and treated as `{}`; saves are atomic via same-dir temp file +
  `os.replace`.
- Ledger reading skips malformed lines instead of failing the whole file.

## Providers, harness, supervision

- No provider is hard-coded as default; a fresh registry is empty. Provider
  config names environment variables (`api_key_env`, `headers_env`) and rejects
  inline secret fields (`api_key`, `token`, `secret`, ...).
- Model profiles require a `source` attribution; unknown keys are errors;
  `chat_template_kwargs` is rejected unless the profile is explicitly
  scoped/variant.
- `OpenCodeHarness` is an in-memory stub implementing the full adapter contract
  (`start`, `poll_events`, `status`, `cost`, `diff`, `result`, `cancel`); no
  subprocess spawning yet.
- Health statuses: `idle`, `running`, `degraded`, `stopped`; STOP always wins.
  Watchdog `fix()` never clears STOP. PID/orphan cleanup is deferred (WS-12).

## CLI

- `autopilot run` is a headless skeleton: validates registry loading and STOP,
  prints the ordered task plan, and does not execute agents in R1. Exit codes:
  `0` ok, `1` partial failure, `2` configuration error, `3` cost stop,
  `4` STOP, `5` other error.
- `autopilot tui` launches the Textual operator view.
- No root `README.md` was created (scheduled for a later round).

# R2 Core-Wiring Notes — Assumptions & Ambiguity Resolutions

Scope: real headless execution path (registry -> state/ledger -> supervisor ->
harness stub -> verify -> commit -> CLI exit codes). Legacy tree remains
untouched and is never imported.

## Registry loading (tasks.yaml v2)

- YAML parsing lives in `autopilot.cli.registry`; it validates and feeds
  stdlib-only core models in `autopilot.core.registry` (`TaskRegistry`,
  `RegistryDefaults`, `EndlessConfig`). `Queue.from_registry()` remains for R1
  callers and delegates to the same mapping normalizer.
- Task fields: `id`, `title`, `repo`, `branch`, `prompt`, `model`,
  `fallback_model` (comma-separated chain), `deps`, `verify_commands`,
  `retries`, `verify`, `commit_required`, `harness`, `stop_after`, plus
  `stall_seconds` / `lease_seconds`. `defaults` supplies shared values,
  including `stall_seconds` and `lease_seconds` (alias `lease_ttl_seconds`).
- `stop_after` is always a boundary task id, never a counter. It is validated
  against known task ids and may be set at the top level or on a task. The
  batch stops cleanly after that task (before any endless phase); remaining
  tasks are not started.
- `endless` is parsed and validated (`enabled`, `model`, `repos`,
  `max_consecutive_failures >= 1`, `sleep_seconds >= 0`); enabled requires a
  model. Endless execution itself is deferred to a later round — the R2
  supervisor is batch-only and never starts an endless phase after a
  `stop_after` boundary.
- Unknown task fields are preserved in `Task.extra` rather than rejected, so
  future v2 fields (effort, stages, ...) remain readable. Malformed known
  fields, duplicate ids, bad deps, and unknown `stop_after` ids are config
  errors (exit code 2).

## State, ledger, and recovery

- `state.json` stores a `tasks` list (TUI/health compatible) with state,
  attempts, lease owner/timestamps, last error, model used, providers
  (secret-free status), cost summary, stop reason, and status. Writes remain
  atomic (temp file + fsync + `os.replace`); `ledger.jsonl` appends are flushed
  and fsynced.
- `StateStore.load()` sanitizes malformed entries (drops invalid/duplicate
  rows, repairs invalid states/attempts, converts legacy task mappings, clears
  a stale `running` flag) and requeues expired active leases to `ready` with
  `last_error="stale_lease_recovered"`. Active rows with an expired
  `lease_expires_at`, or missing timestamps when a lease TTL is supplied, are
  stale. Fresh leases are preserved.
- Rebuild path: `StateStore.rebuild_from_ledger()` / `rebuild_state_from_ledger()`
  deterministically replay `task_transition`, `start`, `completed`,
  `verify_failed`, `stop`, and cost events into a state view. `autopilot run
  --rebuild-state` rebuilds before execution.
- Restored `done` tasks are not re-run. Restored `stopped` tasks become
  `ready` when STOP has been cleared; failed/blocked tasks stay visible until
  inspected or reset.

## Supervisor semantics

- Headless loop: claim (deps/order/retry/cost/STOP checked by queue) -> start
  harness -> verify commands -> commit policy -> ledger -> next task. State is
  saved on every meaningful transition.
- `retries` counts additional total attempts (`retries=1` = 2 claims). Verify
  failures retry per task budget and never trigger model fallback.
- Model fallback is resolved from `model` + comma-separated `fallback_model` +
  optional profile `fallback`, deduplicated in order. Fallback-eligible failures
  (quota/credit, rate limits, timeouts, unavailable capability, transient
  provider errors) advance to the next model within the same task attempt;
  auth/config failures fail fast without fallback or retry. Each harness start
  receives a task copy whose `model` is the active chain entry so adapters can
  select the model without changing the R1 contract.
- Cost cap (`AUTOPILOT_MAX_TASK_COST_USD`, default uncapped) is enforced
  pre-claim with a configurable estimate hook and conservatively blocks when
  the estimate is unknown. A post-run reported cost above the cap hard-stops
  the run (exit 3), blocks the task with `cost_cap_exceeded`, and does not
  retry. Cost events distinguish reported vs unknown.
- Commit policy: when `commit_required` is true, verified dirty workspace
  changes are staged and committed as `autopilot: <id> <title>`; a harness-made
  commit since the pre-run HEAD also satisfies the requirement. Missing commit
  raises `MissingCommitError`, leaves the task `verified` (distinct from a
  verification failure), and yields partial-failure exit code 1. Push is only
  attempted under explicit policy, never force-pushes, and skips protected
  branches by default.
- STOP is graceful: an active task completes, no new task starts, pending/
  ready/failed/blocked/verified tasks move to `stopped`, and the STOP file text
  (or `stop requested`) is written as `stop_reason` in state and a `stop`
  ledger event. STOP returns exit code 4 and overrides retries/fallback.
- `stop_after` reached records `stop_after_reached` and `stop` ledger events,
  sets state status `stopped_after_boundary`, and exits 0 when no task failed
  (1 if the boundary or earlier task failed).

## Harness and providers

- `OpenCodeHarness` keeps the R1 contract (manual `complete_stub`, `start`
  leaves it `running` by default) and adds deterministic stub options
  (`auto_complete`, exit code, cost, error kind, estimate, write_files). The
  supervisor's default factory uses `auto_complete=True`; the real OpenCode
  subprocess invocation remains a later round.
- Provider registry and model profiles load from JSON files via
  `--providers-config` / `--model-profiles` or
  `AUTOPILOT_PROVIDERS_CONFIG` / `AUTOPILOT_MODEL_PROFILES`. `{env:VAR}`
  placeholders are resolved at load time from the process environment; a
  missing variable is a config error naming the variable (never a value).
  Provider status projections and public profile dicts never include secrets.
  Model profiles require `source` attribution and support an optional
  `fallback` chain.

## CLI

- `autopilot run` now validates the registry, executes headlessly, updates
  state/ledger, and prints a summary. Flags: `--tasks`, `--state-dir`,
  `--dry-run`, `--max-tasks`, `--providers-config`, `--model-profiles`,
  `--rebuild-state`.
- Exit codes: `0` clean, `1` partial failure (failed/blocked/missing commit),
  `2` configuration error, `3` cost stop, `4` STOP, `5` other error.
  `--dry-run` validates and prints the plan without writing state/ledger.

# R3 Real Harness + Endless Phase + Stall Detection — Assumptions

Scope: real OpenCode subprocess adapter, endless-phase execution, and
CPU-activity-window stall detection. Legacy tree remains untouched and is never
imported or copied.

## Harness selection and real adapter

- `OpenCodeHarness` stays the deterministic in-memory stub so R2 tests and
  dry fixtures remain stable. `RealOpenCodeHarness` (aliases
  `OpenCodeProcessHarness`, `OpenCodeSubprocessHarness`) is the real adapter:
  it runs `opencode run --standalone -m <provider/model> <prompt>` with an argv
  list (no shell) in `cwd=<task repo>` and `start_new_session=True` so the
  agent runs in its own process group.
- `harness: stub` (also `fake`) selects the stub; `harness: opencode` (also
  `real`) selects the real adapter. `autopilot run` defaults to `opencode`
  (binary override: `AUTOPILOT_OPENCODE_BIN`) and honors per-task overrides;
  `--harness` changes the default. Direct `Supervisor` construction keeps the
  stub default for R2 compatibility, but an explicit per-task harness or
  `AUTOPILOT_OPENCODE_BIN` selects the real adapter.
- Unknown harness names are configuration errors. A missing binary fails the
  task with a clear error result rather than silently falling back to the stub.
- `{env:VAR}` placeholders in the prompt, model, binary, extra args, and
  configured child-env values are resolved from the runner process environment
  at `start()`/invoke time (not at construction or config load). Missing
  variables raise `ConfigError` naming the variable, never a value.
- Agent stdout/stderr is streamed line-by-line, redacted inside the adapter and
  again at ledger append, then recorded as `harness_event` (`event="output"`).
  Summary/error text is redacted and bounded. The supervisor emits `progress`
  ledger events with statuses `running`, `verifying`, `committing`, `done`,
  and `failed`.
- Cost/token capture is optional: JSON lines or `cost:`/`tokens:` text from the
  agent are parsed best-effort for `cost_usd` and input/output/total token
  counts. Missing cost stays `unknown` and never fails a task. The supervisor
  builds a `CostRecord` and writes token counts plus the record into the `cost`
  ledger event. Ledger redaction treats numeric token-count keys
  (`input_tokens`, `output_tokens`, `total_tokens`, `prompt_tokens`,
  `completion_tokens`) as evidence rather than secrets while still redacting
  `token`/`secret`/`api_key`-style keys.
- `cancel()` terminates the whole process group (SIGTERM, grace, then SIGKILL,
  including any stragglers after the leader exits). `diff()` uses
  `git status --porcelain`; non-git workspaces return an empty diff.

## Endless phase

- Endless runs after the batch loop only when `endless.enabled` is true and the
  batch did not hit a `stop_after` boundary or STOP/cost stop. `stop_after`
  remains a clean batch boundary before endless.
- Each round is a real queued task (`endless-0001`, ...) executed through the
  same harness -> verify -> commit -> ledger path. Repos rotate by round;
  themes rotate from `endless.themes` (strings or mappings), else repo
  `theme`, else a small generic neutral theme list. Model selection prefers
  theme/repo model overrides, then `endless.models` (if supplied in extra),
  then `endless.model`. `sleep_seconds` sleeps between rounds only.
- `endless-memory.md` in the state directory is append-only and
  human-inspectable (markdown headings per round with repo/branch/model/result,
  progress, HEAD transition, and redacted detail). Its tail is included in the
  next round's prompt.
- `snapshot_before_start` (default true) writes an atomic
  `endless-snapshot.json` containing the pre-phase state, queue tasks, and
  endless config, plus an `endless_snapshot` ledger event.
- `check_progress` (default false; can be enabled by config or by supplying
  hooks) calls `progress_hooks` / `check_progress_hooks` / `check_progress_hook`
  with a context dict. Hook results accept bool, `(bool, detail)`, or
  `{"progress": bool, "detail": ...}`; hook exceptions fail closed. Without
  hooks, progress means the round succeeded and workspace/HEAD changed.
  No-progress on a completed round counts toward the consecutive failure cap.
- `max_consecutive_failures` ends the phase immediately (never resets and
  continues) with `endless_failure`, `endless_aborted`, and
  `endless_phase_end` (`reason="max_consecutive_failures"`) ledger events.
  Successes reset the consecutive counter. Failure-cap phase end yields
  partial-failure outcome when work failed or made no progress.
- `max_rounds` (default 0 = unbounded) and CLI `--max-tasks` provide an
  explicit total-task budget; the remaining `--max-tasks` budget bounds endless
  rounds so a smoke run cannot loop forever. STOP ends the phase cleanly with
  `endless_stop_requested` / `endless_phase_end reason=stop` and exit code 4.

## Stall detection

- `stall_seconds` is an activity-window length, not a total task runtime
  limit; there is no default maximum runtime for stalled tasks. Active tasks
  may run indefinitely as long as CPU, output/events, or workspace
  fingerprints show activity across windows. Verification has its own,
  independent per-command budget (`verify_timeout_seconds`, default 3600;
  positive when set), so a small stall window never kills a legitimate slow
  verification and `stall_seconds: 0` leaves verification bounded.
  `stall_windows` (default 1) is the number of consecutive empty windows
  required to flag a stall. `stall_seconds <= 0` disables detection.
- Activity sources: process-group CPU time from `/proc` (`utime+stime` summed
  across the group), harness output/event counters, and a deterministic
  workspace fingerprint (path/size/mtime digest, skipping `.git` and caches).
- Policy names (task `stall_policy` / `stall_action`, defaults, or
  `AUTOPILOT_STALL_POLICY`): `wait`, `checkpoint_request` (aliases
  `checkpoint`/`request_checkpoint`), `stop_process_group` (default), and
  `end_run`. `AUTOPILOT_STALL_WINDOWS` sets the default window count.
- Default behavior on stall: emit `stall_detected` (window, empty-window count,
  task state, activity, harness/repo changed flags, CPU, pgid), emit
  `stall_action`, stop the process group via `cancel()`, emit
  `stall_process_group_stopped`, fail the task with `error_kind="stall"`
  (fail-fast: no retry/fallback), clear active lease/state with
  `stall_state_cleared`, and leave `state.json` with `running=false` and
  `current_task=null`. `wait` and `checkpoint_request` continue polling and
  reset the empty-window streak. `end_run` stops the group and ends the run
  with outcome `stalled` (CLI exit code 5) and `stop_reason="stall:<task>"`.

# R4 TUI Operator View — Assumptions & Ambiguity Resolutions

Scope: full terminal-first operator view (Textual app, five keypress-switchable
views, live read-only projection, policy-mediated controls, headless snapshot
export). Legacy tree remains untouched and is never imported or copied.

## Layout, views, and keymap

- Canonical four-region layout in `tui/app.py`: header (`#header`), main panel
  (`#body`), auto-fading status/mode line (`#status`), and context-sensitive
  footer hints (`#footer`). Footer text and the `?` help overlay are generated
  from `tui/keymap.py`, the single keymap source.
- Numbered views `1`-`5`: `1` Batch/Queue, `2` Live Ledger, `3` Run & Cost,
  `4` Provider Status, `5` Status. `Tab`/`Shift-Tab` cycle views, `j`/`k` and
  arrow keys move the row selection, `Enter` opens a drill-down detail panel,
  `Esc` closes help/detail, `?` toggles help, and `q` quits.
- Polling refresh checks `state.json`, `ledger.jsonl`, and `STOP` signatures
  (mtime_ns + size). Refresh never changes the current view, help/detail state,
  or selection; panels move only on explicit keypresses.
- Status feedback uses `tui/status.py` (`StatusLine`, default TTL 2.5s) and
  fades back to `ready` on the refresh tick.
- ASCII banner is **off by default**. Opt in with `autopilot tui --banner` or
  `AUTOPILOT_TUI_BANNER=1` (also honored by `--export-snapshot`). No config file
  was introduced in this round; the environment variable is the config hook.

## Projection boundary and parity

- `tui/views.py` imports only stdlib, sibling `tui` modules, and
  `autopilot.core.state` / `autopilot.core.ledger` readers. It never imports
  queue/policy/providers/harness/cli. `StateStore.read_state()` keeps corrupt
  state untouched, and `Ledger.read_all()` skips malformed lines.
- Projection includes supervisor status/running/current task, STOP sentinel +
  reason, stop_after, stall state (from `core.state.stall_status`), cost
  summary, tasks, redacted ledger events, providers, and model profiles.
  Secret-looking keys and free-form secret shapes are scrubbed via
  `core.ledger.scrub()` before rendering or summarizing.
- Provider registry rows come from `state.json` (`providers`) and fall back to
  ledger-observed providers when the registry is empty; model profiles come
  from `state.json` (`profiles`/`model_profiles`, now written by the supervisor
  as public dicts) and fall back to ledger `start`/`model_fallback` metadata.
- Parity: `cli/headless_summary.py::summarize_state_dir()` computes the
  headless summary independently from `state.json` + `ledger.jsonl`, and tests
  assert `Projection.to_summary() == summarize_state_dir(...)` after real
  headless runs, mid-state fixtures, and control actions.

## Policy-mediated controls (single path with CLI)

- The TUI never mutates state directly and never imports `core.policy`. The CLI
  injects `cli.controls.OperatorControls` into `run_tui`/`build_app`. Without
  an injected controller, control keys report "controls unavailable".
- New CLI subcommands and TUI keys share the same functions in
  `cli/controls.py`: `autopilot stop` / `s` (graceful STOP sentinel + `stopped`
  state + `stop` ledger event), `autopilot cost-brake` / `b` (STOP sentinel with
  `cost_brake:` reason + `cost_stopped` state + `cost_stop`/`stop` events), and
  `autopilot restart-stalled` / `r` (policy-gated requeue).
- `Policy.restart_stalled_allowed()` fails closed: STOP active or a cost-brake
  state refuses restart, and a restart requires a detected stall. Restart moves
  the stalled task back to `ready`, clears its lease/last_error, and records
  `task_transition` + `stall_restart` (with policy/pgid evidence). It only
  requeues the task for the normal supervisor path; verification, commit, and
  push policy still run on the next attempt. Actual spawning of a replacement
  supervisor process group remains supervision/daemon work (WS-12); the stall
  policy has already stopped the old group via the harness adapter.
- STOP remains graceful by default: the sentinel blocks new claims and active
  work completes; active-task interruption stays opt-in target state.

## CLI and tests

- `autopilot tui` launches the real Textual app; if Textual is missing,
  `build_app` raises `RuntimeError` and the CLI exits 2 with a clear message.
- `autopilot tui --export-snapshot [--view queue|ledger|cost|providers|status]`
  prints read-only snapshots from real state/ledger without requiring Textual,
  which is the documented smoke path for CI/headless environments.
- Tests: pure snapshot/keymap/banner/live-refresh tests always run. Textual
  headless (`App.run_test`) tests run when the pinned `textual==8.2.8` package
  is importable and are skipped with an explicit reason otherwise; CI with the
  pinned dependency executes the full set.

# R5 Daemon Supervision, Product Install, Alerting — Assumptions

Scope: daemon supervision wiring (WS-12), neutral watchdog, health endpoint,
alerting (WS-6), clean-room product install/uninstall, `autopilot check`, and
gate/CI extension. Legacy tree remains untouched and is never imported/copied.

## Watchdog, PID safety, and orphan cleanup

- `bin/autopilot-watchdog.sh` is the neutral entry (no vendor dependency); it
  delegates to `python3 -m autopilot.supervision.watchdog` and works with plain
  Python 3.11+ (the supervision layer is stdlib-only).
- Actions: `--check` (health report, exit 0 only when healthy), `--fix`
  (repair/restart), `--loop [SECONDS]` (supervise; optional `--interval`,
  `--iterations` for tests). Default state dir resolution matches the CLI:
  `--state-dir` > `$AUTOPILOT_HOME` > `$HOME/.local/state/autopilot`.
  Logs default to `<state_dir>/logs/watchdog.log` (`AUTOPILOT_WATCHDOG_LOG` /
  `--log-file` override).
- PID safety lives in `core/process.py`: a non-blocking `flock` on
  `supervisor.lock` prevents duplicate leaders; `supervisor.pid` is JSON with
  pid, pgid, kernel `start_ticks`, and metadata (`tasks`, `state_dir`). A
  recycled PID with different start ticks is stale; stale pid files are cleared
  and `supervisor_duplicate_refused` is recorded in the ledger when a second
  supervisor tries to run.
- `--fix` never clears STOP and never starts a stopped/cost-braked run. When
  the leader is dead it clears the stale pid file, kills any recorded
  `active_pgid` orphan group (SIGTERM grace, then SIGKILL; emits
  `orphan_process` alert + ledger event), requeues active tasks as `ready`
  (`stale_lease_recovered`), and spawns `autopilot run` in its own session.
  Restart failures (including dependency/import/config startup crashes) are
  visible via `watchdog_restart_failed` ledger events, log tails, a `crash`
  alert, and bounded retries (`AUTOPILOT_WATCHDOG_MAX_FAILURES`, default 3;
  then `restart_suppressed` until `watchdog-state.json` is cleared).
- Supervisors write `active_pgid` while a harness group is running so the
  watchdog can clean up orphaned process groups after a crash.

## Health endpoint

- `core.state.health_snapshot` is the single classification source for
  idle/running/degraded/stopped; `supervision.health` adds leader liveness
  (`stale_supervisor_pid` / `supervisor_not_running` issues) and builds the
  redacted payload: supervisor state, current task, STOP reason/flag, stall
  state, cost summary, issues, updated_at.
- `autopilot health [--state-dir] [--json]` prints the payload;
  `autopilot health --serve` binds the central supervision-config default
  (`config/supervision.json`, safe default `127.0.0.1:18765` since R7; override
  with `--host`/`--port` or `AUTOPILOT_HEALTH_HOST`/`AUTOPILOT_HEALTH_PORT`) and
  serves `GET /health` and `GET /healthz`. The TUI status view and headless
  summary both include the same health projection (parity-tested).

## Alerting (WS-6)

- `supervision/alerts.py` dedupes by `timestamp|event` in
  `<state_dir>/alerts-state.json`, rate-limits deliveries per minute
  (`AUTOPILOT_ALERT_MAX_PER_MINUTE`, default 120), and redacts message/data via
  the core ledger scrubbers before delivery.
- Default delivery is `<state_dir>/alerts.jsonl` (file/log); opt-in stdout
  (`AUTOPILOT_ALERT_STDOUT=1`), optional command hook
  (`AUTOPILOT_ALERT_COMMAND`, JSON payload on stdin), and optional webhook hook
  (`AUTOPILOT_ALERT_WEBHOOK`, JSON POST). Delivery errors are recorded in the
  alert record and `alerts-state.json` `delivery_failures` (never silent).
- Fires on `stall` (`stall_detected`), `cost_cap` (`cost_stop`), `crash`
  (watchdog restart failure/suppression/restart after crash), `phase_end`
  (`endless_phase_end` and each supervisor run end), plus `orphan_process`
  from watchdog cleanup. Ledger backfill uses the ledger event timestamp so
  supervisor-emitted and watchdog-backfilled alerts dedupe to one delivery.

## Product install and systemd units

- Clean-room scripts live at `src/install.sh` and `src/uninstall.sh` (the
  legacy root scripts are untouched). `src/install.sh` creates/uses `.venv`,
  runs `pip install -e .`, creates `$AUTOPILOT_HOME/logs`, optionally renders
  systemd user units (`--with-systemd`) from `src/packaging/systemd/*.in` into
  the user unit dir (never hand-copied legacy units), and runs its own
  post-install check (`autopilot --help` + one `run --dry-run` against the
  sample fixture). `--dry-run` prints planned actions and still verifies the
  CLI without installing or creating directories.
- `src/uninstall.sh` removes only the three generated unit files and the
  project venv (with dangerous-target checks); it never touches state, ledger,
  logs, STOP, tasks, user repositories, or secrets.
- CI (`.github/workflows/ci.yml`) now creates `.venv`, installs
  editable, and runs `bin/autopilot-check`, matching the user path.

## Shared gate (`autopilot check`)

- `src/autopilot/cli/check.py` owns the gate steps; `bin/autopilot-check` is a
  thin shell entry that delegates to `.venv/bin/autopilot check --root ...`
  when the venv product is installed, otherwise falls back to
  `python3 -m autopilot.cli.main check`. `autopilot check --list` and
  `--only <step[,step]>` avoid recursive gate runs inside the gate itself.
- Steps: import, unit, cli-help, cli-dryrun, cli-run (expects exit 1 on the
  sample fixture), state-assert, watchdog-check (fixture state dir), health
  endpoint loopback smoke, check-list/check-only, console-bin, tui-snap, and
  install-dryrun. With `.venv` present all steps pass and print
  `GATE: ALL GREEN`.
- E2E supervision tests (`test_supervision_e2e.py`) drive real headless
  subprocess runs with the stub harness: live STOP ends gracefully (exit 4),
  live cost-brake blocks the next task (exit 3, `cost_stop` + `cost_cap`
  alert), live stall requeues via CLI/TUI `restart-stalled`, watchdog
  `--check`/`--fix` detects a killed run and restarts a fresh leader with
  ledger events + crash alert, and duplicate leaders are refused.

# R6 Release-Readiness: Docs, CHANGELOG, Lockfile, Clean-Env — Assumptions

Scope: product README + docs, finalized draft CHANGELOG/version decision,
release-readiness verdict, hashed dependency lockfile + gate scan, clean-env
install/uninstall/watchdog verification. Legacy tree remains untouched except
the intentional root `README.md` replacement (item 1).

## Documentation layout

- Root `README.md` carries the product frontpage (what it is, minimal quickstart,
  core features, documentation links, lineage note, placeholders only).
- Product docs live under `docs/`: `docs/PRODUCT_QUICKSTART.md`,
  `docs/PRODUCT_OPERATIONS.md`, `docs/PRODUCT_PLAN.md`, and
  `docs/PRODUCT_ROADMAP.md` (quickstart, operations, supervision/alerting,
  config, recovery, backup/upgrade/uninstall, plan, roadmap). All product docs
  carry SPDX headers and use placeholders (`<your-repo>`, `$AUTOPILOT_HOME`,
  `provider-a/model-a`).
- Product release artifacts live under `src/`: `src/CHANGELOG.md`,
  `src/RELEASE_READINESS.md`, `src/CLEAN_ENV_VERIFICATION.md`,
  `src/THIRD_PARTY_NOTICES.md`, `src/requirements.lock`.

## Version, CHANGELOG, and tag policy

- Version decision at R6: `2.0.0`; later finalized to `0.2.0` (package
  metadata and `autopilot.__version__`) for release `v0.2`.
- `src/CHANGELOG.md` is finalized as `[0.2.0] — 2027-01-01`. Release tag `v0.2`
  is cut in the private repository; public release remains pending second-user
  validation (WS-11).
- `src/RELEASE_READINESS.md` checks every plan section 15 DoD item with
  evidence. The independent second-user clean-machine validation is explicitly
  left open (`- [ ]`), as it cannot be self-certified by the author.

## Lockfile and gate

- `src/requirements.lock` is pip-tools compatible (`name==version` +
  `--hash=sha256:...` continuations) for `pyyaml==6.0.4`, `textual==8.2.8`,
  and all 8 transitives (rich, markdown-it-py, mdit-py-plugins, linkify-it-py,
  mdurl, Pygments, platformdirs, typing-extensions). PyYAML includes all
  published artifact hashes (75 files) so Python 3.11-3.14 and platforms
  resolve from the pinned set; pure-Python packages include wheel + sdist
  hashes. No runtime dependency was added.
- `src/install.sh` and `.github/workflows/ci.yml` install with
  `pip install --require-hashes -r src/requirements.lock` then editable
  `pip install --no-deps -e .` (reproducible, pinned set). `src/install.sh
  --dry-run` reports the same plan without installing.
- New gate step `lockfile` (`autopilot check --only lockfile` /
  `bin/autopilot-check`) runs `python3 -m autopilot.cli.lockfile`: it parses
  exact pins + hashes, rejects unpinned/unhashed/duplicate entries, checks
  `pyproject.toml` direct dependencies are exact pins matching the lock,
  compares every locked version with the installed environment, and verifies
  the transitive closure from installed distribution metadata. Product-path
  detection in `cli/check.py` (`.venv` OR editable console script on `PATH`)
  was left intact; `STEP_NAMES` only grew.
- `src/THIRD_PARTY_NOTICES.md` records dependency versions, licenses, sources,
  and provenance rules; model profiles continue to require `source` attribution.

## Clean-environment verification assumptions

- `docker info` failed (no daemon) and `podman` is absent, so the documented
  container-equivalent was used: isolated fresh directory with a clean checkout
  copy (no `.git`, `.venv`, caches, egg-info), fresh `HOME`/`XDG_CONFIG_HOME`/
  `AUTOPILOT_HOME`, and a freshly created venv. `systemctl` is not present on
  this host, so `--with-systemd` rendered/installed the three unit files into an
  isolated `--unit-dir` and verified them as files; daemon-reload was skipped.
- Exact commands, exit codes, and observed outputs (install -> gate ALL GREEN ->
  first dry-run -> watchdog `--check` healthy -> SIGKILL crash -> `--fix`
  restarts new PID with ledger events + crash alert -> uninstall clean while
  preserving state) are recorded in `src/CLEAN_ENV_VERIFICATION.md` using
  placeholders instead of the scratch path.
- Tests added in `src/tests/test_release_readiness.py` cover docs/SPDX/guards,
  version/changelog/readiness, gate/lock wiring, and lockfile parser/verifier
  behavior (total suite: 200 tests, all green with `.venv`; system interpreter
  skips 8 optional Textual tests explicitly).

# R7 Final-Polish: Supervision Config, Health Port, TUI Finish, DoD Packaging

Scope: one central supervision config read by watchdog, health, alerting, and
TUI; safe non-colliding health port; TUI Status health/alert detail; DoD
evidence pointers and second-user fresh-machine runbook. Legacy tree remains
untouched (except the intentional root README replacement from R6).

## Central supervision config

- **File and format:** `config/supervision.json` (JSON, matching the product
  provider registry / model-profile config convention; keeps the supervision
  layer stdlib-only). It carries `version`, optional `spdx`, and sections
  `watchdog`, `health`, `alerts`, `tui`.
- **Resolution order:** explicit `--supervision-config` (watchdog/health/TUI) >
  `$AUTOPILOT_SUPERVISION_CONFIG` > `<state_dir>/supervision.json` >
  repository `config/supervision.json` > built-in defaults identical to the
  shipped file. Explicit/env paths must exist; parse/type/range errors and
  unresolved `{env:NAME}` placeholders are `ConfigError` (fail closed). Unknown
  keys are rejected. A few friendly aliases (`loop_interval_seconds`,
  `check_interval_seconds`, `max_failures`) are accepted and normalized.
- **Watchdog:** `WatchdogHooks` reads `interval_seconds`, `startup_wait_seconds`,
  `max_consecutive_failures`, and `log_file` (relative to the state dir).
  Precedence: explicit constructor/CLI > env (`AUTOPILOT_WATCHDOG_MAX_FAILURES`,
  `AUTOPILOT_WATCHDOG_LOG`) > config > defaults. `--loop` without an argument
  uses `watchdog.interval_seconds`; `src/install.sh` renders the systemd timer
  `OnUnitActiveSec` from the same config value.
- **Health:** `health.host` + `health.port` are the default bind for
  `autopilot health --serve` / `serve_health` and shown in the TUI Status view.
  Precedence: `--host`/`--port` > `AUTOPILOT_HEALTH_HOST`/`AUTOPILOT_HEALTH_PORT`
  > config > safe default.
- **Alerting:** `alerts` carries `dedupe_window_seconds` (seen `timestamp|event`
  keys expire outside the window; default 300), `max_per_minute`, `stdout`,
  `log_file`, `webhook`, `command`, and hook timeouts. Hooks support
  `{env:NAME}` placeholders. Explicit constructor args > env
  (`AUTOPILOT_ALERT_*`) > config > defaults.
- **TUI:** reads the same JSON directly through `tui/config.py` (stdlib-only to
  preserve the TUI read-only/import boundary; it never imports supervision).
  `tui.banner` is the default banner setting when neither `--banner` nor
  `AUTOPILOT_TUI_BANNER` is set; explicit `0` in the env disables it. The Status
  view shows the configured health endpoint, alert dedupe window, destinations
  (file/stdout/webhook/command flags — never raw hook URLs/commands), alert
  counts, last alert, and delivery failures from `alerts.jsonl` /
  `alerts-state.json`.
- **Gate:** new step `supervision-config` runs
  `python3 -m autopilot.supervision.config --validate --root <repo>`, validates
  the shipped file, and prints `supervision config ok: ...`. `STEP_NAMES` grew
  from 14 to 15; product-path detection (venv OR editable-on-PATH) is unchanged.

## Health port fix

- Default moved off the legacy R5 proxy/dev port (collision risk) to
  `127.0.0.1:18765`, defined in `config/supervision.json` and
  `supervision.config.DEFAULT_HEALTH_PORT` (registered range, below the Linux
  ephemeral range, outside common dev/proxy ports). It remains fully
  configurable via config, `--port`/`--host`, and env. Docs, README, NOTES,
  tests, and clean-env references were updated; legacy docs remain untouched.
- `create_health_server` keeps its ephemeral port `0` default for internal
  smoke/tests; `serve_health` resolves the configured bind when called without
  explicit host/port.

## TUI finish

- Status view (View 5) now includes health live/detail/endpoint plus alert
  dedupe window, destination flags, totals/delivered/duplicates/rate-limited/
  failures, and last alert timestamp/event. Status drill-down (Enter) includes
  `health`, `alerts`, and `supervision` blocks (redacted; hook URLs/commands
  are represented only as configured booleans). Four-region layout and keymap
  (1–5, Tab/Shift-Tab, `?`, `Esc`, `q`, j/k/arrows, Enter, s/b/r) remain
  consistent with plan section 4; ASCII banner remains off by default.
- Snapshot/status tests updated in `test_supervision_config.py`; existing TUI
  snapshot, parity, and Textual tests stay green.

## DoD packaging

- `src/RELEASE_READINESS.md` now gives explicit evidence pointers (files,
  tests, gate steps, commands) for every section 15 item, and marks the
  independent second-user fresh-machine validation as the **only**
  human-required open item with an exact copy-paste runbook (own provider key,
  install, provider/profile config, minimal `tasks.yaml`, first verified
  commit, health/TUI/watchdog/gate checks, report template).
- `src/CLEAN_ENV_VERIFICATION.md`, README, quickstart/operations docs, and
  CHANGELOG updated for the 15-step gate, safe health port, and supervision
  config. Release status is tracked in `src/RELEASE_READINESS.md`.

# R8 TUI Visual Design Polish — Autopilot Branding, Art, Format

Scope: visual/UX polish of the Textual operator view only. Views, keymap,
policy-mediated controls, projection/state loading, and headless behavior are
unchanged. Legacy tree remains untouched; no new dependencies were added.

## Palette and theme

- `tui/theme.py` is the single source of truth for the authoritative
  Autopilot palette: app background `#202326`, panel/surface `#303438`,
  borders `#3b4044`, cream text `#e9e7de`, warm-grey secondary `#a3a49b` /
  `#bdbcb2`, amber brand accent `#d6a055` / `#c58a3a`, patina teal
  `#8ab8b8` / deep `#174b50`, sage success `#a9b287`, amber warning `#d6a055`,
  terracotta error `#d29a86`.
- The Textual app registers an `autopilot` `Theme` and exposes the palette
  as `$autopilot-*` CSS variables (not scattered ANSI constants). Semantic state
  colors are centralized in `STATE_COLORS` / `state_color()` /
  `status_color()`: done/healthy = sage, running/info = teal, warning/stalled =
  amber, failed/stopped = terracotta, selection/active = amber, dim/secondary =
  warm grey.
- `tui/render.py` builds Textual `Content` renderables (tables/grids aligned
  with `Content.pad_*`, not manual string padding) for the Textual app;
  `tui/views.py` remains the dependency-free plain-text projection used by
  headless snapshots and CLI export. Rich is not imported directly because the
  import-boundary contract allows only `textual` as the TUI third-party layer.

## Art, panels, footer, formatting

- `BANNER` is now an orbit mark + block-letter `AUTOPILOT` wordmark (R9 removed
  the former brand subline), rendered with amber accents via `BANNER_MARKUP`.
  It remains off by default and toggleable via `--banner`,
  `AUTOPILOT_TUI_BANNER`, or `supervision.json` `tui.banner`.
- Panels use surface background, rounded `#3b4044` borders, uniform padding and
  outer margins; the active body panel carries an amber left accent. View
  titles use teal bold with an amber diamond; section headers are teal.
- Footer is its own surface bar with two rows: numbered view tabs with the
  active view as an amber chip (no `*`-only marker in the Textual UI) and a
  compact context/control/global hint row. The plain `footer_hints()` remains
  available for headless snapshots.
- Views use consistent 0/1-line rhythm, grouped sections (queue meta, ledger
  header, cost summary/per-task, provider/profile table, status runtime/stall/
  alerts/context), aligned Rich-style Content tables and key-value grids.
- Status line and header context use semantic colors; `STOP=active` and
  active stop reasons use terracotta, warnings amber, healthy/running states
  sage/teal.

## Verification assumptions

- `NO_COLOR` in the host environment makes Textual's built-in monochrome
  filter grayscale all colors (including SVG screenshots). Screenshots were
  rendered with `NO_COLOR` unset to show the true autopilot palette; normal app
  behavior still honors `NO_COLOR`.
- Snapshot/parity tests were updated to compare the plain-text projection
  accessors (`plain_header_text`, `plain_body_text`, `plain_footer_text`) and
  to assert the new theme/CSS variables, palette constants, art markup, and
  active footer chip.
- R8 test suite: 215 tests, all green with `.venv` (Textual 8.2.8). Gate:
  `bin/autopilot-check` → `GATE: ALL GREEN` (15 steps).

# R9 Branding Fix — Autopilot is standalone

Scope: remove all legacy project-brand references from the product surface
(`src/`, `README.md`, `docs/PRODUCT_*`). Autopilot is a generic, self-hosted
open-source product; no personal or project branding belongs in product code
or product docs.

- `tui/views.py`: `BANNER` / `BANNER_MARKUP` now show only the amber
  `AUTOPILOT` wordmark with the orbit mark — the legacy brand subline is gone.
  The no-banner header line is also just `AUTOPILOT`.
- `tui/render.py`: header renderable uses only the amber `AUTOPILOT` mark when
  the banner is off; docstrings updated.
- `tui/theme.py`: theme renamed to `autopilot` (`AUTOPILOT_THEME_NAME`,
  `AUTOPILOT_VARIABLES`, `build_autopilot_theme()`), CSS variables exposed as
  `$autopilot-*`; palette values are unchanged (Charcoal `#202326`, Cream
  `#e9e7de`, Amber `#d6a055`, Teal `#8ab8b8`, Sage `#a9b287`, Terracotta
  `#d29a86`).
- `tui/app.py`, `tui/__init__.py`, tests: identifiers/CSS variables/snapshots
  updated; guard tests keep the legacy brand pattern as a regression check.
- Docs (`README.md`, `docs/PRODUCT_*`, `src/RELEASE_READINESS.md`) already
  contained no legacy brand references; verified and left unchanged.
- R9 screenshots re-rendered (5 views + help + banner-on) in the scratch
  output directory (`ap-shots-r9/`).

# R15 UX-Polish Runde 4/4 — Final Polish & DoD Check

Scope: final consistency pass across the TUI plus full Definition-of-Done
verification and release-readiness refresh. Legacy tree untouched; no new
dependencies; all changes under `src/` (plus the required release-readiness
document update).

## Final UI consistency

- `tui/views.py` and `tui/render.py` now share the same title format
  (`◆ [n] Label`), blank-line rhythm after titles, section markers (`──` in
  Status for both plain and Textual), and key-value grid colon alignment.
  Cost tables have the same blank line before the table in both renderers.
- Semantic colors are centralized in `tui/theme.py`: `state_color` /
  `status_color` map states to sage success, teal info, amber warning, and
  terracotta error; new `event_color(kind, event)` applies the same semantics
  to ledger event kinds. Status-line flashes use the same mapping (ready/info,
  success flashes sage, warnings amber, failures/STOP terracotta).
- Typography: view titles teal bold with amber diamond; help/status/cost
  section headers teal bold; labels dim; values semantic. Profile rows in the
  Provider view no longer use the amber accent for model names.
- Empty states remain friendly in every view; empty detail drill-downs now show
  the shared `EMPTY_DETAIL_TEXT` instead of raw `[]`/zero cost JSON. `STATUS`
  keeps its full metrics with an explicit idle explanation.
- Error states: corrupt or non-object `state.json` is detected read-only (file
  never mutated) and surfaced as an actionable message (`repair the file or
  rebuild from the ledger with 'autopilot run --rebuild-state'`) in the header
  token `state=unreadable`, the Queue empty state, and the Status view
  `state_error` row. `AutopilotApp.snapshot_text()` now passes the header,
  body, and footer widths and the terminal height so plain snapshots match
  the responsive widget rendering, including display-cell measurement and
  short-terminal chrome retention. Failure summaries now also cover `retries_exhausted`,
  missing/dependency failures, and auth/config errors. Control exceptions show
  `failed: ... — inspect Status view`.

## Banner check

- Banner-ON renders only the amber AUTOPILOT orbit mark/wordmark; legacy brand
  guards remain in tests. Banner-OFF (default) is clean with just the
  `AUTOPILOT` header wordmark. On narrow/short terminals the banner art is
  replaced by the compact `AUTOPILOT` wordmark instead of overflowing.

## Help overlay

- `Keymap.help_sections()` is the single structured help source for both
  `KEYMAP.help_lines()` (plain/snapshot) and `_help_renderable()` (Textual):
  context keys first, then Views, Navigation, Controls, Global; current-view
  and applicable keys marked `*`; every key from the keymap is listed.

## Verification

- New `src/tests/test_tui_ux_r15.py` (12 tests) covers view consistency,
  semantic colors, banner behavior (on/off/small), empty states, corrupt-state
  error handling, failure summaries, and help completeness.
- Full suite: 308 tests, `OK` (`.venv`, pinned Textual, zero failures/errors/
  skips). `bin/autopilot-check` -> `GATE: ALL GREEN` (15 steps).
- `src/RELEASE_READINESS.md` updated with the R15 workstream, fresh evidence,
  the DoD verification table, and verdict: READY as a v0.2 release draft; the
  only open DoD item remains independent second-user validation (current
  release status is tracked in `src/RELEASE_READINESS.md`).

# R16 Bughunt Runde 3/4 — Frische Augen, Regression, unauditierte Flächen

Scope: second fresh-eyes pass after R10/R11 fixes and R12–R15 UX changes.
Only `src/` touched; legacy tree untouched; no new dependencies; all fixes have
reproducing tests in `src/tests/test_bughunt_r16.py`.

## Fixed findings

- **Ledger redaction was bypassed for free-form text** (`core/ledger.py`):
  `Ledger.append` used key-only `redact()`, so agent output/prompts/messages
  containing `sk-`, GitHub, AWS, Slack, Google, JWT, private-key blocks, URL
  credentials, or `API_KEY=...` strings were persisted verbatim; hyphen/camel
  keys (`api-key`, `privateKey`, `x-api-key`) were not redacted. `append` now
  runs recursive `scrub(limit=0)` and both core/harness text patterns cover the
  extended secret shapes (including URL userinfo while preserving the scheme).
- **Malformed `{env:...}` placeholders were silently kept** (`providers/
  placeholders.py`, `supervision/config.py`, `harness/opencode.py`): `{env:}`,
  `{env:123}`, and unclosed placeholders now raise `ConfigError`; whitespace
  environment values are treated as missing consistently.
- **Supervision config rejected TUI accessibility keys** (`supervision/
  config.py`): `tui.high_contrast` and `tui.ascii` were read by `tui/config.py`
  but rejected as unknown keys by the shared schema, breaking watchdog/health/
  TUI launch. Added fields + parsing; health hosts are now validated (no
  whitespace/control/URL/path) in config, env/CLI resolution.
- **Health bind/error and corrupt-state handling** (`supervision/health.py`):
  occupied port raised raw `OSError`/traceback; now `ConfigError` with clean
  CLI exit 2. Corrupt/non-object `state.json` is reported as `degraded` with
  `state_unreadable`. Unsupported methods return JSON 405, query strings work,
  client disconnects are contained, and concurrent GETs are covered.
- **Alert delivery edge cases** (`supervision/alerts.py`): rate-limit window
  now expires at exactly 60s (`<` boundary), malformed `ts` falls back to now
  instead of bypassing rate limiting, unparseable dedupe keys are pruned, and
  read-modify-write/delivery is serialized with an flock so parallel emitters
  dedupe atomically. File delivery failures stay visible in state.
- **State recovery crashes and evidence loss** (`core/state.py`, `core/
  queue.py`, `core/registry.py`, `supervisor/runner.py`): `Infinity`/NaN
  attempts/leases no longer crash load/rebuild/restore; partial state without
  `tasks` clears `running`; `rebuild_from_ledger` quarantines corrupt
  `state.json` before replacing it; non-finite endless `sleep_seconds` and
  invalid stall policies fail at config load; wait/checkpoint stall projections
  resolve after a later lifecycle event (previously stayed `detected` forever
  and could requeue a completed task); `restart-stalled` refuses done/ready/
  pending tasks.
- **CLI/control edge cases** (`cli/main.py`, `cli/controls.py`, `cli/check.py`):
  negative `--max-tasks` is a config error; state-dir path being a file returns
  clean exit 5 without traceback; `stop`/`cost-brake` quarantine corrupt state
  and record `state_recovered`; empty `--only ","` and missing `--root` are
  config errors; gate step execution catches missing binaries.
- **Watchdog concurrency/config** (`supervision/watchdog.py`): parallel
  `--fix` runs are serialized with a non-blocking `watchdog.lock` and return a
  busy no-op instead of spawning a second supervisor/false crash; bad
  supervision config and negative `--iterations` exit 2 cleanly; `--fix` stays
  no-op while a live supervisor PID exists.
- **Install/uninstall safety** (`install.sh`, `uninstall.sh`): installer
  refuses non-venv/non-empty target directories and venvs without working pip;
  uninstaller refuses `/`, top-level dirs, `$HOME`, `$ROOT`, and any ancestor
  of `$ROOT`/`$HOME`. Existing venv + existing state dir are preserved and
  tested.
- **Provider/profile config** (`providers/profiles.py`, `providers/registry.py`):
  non-boolean `scoped`, non-string `source`/`notes`, root-level and hyphen/camel
  inline secret fields are rejected.
- **Regression checks**: STOP during verify finishes the active task then stops
  with exit 4; wait-stall completion clears the stall projection end to end;
  existing R10/R11/R12–R15 suites remain green.

## Remaining findings (next round)

1. `src/autopilot/supervisor/commit.py:55-67` — `_git()` has no timeout.
   Repro: repo with a pre-commit hook or credential prompt that blocks; run a
   task with `commit_required: true` (or enable push). Impact: supervisor hangs
   outside the stall detector's harness window; watchdog sees a live leader and
   does not restart.
2. `src/autopilot/tui/config.py:85-101` — TUI config loader is fail-open and
   reports a corrupt config file path as its `source` while using defaults.
   Repro: write `{bad` to `<state_dir>/supervision.json`; call
   `load_projection()` (direct/library path). Impact: operator view silently
   shows default health/alert settings instead of an error (CLI `tui` catches
   this earlier via `load_supervision_config`, but direct projections differ).
3. `src/autopilot/core/process.py:191-207` — `write_pid_file()` uses a fixed
   `<pid>.tmp` sibling name. Repro: concurrent `write_pid_file()` calls for the
   same path (e.g. tooling/helpers, not just leader-locked supervisors). Impact:
   temp-file clobber/`FileNotFoundError` or torn pid metadata under races.
4. `src/autopilot/cli/check.py:203-211` — `state-assert` assumes `cli-run`
   populated the temporary `tmp/run` directory. Repro:
   `autopilot check --only state-assert`. Impact: the step always fails in
   isolation even though it is listed as an individual `--only` step.
5. `src/autopilot/supervision/health.py:100-160` — `health_payload()` reads and
   parses the whole `ledger.jsonl` on every HTTP request. Repro: large ledger
   plus concurrent `/health` probes. Impact: per-request CPU/IO grows with
   ledger size; local endpoint can become slow under load.
6. `src/autopilot/supervisor/runner.py:290-308` and
   `src/autopilot/cli/controls.py:43-70` — supervisor `_save()` and control
   state writes are not serialized (atomic replace per write, but last writer
   wins). Repro: race `stop`/`cost-brake` against a mid-task supervisor save;
   inspect `state.json` before the next supervisor loop tick (or crash in that
   window). Impact: transient/lost `stop_reason`/status observability; the STOP
   sentinel itself is never lost and the next loop reasserts stopped state.
7. `src/autopilot/supervision/alerts.py:562-566` — ledger backfill for an
   alert-worthy event with no/malformed `ts` uses the current time as the
   dedupe timestamp. Repro: hand-written/migrated ledger event
   `{"kind":"stall_detected"}` (no `ts`), call `emit_alerts_from_ledger()`
   twice. Impact: same legacy incident can alert again on each backfill.
8. `src/autopilot/providers/registry.py:173-260` — provider entries accept
   unknown fields silently (typos such as `base-url` are ignored) and
   `base_url` is not scheme-validated. Repro: provider config with
   `"base-url": "http://127.0.0.1:1"` loads with empty `base_url`. Impact:
   misconfiguration is not reported until runtime connection failure.

## Verification

- New `src/tests/test_bughunt_r16.py` (31 tests) covers all fixed findings.
- Full suite: 339 tests, `OK` (`.venv`, zero failures/errors).
- `bin/autopilot-check` -> `GATE: ALL GREEN` (15 steps).
- R16 screenshots in the scratch output directory (`ap-shots-r16/`).

# R17 Bughunt Runde 4/4 — Final-Sweep + Fuzz + Clean-Erklärung

Scope: final bughunt pass. Fuzzed registry/YAML loading, ledger parsing,
state loading, and all JSON/YAML config loaders with adversarial inputs;
re-ran every R10–R16 regression suite; fixed all eight R16 residual findings
plus the new fuzz findings. Only `src/` touched; legacy untouched; no new
dependencies; all fixes have reproducing tests in
`src/tests/test_bughunt_r17.py`.

## Fuzz sweep (what was thrown / what held)

- **Thrown:** `None`, booleans, negative/zero/huge integers (`2**100`,
  `sys.maxsize`, 100k-digit numbers), floats (`NaN`, `±Infinity`, `1e400`),
  empty/whitespace/unicode/emoji strings, 20k–200k character lines,
  `dict`/`list`/bytes-like shapes in every task/default/endless/config field,
  100k-digit JSON integers, 2000-level nested JSON/YAML, malformed/partial
  JSONL lines, invalid UTF-8, corrupt/non-object state files, malformed
  alerts/watchdog state, unknown provider keys, and bad `base_url` schemes.
- **Held (graceful, no unhandled exceptions):** registry parsing returns
  `ConfigError` for invalid shapes/values and preserves unicode/long
  title/prompt/model strings; `Ledger.read_all()` skips malformed lines and
  huge-int/deep JSON records; `StateStore.load()/read_state()` quarantine or
  return `{}`; supervision/provider/profile JSON loaders raise `ConfigError`;
  TUI config loader fails closed (`TuiConfigError`); TUI projections and
  headless summary tolerate corrupt state/ledger/alerts files; policy/cost
  boundaries reject negatives/NaN/Infinity cleanly.

## New R17 fuzz findings (all fixed)

- **Endless null failure cap crashed with AssertionError**
  (`core/registry.py:490-498`): `endless.max_consecutive_failures: null`
  reached an `assert`; now raises `ConfigError` like other malformed fields.
- **Extreme JSON payloads crashed parsers** (`core/ledger.py:191-234`,
  `core/state.py:533-585`, `supervision/health.py:89-100`,
  `supervision/alerts.py:200-204`, `supervision/watchdog.py:178-183`,
  `tui/views.py:787-849`, `providers/config.py:31-36`,
  `providers/profiles.py:200-206`, `supervision/config.py:448-453`):
  Python's 4300-digit integer limit raises plain `ValueError` (not
  `JSONDecodeError`) and deep nesting raises `RecursionError`. All loaders now
  treat these as corrupt/invalid input (skip ledger line, quarantine state,
  `ConfigError`, or read-only fallback) instead of crashing.
- **Extreme YAML payloads crashed the registry loader**
  (`cli/registry.py:30-33`): deeply nested or huge-integer YAML raised
  `RecursionError`/`ValueError`; now converted to `ConfigError` (CLI exit 2
  without traceback).
- **TUI config loader was fail-open** (`tui/config.py:23,85-120`): corrupt,
  non-object, unreadable, or missing explicit supervision config now raises
  `TuiConfigError` instead of silently using defaults while reporting the
  broken path as source; valid partial configs still load and report the real
  source.

## R16 residual findings (all fixed)

1. `supervisor/commit.py:24,62-135` — `_git()` now has a bounded timeout
   (`GIT_TIMEOUT_S = 60s`), non-interactive stdin/`GIT_TERMINAL_PROMPT=0`,
   and kills the whole process group on timeout so hanging pre-commit hooks
   or credential prompts cannot block the supervisor. Test:
   `test_git_commit_times_out_and_kills_hanging_hook`.
2. `tui/config.py:23,85-120` — fail-closed TUI config loading (above). Test:
   `test_tui_config_corrupt_or_missing_explicit_fails_closed`.
3. `core/process.py:192-230` — `write_pid_file()` uses a unique
   `tempfile.mkstemp` sibling + `os.replace` (no fixed `.tmp` clobber).
   Test: `test_write_pid_file_concurrent_writers_are_atomic`.
4. `cli/check.py:169-224` — `state-assert` generates its `cli-run` fixture
   when selected in isolation (`--only state-assert`). Test:
   `test_gate_state_assert_runs_in_isolation`.
5. `supervision/health.py:36-40,104-132` + `core/ledger.py:214-250` —
   `health_payload()` reads a bounded ledger tail (1 MiB / 2000 events)
   instead of parsing the whole ledger per request. Test:
   `test_health_payload_uses_bounded_ledger_tail`.
6. `core/state.py:596-665`, `cli/controls.py:43-78,132-238`,
   `supervisor/runner.py:308` — state writes are serialized with an exclusive
   `state.lock`; control read-modify-write uses `StateStore.update()`; the
   supervisor save preserves active STOP control fields under the same lock.
   Test: `test_state_writes_serialize_and_preserve_stop_control`.
7. `supervision/alerts.py:244-265,391-410,562-603` — ledger backfill for
   events without a valid `ts` uses a stable content-hash `legacy:` dedupe key
   that survives the dedupe window, so repeated backfills dedupe instead of
   re-alerting with "now". Test:
   `test_legacy_ledger_backfill_without_ts_dedupes_persistently`.
8. `providers/registry.py:29-42,71-101,124-330` — provider entries (and root)
   reject unknown fields (typos like `base-url`); `base_url` must be empty or
   an `http(s)` URL with a host and no whitespace/control chars/embedded
   credentials, both from config and direct `register()`. Test:
   `test_provider_config_rejects_unknown_fields_and_bad_base_url`.

## Verification

- New `src/tests/test_bughunt_r17.py` (20 tests) covers the fuzz corpus and
  every R16 residual fix.
- Full suite: 359 tests, `OK` (`.venv`, zero failures/errors/skips).
- `bin/autopilot-check` -> `GATE: ALL GREEN` (15 steps).
- `py_compile` + `bash -n` clean.
- R17 screenshots (5 views + help + banner on/off/small + empty/error states)
  in the scratch output directory (`ap-shots-r17/`).

## Remaining findings

**None — CLEAN.** All R16 residual findings and all R17 fuzz findings are
fixed with reproducing tests; R10–R17 regression suites are green and the
shared release gate is `GATE: ALL GREEN`.
