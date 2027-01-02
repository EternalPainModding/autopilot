<!-- SPDX-License-Identifier: Apache-2.0 -->
# Changelog — Autopilot (clean-room product)

All notable changes to Autopilot. Autopilot began as a private tool (v0.1)
that proved the approach in daily use; v0.2 is the clean, self-hosted,
community-ready rewrite.

## [Unreleased]

Endless-phase resilience and commit-safety hardening on top of 0.2.1.

### Added

- **Per-attempt wall-clock task timeout with process-group kill:**
  `task_timeout_seconds` (default `0`/off) bounds one harness attempt. On
  expiry the supervisor sends `SIGTERM` to the harness's process group and
  `SIGKILL` after a short grace (2s), so orphaned children die too; the
  attempt is classified `timeout` and emits `timeout_detected`/`timeout_action`
  ledger events before the downstream `harness_failed`. Timeouts are
  fallback-eligible and retryable through the existing failure classifier and
  retry budget, unlike a silent kill; verification keeps its own
  `verify_timeout_seconds` budget. The setting is accepted on tasks, defaults,
  and endless config, resolving repo entry > endless level > defaults for
  endless rounds. An explicit `null` is the off switch at that tier in YAML
  (and in programmatic endless repo entries); a programmatic
  `Task(task_timeout_seconds=None)` continues the existing `None`-means-inherit
  convention, so pass `0` to force it off programmatically. Malformed, negative, non-finite, or boolean values fail closed as
  configuration errors (CLI exit `2`). Covered by
  `src/tests/test_task_timeout.py` (fake clock, retry/lead ledger,
  process-group children, endless precedence, config validation, CLI exit `2`).

### Fixed

- **A restored endless round could lose its wall-clock budgets, and a large
  poll interval could delay the hard task timeout.** `Queue.restore_state`
  now preserves `task_timeout_seconds` and `verify_timeout_seconds` when
  rebuilding ephemeral endless task entries (invalid/negative/non-finite
  values still fail closed), and the harness watchdog now sleeps to, never
  past, the timeout deadline even when the poll interval is large. Covered
  by regression tests in `src/tests/test_task_timeout.py` (restore snapshot
  round-trip and a 5s-poll/0.3s-budget fake-clock deadline test).
- **A spend-cap stop dropped the terminal reason on rebuild:** a run stopped
  by a spend cap (before a claim or after a harness attempt) saves
  `cost_stopped` with `stop_reason: cost_cap:<task>` but writes only
  `cost_blocked`/`cost_stop` ledger events, never a paired `stop` event.
  `rebuild_state_from_ledger` ignored those kinds, so a rebuild after a crash
  (or via `--rebuild-state`) produced an idle run with no reason and lost the
  `cost_stopped` status. The rebuild now derives the run reason from the
  cost-stop events, and a later `stop` still overrides. Covered by
  `src/tests/test_state_recovery.py` (2 unit tests) and
  `src/tests/test_supervisor_headless.py::SupervisorCostTests`
  (`test_cost_cap_breach_after_run_rebuild_keeps_stop_reason` plus the claim-time
  parity assertions in `test_cost_cap_unknown_estimate_blocks_before_claim`).
- **Restart after a crash stalled on a valid active lease:** a SIGKILL/OOM
  leaves the active task RUNNING in `state.json` with a lease that may still
  be unexpired. The next supervisor restores that state, but its run loop sees
  no READY task and exits partial-failure with zero progress until the lease
  TTL (default 3600s) expires. Because the new process holds the exclusive
  leader flock, its restored active lease cannot belong to a live supervisor;
  the runner now requeues active restored tasks with a `stale_lease_recovered`
  ledger audit event before claiming work, matching the watchdog's stale-lease
  recovery (which also treats the free flock as authoritative). The crashed
  attempt still counts toward retries, and an explicit STOP still ends the run
  before any requeue. Covered by
  `src/tests/test_supervisor_headless.py::SupervisorRestartRecoveryTests`
  (seeded valid-lease crash state, full chain requeue/completion/ledger audit).
- **Ledger alert backfill re-delivered every historical incident:** repeated
  `emit_alerts_from_ledger` or a supervisor stop after the dedupe window re-sent
  old `cost_stop` alerts because pruning used an absolute difference against
  the replayed event timestamp and there was no permanent alerted-key record.
  `alerts.py` now keeps a capped `alerted` ring that is consulted before the
  window ring, prunes both rings one-sided against `now`, and treats replays as
  duplicates without re-delivery. Covered by
  `src/tests/test_bughunt_r30.py::test_bughunt_r30_backfill_does_not_redeliver_old_incidents`.
- **Rebuild could resurrect a stale `last_error`:** after an operator retry
  with a free-text reason, rebuilding from the ledger left the failure text in
  `last_error`, so a ready task reported as stalled. The rebuild now mirrors
  the live retry path by clearing `last_error` on any transition out of
  failed/blocked/stopped into `ready`, and accepts `retry_blocked` events as
  requeues.
- **Task YAML nulls defeated defaults:** `parse_task_entry` merged `None`
  values directly over defaults, so `verify: null` enabled verification,
  `retries: null` disabled retries, and `lease_seconds: null` raised
  `ConfigError`. Task entries now skip nulls (inherit defaults), matching the
  endless repo-entry semantics, while explicit `0`/`False` still override.
- **Commit dropped pre-existing staged blobs:** when a task deleted a worktree
  copy of a path that was already staged before the task but not staged by the
  task, `git commit --only` committed the deletion and overwrote the staged
  index entry, dropping the staged blob. Pre-task staged paths are snapshotted;
  task-produced attribution now excludes such a path while the index still
  holds it (leaving the conflict to the operator), while intentional
  task-staged deletions still commit.
- **Harness output edge cases leaked or altered state:** multi-line private-key
  blocks were redacted per line (bodies leaked), a later text line could reset
  the observed cost, deep usage JSON crashed the usage walker, and `-z`
  porcelain parsing mishandled renames and C-quoted paths. PEM/PGP blocks are
  now held redacted as one unit, cost is monotonic, usage walks are depth
  capped, and porcelain is parsed with `-z` rename-new-path-first plus
  unquoted special paths; added secret patterns for Stripe/Telegram/Slack/
  `_authToken`/PGP and provider name/mapping-key template masking.
- **Health no longer publishes an unverified/foreign supervisor PID:** a
  `supervisor.pid` entry with missing or invalid start ticks can name a recycled
  foreign process, so it is never reported as `supervisor.pid` merely because
  the held leader lock proves some supervisor is alive. A verified entry is
  still reported normally; an unverifiable live entry adds
  `supervisor_pid_identity_unverified` (with a null `supervisor.pid`) while the
  lock keeps health from looking dead, and the previous degraded behavior is
  preserved when neither the entry nor the lock proves the leader. Covered by
  `src/tests/test_bughunt_r28_health_pid_identity.py` (4 regression tests with
  a two-process lock holder/foreign PID harness).
- **Programmatic endless `extra` must be a mapping:** `resolve_round_spec` read
  endless-level `models` from `extra` directly while its stall lookups coerced
  a non-mapping to an empty mapping, so a programmatic `EndlessConfig` with a
  number, bool, string, list, or other object raised a bare `TypeError` or
  silently dropped overrides (for example, a `models` value hidden behind a
  list item). It now raises one actionable `ConfigError` before any override
  is read, while valid mapping extras still validate and resolve the models
  rotation and stall policy exactly as before.
- **Programmatic endless stall policies get the same fail-closed validation as YAML:**
  `resolve_round_spec` resolved repo-entry and endless-level
  `stall_policy`/`stall_action` with a truthiness chain, so a programmatic
  `EndlessConfig` could bypass load-time validation. A blank policy reached the
  round spec raw and was later replaced by `parse_stall_policy`'s
  `stop_process_group` default instead of falling through, and `0`/`False`
  silently dropped to the endless/defaults tier. Resolution now treats
  `None`/blank as unset and falls back repo > endless > defaults, while
  numbers, booleans, containers, and unknown names raise `ConfigError`.
- **Endless `models` rotation and endless `fallback_model` now honored:**
  previously `resolve_round_spec` read the endless-level `models` with
  `str()` coercion (a number entry became a bogus model id, while a mapping
  or number was silently dropped in favor of the base model) and never
  consulted an endless-level `fallback_model` at all, so it silently used
  defaults. The YAML parser now normalizes/validates `models` (string or list
  of non-empty strings; empty/null unset) and endless `fallback_model`
  (non-empty string; null unset), and `resolve_round_spec` revalidates both
  for programmatic configs; malformed values exit `2` before any paid round.
- **A crash between the boundary ledger writes dropped the stop-after outcome:**
  the runner writes `stop_after_reached` immediately before the paired `stop`,
  but `rebuild_state_from_ledger` ignored that event kind, so a watchdog rebuild
  after a crash in that window produced a state with no `stop_reason` (observed
  as `partial_failure`) instead of `stopped_after_boundary`. The rebuild now
  records the boundary reason and a later `stop` still overrides it. Covered by
  `src/tests/test_state_recovery.py` (2 unit tests) and
  `src/tests/test_supervisor_headless.py::StopAfterBoundaryRebuildTests`
  (real runner crash window + watchdog-style rebuild).
- **A targeted retry could strand blocked dependents:** `autopilot retry
  --task <id>` requeued only the target while `Queue.refresh_ready`
  promoted only PENDING tasks, so a task blocked by a dependency that was
  retried and later finished stayed BLOCKED forever. `refresh_ready` now
  re-evaluates BLOCKED tasks whose own block reason is a dependency
  condition (`dependency_failed:` / `missing_dependency:`) and unblocks them
  when every dependency is terminally good. A task blocked for its own
  reason (`branch_refused`, `verify_failed`, `retries_exhausted`, ...) stays
  blocked until an explicit retry — otherwise a plain refresh would
  resurrect it and loop the supervisor forever. Covered by
  `src/tests/test_queue_transitions.py` (2 tests) and
  `src/tests/test_supervisor_headless.py::SupervisorDependencyRetryTests`
  (real targeted retry + rerun completes the chain).
- **Endless rounds ignored per-round retries and could leave READY zombie
  tasks:** when a round failed with retries remaining, the loop moved to a
  new theme without re-running the failed task; the failed round stayed
  READY and a fresh process never reclaimed it. The endless loop now re-runs
  the same round task while attempts remain, keeps the round/theme stable,
  and counts only the final outcome toward `max_consecutive_failures` and
  `max_rounds`; exhausted rounds block with `retries_exhausted`. Covered by
  `src/tests/test_endless_phase.py::EndlessRoundRetryTests` (2 tests).
- **The workspace fingerprint silently truncated at 5000 files:** edits past
  the cap looked like no activity, so StallDetector could stop a productive
  task and endless `check_progress` could miss progress. The walk now includes
  every regular file (no entry cap); exclusions still prune subtrees/single
  files. Covered by
  `src/tests/test_stall_detection.py::WorkspaceFingerprintTests`
  (`test_edits_beyond_five_thousand_files_are_detected`).
- **Endless round titles/memory headings carried the full theme prompt:** a
  plain-string endless theme (full prompt text) was slugified verbatim, so a
  long theme produced a 2,000-character `Endless round N: ...` title, memory
  heading, and ledger/snapshot slug. The theme text still drives the prompt,
  but prompt-derived slugs are now capped at 80 characters with an 8-hex digest
  of the original text, so slugs stay stable and unique while short/explicit
  slugs are unchanged. Covered by
  `src/tests/test_endless_phase.py::EndlessLongThemeSlugTests`
  (bounded title/slug, full prompt preserved, cross-run stability,
  prefix-sharing uniqueness, no prompt text in ledger/memory).

### TUI

- **Free-form text is terminal-safe and layout-stable:** queue, ledger,
  status, cost and provider views now strip ANSI/OSC/control sequences
  (including clipboard writes and screen clears), expand tabs to spaces on
  terminal tab stops, and flatten embedded newlines before a value can reach a
  table or the screen. Table cells and header lines are sanitized before
  measurement/wrapping, so a title, error or ledger reason can no longer split
  a row, and ASCII mode translates decorations before layout rather than after
  (fixes narrow-width overflow from `…`/`─` expansion). Cost headers and shares
  now show non-finite or huge totals (`inf`, `-inf`, `nan`, `—`) instead of
  falsely masking them as `0.0000` or `nan%`.
- **Header banners stay intact:** banner lines are sanitized and wrapped
  individually, so a multi-line banner is not re-flowed as one paragraph, and
  last-error summaries add a human-readable label without duplicating text that
  is already present.

Covered by `src/tests/test_bughunt_r26_tuilayout.py` (6 regression tests).

- **Endless-level model/harness and repo paths fail closed:** previously
  an endless-level `model: {bad: shape}` or `harness: [x]` was silently
  `str()`-ified into a bogus model/harness id, a repo entry with a numeric,
  empty, or missing `repo` resolved to that repr or to the current directory,
  and a theme's numeric model was stringified. The YAML parser (and
  programmatic `EndlessConfig` resolution) now requires `model`/`harness` at
  the endless level and every `repo` entry's `repo` path to be non-empty
  strings, rejecting malformed values with exit `2` before any paid attempt.
- **Watchdog fix() tolerates a lock-held leader without a PID entry:**
  the supervisor exports `supervisor.pid` only after acquiring the leader
  lock, so `watchdog --fix` running in that startup window -- or after the
  PID file is deleted while the supervisor runs -- crashed with
  `AttributeError` while reading the missing PID entry. It now reports a
  clean no-op (`action=none`, `detail=supervisor already running`,
  `pid=null`), matching the already-safe `--check`/health paths.
- **Endless reason stays in persisted state:** regression coverage pins
  `stop_reason=cost_cap:<task>` in `state.json` when an endless run ends on a
  per-task cost cap, so the persisted state continues to match the report and
  ledger (`endless_phase_end reason=cost_cap`).
- **TUI shows the endless phase:** the Status view renders the persisted phase
  summary (`end_reason`, rounds, failures, and stop/stall/cost flags) instead
  of exposing it only through the headless summary and ledger.
- **Workspace fingerprint exclusions:** `workspace_fingerprint` now honors
  single-file exclusion paths, not just directory subtrees (state files and
  lockfiles can be excluded without affecting progress detection).
- **Commit survives index-only phantoms:** when a task creates a file, stages
  it, then deletes it, the index-only entry has no worktree content and no
  HEAD version. It is now skipped (and dropped from the index when introduced
  during the task), so the commit still includes the task's real edits
  instead of failing with a pathspec error and discarding them.
- **Commit includes staged rename sources:** committing only the destination
  of a rename (a task-driven `git mv`, or a destination the task edited that
  was already staged before the task) left the old path deleted only in the
  index while HEAD still contained it. The commit now records the rename's
  source when the destination is task-owned; an untouched pre-existing staged
  rename still stays out of the task commit.
- **Endless-level verification budgets now apply and validate:**
  `verify_timeout_seconds` at the endless level was parsed into
  `EndlessConfig.extra` (like the other endless overrides) but never read by
  `resolve_round_spec`, so it silently fell through to the defaults while repo
  entries honored it. The endless block now resolves repo entry > endless
  level > defaults, validates the value at load (booleans/non-finite/
  non-positive/containers rejected, numeric strings accepted, explicit null
  still falls through), and programmatic configs reject a malformed endless
  value up front even when a repo entry overrides it.

- **TUI renders display cells, not code points:** CJK/Hangul text, emoji ZWJ
  sequences, flags, keycaps, variation selectors, and combining marks were
  counted per character, misaligning columns and overflowing widths. Rendering
  now uses a stdlib cluster-aware display-width helper (wide glyphs = 2 cells),
  table columns align, and truncation/wrapping never exceed the requested
  width. `AutopilotApp.snapshot_text()` passes the live header/body/footer
  widths and height so plain snapshots match the widget geometry, and
  `render_screen` preserves header/status/footer chrome on very short
  terminals by dropping body rows first instead of tail-clipping the whole
  screen.
- **Commit keeps task deliverables left after a harness commit:** when the
  agent committed some work and then left task-owned files behind (for example
  `git commit -am` with a new untracked deliverable), any HEAD move was treated
  as the complete task result and the leftovers were dropped while the task
  still reported success. `commit_verified_work` now compares against the
  pre-task snapshot, commits the remaining task-owned paths on top of the
  harness commit, and stays conservative (`harness_commit_detected`) when the
  base or snapshot is unknown.
- **Commit sees mode-only changes on pre-existing staged renames:** comparing
  the worktree with the index hides chmods, and a staged rename can mask a
  mode change on its destination, so a task's executable bit could fail to
  reach HEAD. Fingerprints now also include index-vs-HEAD mode deltas
  (`:imode:`), making that staged change visible and committing it.
- **Read-only projections show tasks stored as a mapping:** sanitized state
  accepts a `tasks` mapping keyed by task id (and flattens it on the next
  write), but TUI/headless/health read-only projections read only list-shaped
  tasks and hid them, showing an empty queue ("No tasks yet") on an otherwise
  active run. Projections now flatten that shape through a shared
  helper, so queue rows, summaries, and health active-task detection stay
  consistent with what a state save would persist; the current task is
  resolved from the mapping when `current_task` is absent, while an explicit
  STOP sentinel still forces it to null so a stale "running" row never leaks
  after a pause.
- **Retry reports unknown task ids accurately:** `autopilot retry --task <id>`
  now says `retry refused: task <id> not found in state` when the id is
  absent, instead of the misleading generic "no blocked or failed tasks to
  requeue". A known-but-not-requeueable task keeps its state-specific refusal.
- **Verification no longer borrows the stall timeout:** the verify gate derived
  its budget from `stall_seconds`, so a small stall window killed legitimate
  slow verifications at ~1s and `stall_seconds: 0` left verification running
  with no bound at all. Verification now uses its own per-command budget
  (`verify_timeout_seconds` on the task or the registry default, default 3600,
  required positive when set; endless repo entries can override it). Empty
  `verify_commands` still fails closed with `verify_commands_missing`, and the
  stall window remains purely an activity window for the harness.
- **Watchdog rebuilds quarantined state from the ledger:** when `state.json`
  is corrupt but `ledger.jsonl` has task history, `watchdog --fix` now rebuilds
  the task queue and saves it (marked as recovered) instead of writing an
  empty task list that made the next run redo completed work. The quarantined
  `.corrupt` copy is preserved.
- **Bounded ledger tail keeps boundary-aligned events:** `read_tail` dropped
  the first line of every non-zero-offset window as "partial", even when the
  offset landed exactly at a line boundary and the whole line was intact. The
  health endpoint's bounded 1 MiB tail therefore under-counted the cost summary
  and could hide stall events whenever the window began on a line boundary.
  Only a genuinely mid-file offset drops its partial first line now.
- **Cost cap enforces spent amounts pre-claim when the estimate is unknown:**
  `Policy.check_cost` returned early without comparing ledger-derived
  `spent_usd` against the cap whenever the pre-claim estimate was unknown —
  the default for OpenCode. A task that had already exceeded the cap (e.g.
  blocked as `cost_cap_exceeded`, then requeued by `autopilot retry`) could be
  claimed and run another paid attempt. The unknown-estimate branch now
  validates the spent amount and refuses claims once spend exceeds the cap,
  with the same verdict as an explicit `0.0` estimate; unknown estimates that
  are merely *unknown* (no spend recorded yet) remain non-fatal by default.
- **Negative alert rate limit no longer fails open:**
  `AUTOPILOT_ALERT_MAX_PER_MINUTE=-5` clamped to `0`, which is the "unlimited"
  sentinel, silently disabling alert rate limiting for all destinations.
  Negative values are now invalid input and fall back to the supervision
  config value (the safe direction), matching the JSON config parser that
  rejects negatives outright. Explicit `0` still means unlimited.
- **Malformed boolean env values are config errors:** a typo such as
  `AUTOPILOT_COST_CAP_REQUIRE_ESTIMATE=ture` silently dropped the operator's
  explicit fail-closed opt-in. The five boolean policy flags
  (`AUTOPILOT_REQUIRE_VERIFY`, `AUTOPILOT_ALLOW_PUSH`,
  `AUTOPILOT_ALLOW_PROTECTED_PUSH`, `AUTOPILOT_ALLOW_PROTECTED_BRANCH`,
  `AUTOPILOT_COST_CAP_REQUIRE_ESTIMATE`) now raise a `PolicyError` naming the
  variable (exit `2`), consistent with the module's other strict parsers;
  `0`/`1`, `true`/`false`, `yes`/`no`, `on`/`off` (case-insensitive) and
  empty/unset remain accepted.
- **Live runs between endless rounds or batch tasks no longer read as idle:**
  the supervisor persists `status="running"` with `current_task=None` and
  `running=False` while it is between tasks or endless rounds, and TUI,
  headless summary, and health projected that as idle (or dropped the active
  task). A shared `resolved_status()` now decides liveness from active task
  rows, the live `running` flag, or the explicit status, so all read-only
  projections agree; `current_task_id()` also nulls the task when STOP is
  requested so a delayed status write cannot expose it.
- **Watchdog trusted any live PID as the leader and returned pre-repair
  health:** an unrelated recycled PID without valid start ticks masked a dead
  supervisor, and after clearing a stale PID the reported check still showed
  the degraded state it had just fixed. Valid PID entries must still match
  start ticks; when they do not, the `supervisor.lock` flock (held for the
  supervisor's whole run, released by the kernel on exit) is the leadership
  proof. While the lock is held, orphan cleanup and stale-task requeue are
  skipped so live work is neither killed nor duplicated, and `fix()` returns
  a recomputed check so the report reflects the post-repair state.
- **Commits left stale index entries for pre-existing files:** a file that
  was staged in the index before the task and deleted during it kept an
  `AD` ghost while a task-introduced file that was staged and deleted was
  sometimes treated as pre-existing. The pre-task snapshot now includes the
  index path set, so ghost cleanup drops only task-introduced entries and
  pre-existing index entries are preserved even when the worktree copy is
  gone.
- **STOP no longer resurrects failed/blocked/verified tasks on resume:**
  `honor_stop()` (runner) and the `apply_stop` state rewrite (CLI/TUI) marked
  every non-active, non-completed task `stopped` — including `failed`
  (fail-fast, `retry: false`), `blocked` (retries exhausted), and `verified`.
  The resume path (`restore_state`) turns every stopped task back into a
  ready one, so a single STOP cycle silently resurrected fail-fast tasks
  (spending paid attempts the retry policy forbade), requeued exhausted-retry
  tasks past `autopilot retry`, and discarded verification state. STOP now
  marks only *queued* tasks (`pending`/`ready`) stopped — matching the
  documented "queued tasks are marked stopped" semantics — and resuming a
  stopped task clears the stop stamp from `last_error` (a pause is not an
  error of the task).
- **TUI Status no longer lists healthy tasks as failures:** the failures
  section listed any task with a `last_error`, so a `ready` task freshly
  recovered from a stale lease (stamped `stale_lease_recovered` by state
  recovery), or a resumed task carrying an old stop stamp, showed up as
  broken. The section now lists only tasks whose state is actually
  `failed`/`blocked`/`stalled`.
- **Endless/defaults stall and stop_after settings are no longer silently
  ignored:** endless-level `stall_policy`/`stall_action` were validated at
  load time but never reached the round spec, and endless-level
  `stall_seconds`/`stall_windows`, `defaults.stall_action`, and
  `defaults.stop_after` were dropped without a word. Stall settings now
  resolve repo entry > endless level > defaults (the precedence already used
  for `verify_commands`/`harness`/`retries`); `defaults.stall_action` is an
  alias for `defaults.stall_policy` (an explicit `stall_policy` wins); and
  `defaults.stop_after` is the lowest-precedence boundary source (after the
  top-level and task-level values), still validated against known task ids.
  Endless-level `stall_seconds`/`stall_windows` are validated at load time
  (finite number >= 0 / integer >= 1), so malformed values fail closed with
  exit `2` instead of being silently coerced per round.
- **Endless repo entries honor `stall_action`:** the endless block and repo
  entries were documented as accepting `stall_policy`/`stall_action`, but
  `resolve_round_spec` read only `stall_policy` from a repo entry, so a
  repo-level alias silently fell back to the endless/defaults policy and an
  invalid value was not rejected. Repo entries now validate `stall_action` at
  parse time and resolve it under the same repo > endless > defaults
  precedence, with an explicit repo `stall_policy` still winning.
- **Endless repo entries reject malformed stall windows:** repo entries accept
  `stall_seconds`/`stall_windows` (with `stall_seconds: 0` disabling detection,
  like endless levels), but malformed values were silently coerced to `None`
  per round, falling back to the endless/defaults policy instead of failing
  closed. `_parse_endless` now validates repo values at load (finite >= 0 /
  integer >= 1, booleans rejected, numeric strings still accepted) and
  `resolve_round_spec` fails closed on programmatic configs too, so bad config
  exits `2` before any paid attempt.
- **Endless repo entries reject malformed policy keys:** `retries`,
  `commit_required`, and `verify_timeout_seconds` were honored per round but
  never validated at load, so a typo was silently coerced: `retries: "many"`
  (or a negative value) became `0`, `commit_required: "banana"` became the
  defaults setting, and `verify_timeout_seconds: true` became `1.0` (or
  `inf`/non-finite values passed through). These keys now validate at load
  like the same keys at task/defaults/endless level (integer >= 0 / boolean /
  finite positive, booleans rejected, numeric strings and `yes`/`no`-style
  strings accepted), explicit `null` keeps falling through to the
  endless/defaults setting, and `resolve_round_spec` fails closed on
  programmatic configs too — bad config exits `2` before any paid attempt.

- **Endless repo text/command overrides validate at load:** `model`, `branch`,
  `harness`, `verify_commands`, `verify`, and `fallback_model` were read per
  round but never validated, so malformed values were silently stringified or
  dropped: `verify_commands: 123` fell back to the base commands (nested
  list items were dropped), `harness: {"a": 1}` became its repr,
  `fallback_model: 123` became `"123"`, and `verify: "banana"` reached the
  task as a truthy string (or `123` stayed non-boolean). These keys now
  validate at load like the other repo keys (strict booleans, string-or-list
  commands with no nested containers, non-empty strings, with `0`/`1`
  accepted for booleans), explicit `null` still falls through repo > endless
  > defaults, text/command emptiness is treated as unset, and
  `resolve_round_spec` re-validates programmatically built configs too — bad
  config exits `2` before any paid attempt.

- **Status projection and watchdog/command regressions:** expanded-glyph style
  span remapping, resolved status parity across TUI/headless/health (including
  STOP precedence and between-round liveness), unverifiable PID entries being
  treated as non-leaders unless the lock is held, fix() clearing an
  unverifiable live PID without restarting, cleanup/requeue suppression while
  the leader lock is held, post-repair health reporting, the
  task-introduced-vs-pre-existing index ghost distinction, and the updated
  TUI parity PID fixture.

- **Commit attribution cannot absorb pre-existing staged work:** the pre-task
  snapshot recorded porcelain status plus index paths, so a file that was
  untracked (or dirty-but-unstaged) before the task and was merely staged by a
  harness running `git add -A` looked task-produced and entered the commit
  pathspec. The snapshot now also records a content/mode signature per path; a
  path present before the task with unchanged worktree content and mode is
  treated as pre-existing, stays out of the commit, and remains staged/indexed
  as before. Genuinely new or changed task files still commit. This closes the
  gap where a task commit could include unrelated user work next to real task
  changes.
- **Secrets no longer leak through public provider/profile projections:** public
  projections overlaid raw `{env:...}` templates only at the top level and
  looked up raw entries by their unresolved name. A provider named with a
  placeholder, or profile `params`/`chat_template_kwargs` (and `fallback`)
  values nested in mappings/lists, could therefore persist resolved secrets
  (such as a token embedded in `base_url`) into `state.json`/TUI output. Raw
  entries are now matched by resolved name and masking is recursive, keeping
  every `{env:...}` template while non-placeholder values stay resolved.
  `compatibility_notes` is validated as a string (previously stringified,
  which could bake a resolved secret into the projection); non-string values
  now raise `ConfigError`.
- **Text settings fail closed instead of being stringified:** defaults/task
  `model`, `repo`, `branch`, `fallback_model`, and `harness` were passed
  through `str()`/used raw, so `model: [m1, m2]` became `"['m1', 'm2']"`,
  `harness: 7` became `"7"`, and booleans/numbers/mappings/sequences were
  silently coerced. These fields now require strings at defaults and task parse
  time (empty string stays unset), while string values and numeric-looking
  strings are unchanged. Defaults `stop_after` accepts a string or integer task
  id (unquoted numeric ids keep working) but rejects booleans/containers/floats;
  it previously stringified those into bogus boundaries.
- **Pre-existing index entries with newline characters stay in the index:**
  the pre-task index marker joined paths with newlines and split them back on
  parse, so a pre-existing staged-then-deleted entry whose name contained a
  newline was mistaken for a task ghost and reset from the index even though
  the task never introduced it. The marker is now newline-safe (JSON array,
  with legacy newline-form markers still parsing), and a regression pins a
  ghost named `line\nname.txt` surviving the commit while only the task's own
  file reaches HEAD.

- **German README mirrors the commit-ownership rule:** the English README
  documents unchanged pre-existing dirty/untracked files as excluded from a
  commit even when a harness stages them with `git add -A`; README.de.md now
  carries the same statement, keeping the translated front page in sync.
- **Read-only projections no longer report a healthy idle run for corrupt
  state:** `StateStore.read_state()` returns `{}` for an unparseable or
  non-object `state.json`, which is indistinguishable from a missing state
  file. Both the TUI projection and the headless summary passed that empty
  state to `health_snapshot`, so corrupt state silently showed `idle`/ready
  in the summary and TUI while only `autopilot health` reported
  `state_unreadable`. Read-only projections now detect the unreadable file
  (without quarantining or rewriting it), report the run status and health as
  `degraded`/not-ready with the `state_unreadable` issue (matching
  `autopilot health`), while a missing state file still projects as idle.
- **Stalled/cost-stopped runs are not reported as healthy idle:**
  `health_snapshot` mapped terminal run-end statuses (`stalled`,
  `cost_stopped`) to idle/ready when no task was active, so the summary and
  TUI showed the real status next to a green health. Those states now degrade
  (`degraded`, not ready, `terminal_run_status`) unless an active task wins
  (`running`) or STOP wins (`stopped`); a cleanly `completed` run remains
  idle/ready.

### Tests

- Regression coverage for the endless cost-cap `stop_reason` invariant, TUI
  endless-phase rendering, single-file fingerprint exclusion, the index-only
  phantom commit case, staged-rename commits (task renames, untouched
  pre-existing renames, edited pre-existing destinations), watchdog
  rebuilding a quarantined state from the ledger, read-only projections
  showing tasks stored as a mapping, targeted `retry` of an
  unknown id (clear refusal, no state/ledger mutation) plus a known `done`
  task's state-specific refusal, slow verification surviving a small
  non-zero stall window and with stall disabled, a small configured verify
  budget bounding `stall_seconds: 0`, empty-commands verification still
  failing closed, and `verify_timeout_seconds` defaults/overrides plus
  rejection of non-positive values and endless round-spec propagation, plus
  ledger bounded-tail line-boundary regressions (boundary-aligned windows keep
  intact lines, mid-file offsets still drop the partial line, an every-offset
  sweep pins the invariant, and boundary-aligned cost events count in the
  health cost summary), plus display-cell rendering and snapshot/header/
  body/footer width parity, short-terminal chrome retention, harness-commit
  leftover deliverables, and index-vs-HEAD mode deltas on pre-existing staged
  renames, plus cost-cap spent enforcement with unknown
  estimates (over-cap spend blocks, zero-estimate consistency across
  boundaries, spent validation without an estimate, inert without a cap,
  unchanged strict-estimate mode, and a pre-claim block through
  `Queue.claim` with a `cost_blocked` ledger event), negative alert rate-limit
  env fallback (default and config values, whitespace, explicit `0` and
  positive values preserved), and strict boolean env parsing (typos raise
  naming the variable for all five flags, valid values accepted, unset/empty
  defaults preserved), plus the watchdog fix() no-op when the leader lock is
  held without a PID entry (clean report, leader-consistent `check()` issues),
  plus stop/resume lifecycle regressions (`honor_stop` leaves fail-fast,
  exhausted-retry, and verified tasks untouched with state and `last_error`
  intact; a full stop/resume cycle cannot resurrect them and the ready list
  holds only the queued task; resume clears the stop stamp while genuine
  error records survive; an end-to-end run proves a fail-fast task is not
  re-run — no second paid harness attempt — after an operator STOP and
  resume; and the Status view failures section excludes ready/done tasks
  that carry a `last_error`), plus endless/defaults stall and boundary
  semantics (endless-level `stall_policy`/`stall_action`/`stall_seconds`/
  `stall_windows` reaching the round spec with repo > endless > defaults
  precedence, `stall_seconds: 0` honored instead of replaced by the default,
  `defaults.stall_action` aliasing with explicit-policy precedence,
  `defaults.stop_after` fallback with top-level/task precedence, unknown-id
  and blank handling, `Queue.from_registry` picking the boundary up,
  malformed endless stall values failing closed at parse time, and a fuzz
  sweep proving no unhandled exceptions), plus repo-level `stall_action`
  reaching the endless round spec (with explicit repo `stall_policy` still
  winning and invalid aliases failing closed at parse instead of silently
  falling back), plus repo-level `stall_seconds`/`stall_windows` validation:
  malformed values (non-numeric, non-finite, negative, booleans, non-integral
  or zero window counts) rejected at parse, repo `0` honored instead of
  replaced, numeric strings accepted, repo windows reaching the round spec,
  and a programmatic `EndlessConfig` failing closed in `resolve_round_spec`
  instead of silently falling back), plus repo-level `retries`,
  `commit_required`, and `verify_timeout_seconds` validation: malformed
  values (non-integer/negative retries, non-boolean `commit_required`,
  booleans/non-positive/non-finite verify budgets) rejected at parse, valid
  values and numeric strings reaching the round spec, explicit `null`
  falling through to the endless/defaults setting, programmatic configs
  failing closed in `resolve_round_spec`, and a health pin that a persisted
  state `stop_reason` wins over the STOP file reason).

- Commit-newline regression: a pre-existing staged-then-deleted index entry
  whose path contains a newline is preserved in the index (not reset as a task
  ghost) when the task commits its own changes, and the commit contains only
  the task's file; the new marker encoding is verified failing on the old
  newline-joined marker. Full suite: 559 tests, OK, zero skips.

## [0.2.1] — 2027-01-01

Fixes every finding from three independent adversarial reviews (DeepSeek,
Qwen, Solar) on the v0.2.0 codebase and GitHub page. Version bump to `0.2.1`.

### Fixed (P0)

- **Git safety:** refuse protected baseline branches (`main`/`master`) unless
  `AUTOPILOT_ALLOW_PROTECTED_BRANCH=1`; check out/create `task.branch` before
  work; stage only task-owned paths (never blind `git add -A`); leave
  pre-existing dirty/untracked files alone; exclude the state directory even
  inside the repository; verify the actual branch before commit and push.
- **Verify fail-closed:** `verify: true` with empty `verify_commands` is a hard
  failure unless verification is explicitly disabled (`verify: false` or
  `AUTOPILOT_REQUIRE_VERIFY=0`).
- **Provider/BYOK honesty:** OpenCode owns provider endpoint/auth
  configuration; Autopilot's registry is metadata/status and forwards only the
  model id plus an allowlisted environment. Resolved `{env:NAME}`
  provider/profile values are no longer persisted into `state.json`.
- **Cost cap:** unknown pre-claim estimates no longer block real OpenCode runs
  by default; `AUTOPILOT_COST_CAP_REQUIRE_ESTIMATE=1` opts into fail-closed
  pre-claim blocking; the cap is enforced on reported cost.

### Fixed (P1/P2/P3)

- **First run:** installer `opencode` preflight; `install.sh --dry-run` works
  without PyYAML or `.venv`; docs standardize on `.venv/bin/autopilot` and
  `autopilot run`; missing harness binary maps to exit `2`; `autopilot run`
  without a tasks file exits `2`; `--version` added; clean-container CI
  quickstart job; `.venv/bin/python` test command documented with the 21
  system-Python skips.
- **Failure/recovery semantics:** verify failure with 0 retries reports
  `verify_failed` with command/output instead of `blocked`; push failure is a
  non-success outcome (exit `1`); `autopilot retry` requeues blocked/failed
  tasks; `autopilot stop` atomically marks queued tasks stopped; missing
  `{env:NAME}` placeholders exit `2`; `--max-tasks` truncation and stall exit
  codes documented and aligned.
- **Secrets/STOP:** minimal allowlisted environment for harness and verify
  commands; STOP documented and surfaced in CLI/TUI/README as cooperative (the
  active task runs to completion and can commit).
- **Docs/GitHub page:** README EN/DE rewritten and kept in sync with audience,
  OpenCode/Aider/OpenHands relation, full-loop demo GIF (`docs/media/demo-loop.gif`),
  limitations, exit codes, cooperative STOP, and real clone URL; 7 unreferenced
  images removed; `.gitignore`, `CONTRIBUTING.md`, `SECURITY.md` added;
  `PRODUCT_PLAN.md` corrected (no pre-push gate, no `prime-agent` adapter,
  OpenCode runtime requirement); `src/RELEASE_READINESS.md` replaced with an
  honest status/limitations page; internal docs labeled.
- **Tests:** added `src/tests/test_release_v021.py` covering git safety,
  fail-closed verify, cost cap, provider env allowlist/state masking, recovery,
  push failure, first-run/CLI behavior, docs, and hygiene.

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
