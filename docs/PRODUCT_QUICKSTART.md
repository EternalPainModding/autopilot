<!-- SPDX-License-Identifier: Apache-2.0 -->
# Autopilot product quickstart

This is the first-run guide for the clean-room product under `src/`. For
architecture, supervision, configuration, and recovery detail see
[PRODUCT_OPERATIONS.md](PRODUCT_OPERATIONS.md).

## 1. Install

Prerequisites: Linux/WSL2/container with `bash`, `git`, Python 3.11+, and — for
real runs — the OpenCode CLI (`opencode --version`) or
`AUTOPILOT_OPENCODE_BIN`. The installer runs an `opencode` preflight and warns
if it is missing; tests and the deterministic `stub` harness work without it.

```bash
git clone https://github.com/EternalPainModding/autopilot.git autopilot
cd autopilot
export AUTOPILOT_HOME="$PWD/.autopilot-state"
./src/install.sh --dry-run   # works without PyYAML or .venv
./src/install.sh
```

The installer checks Python 3.11+, runs the OpenCode preflight, creates
`.venv`, installs the hashed lock (`src/requirements.lock`) with
`pip --require-hashes`, installs the checkout editable with `--no-deps`,
creates `$AUTOPILOT_HOME/logs`, and verifies the CLI. It never touches
secrets. Use `.venv/bin/autopilot` explicitly or `source .venv/bin/activate`
(bare `autopilot` is not on `PATH`).

Supervision defaults live in `config/supervision.json` (watchdog
interval/failure bound, health host/port, alert dedupe window and delivery
hooks); override the path with `AUTOPILOT_SUPERVISION_CONFIG` or place
`supervision.json` in `$AUTOPILOT_HOME`. The health server defaults to
`127.0.0.1:18765` to avoid common dev/proxy port collisions. To remove the
venv and generated systemd units later:

```bash
./src/uninstall.sh --dry-run
./src/uninstall.sh
```

## 2. Configure provider access (BYOK, env-only)

Secrets live in your process environment only. Provider and model-profile
files are validation/status metadata; they name environment variables and
`{env:NAME}` placeholders, never key values. **OpenCode owns the actual
provider endpoint and auth configuration** (its own config/env). Autopilot
selects the model id and forwards a minimal allowlisted environment plus the
provider env variable names named in your registry.

```bash
export PROVIDER_A_KEY="<your-api-key>"
export AUTOPILOT_PROVIDERS_CONFIG="$PWD/providers.json"
```

```json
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
```

Optionally point `AUTOPILOT_MODEL_PROFILES` at a model profiles JSON. Every
profile requires `source` attribution; unknown keys and unscoped
`chat_template_kwargs` are configuration errors:

```json
{
  "profiles": {
    "profile-a": {
      "model": "provider-a/model-a",
      "source": "vendor documentation",
      "provider": "provider-a",
      "params": {"temperature": 0.7},
      "fallback": ["provider-a/model-b"]
    }
  }
}
```

For a local OpenAI-compatible server, use its URL and omit `api_key_env` (the
provider status becomes `no_key_required`). No provider is hard-coded as the
default. Resolved `{env:NAME}` values are never persisted into `state.json` or
the ledger.

## 3. Write `tasks.yaml` v2

```yaml
version: 2

defaults:
  repo: <your-repo>
  branch: work/autopilot
  model: profile-a
  harness: opencode
  verify: true
  commit_required: true
  retries: 1
  stall_seconds: 3600
  lease_seconds: 3600

stop_after: t2

tasks:
  - id: t1
    title: Add a small helper
    prompt: Describe the change you want the agent to make.
    verify_commands:
      - "python3 -m unittest discover -s tests"
  - id: t2
    title: Document the helper
    prompt: Document the new helper and update the changelog.
    deps: [t1]
    verify_commands:
      - "python3 -m unittest discover -s tests"
```

Key fields:

- `id`, `title`, `prompt` — task identity and instruction text.
- `repo`, `branch` — workspace checkout and branch. Autopilot checks out or
  creates `branch` before work and refuses protected baselines (`main`/`master`)
  unless `AUTOPILOT_ALLOW_PROTECTED_BRANCH=1` is set explicitly.
- `model`, `fallback_model` — profile name or `provider/model` id, plus an
  ordered comma-separated fallback chain. Fallback applies only to classified
  transient failures (rate limit, quota/credit, timeout, unavailable
  capability), never to auth/config errors.
- `deps` — task ids that must complete first; missing/failed deps block the
  dependent with a clear reason.
- `verify_commands` — shell commands run in the workspace before commit with a
  minimal allowlisted environment. Any non-zero exit fails verification.
  Verification is fail-closed: `verify: true` with empty `verify_commands` is
  a hard failure unless verification is explicitly disabled (`verify: false`
  or `AUTOPILOT_REQUIRE_VERIFY=0`).
- `verify`, `commit_required` — policy switches. A missing required commit is
  distinct from a verification failure.
- `harness` — `opencode` (default real harness), `stub` (deterministic
  smoke/test adapter), or a harness extension adapter name. There is no
  `prime-agent` adapter.
- `stop_after` — boundary task id; after that task reaches a terminal state the
  batch ends cleanly before any endless phase. It may be set at the top
  level, on a task, or in `defaults` (the lowest-precedence fallback); an id
  that matches no task is a configuration error.
- `stall_seconds` — activity-window length (not a total runtime limit; `0`
  disables detection), with `stall_policy` (`stop_process_group`, `wait`,
  `checkpoint_request`, `end_run`) and `stall_windows`. Tasks and `defaults`
  both accept them; `defaults.stall_action` is an alias for
  `defaults.stall_policy` (an explicit `stall_policy` wins).
- `verify_timeout_seconds` — per-command verification budget (default 3600).
  It is independent of `stall_seconds`: a small stall window must not kill a
  legitimate slow verification, and `stall_seconds: 0` disables only stall
  detection, never the verification bound. When set it must be positive.
- `task_timeout_seconds` — hard wall-clock budget for one harness attempt
  (default: off, `0`/unset). On expiry the supervisor terminates the harness
  process group with `SIGTERM`, then `SIGKILL` after a short grace period, so
  stray children die too; the failure is classified `timeout` and is
  fallback-eligible/retryable like stall. Verification is separate and bounded
  by `verify_timeout_seconds`. Positive values are validated; malformed,
  negative, non-finite, or boolean values are configuration errors (exit `2`
  before any paid attempt). YAML `null` at the task/endless/repo-entry level
  means off at that tier; unset task values fall back to `defaults`.
- `lease_seconds` — lease expiry for crash/stale-lease recovery.
- `endless` — optional block with `enabled`, `model`, `models` (an optional
  rotation of alternate model ids, one per round), `fallback_model`, `repos`,
  `max_consecutive_failures`, `sleep_seconds`, `themes`,
  `snapshot_before_start`, `check_progress`, `max_rounds`. Repo entries and
  the endless block also accept `stall_seconds`, `stall_policy`/`stall_action`,
  `stall_windows`, `verify_timeout_seconds`, and `task_timeout_seconds`; repo
  entries may additionally override `model`, `branch`, `harness`,
  `verify_commands`, `verify`, `commit_required`, `retries`, and
  `fallback_model` per round. `task_timeout_seconds` is `0`/unset to disable
  and a positive number to arm the budget; an explicit null is off at that
  tier. These settings and the endless-level overrides resolve repo entry > endless
  level > defaults for every endless round, and malformed values are
  configuration errors (exit `2` before any paid attempt). Programmatic
  `EndlessConfig` values are revalidated when each round resolves, including
  repo-level `stall_policy`/`stall_action`: `None`/blank means unset and falls
  through, while non-strings and unknown names are configuration errors (the
  same rule as YAML). Programmatic `EndlessConfig.extra` itself must remain
  a mapping of override names to values; a non-mapping (number, bool, string,
  list, or object) is a configuration error, so a programmatic config cannot
  silently drop endless-level `models`/stall overrides or surface an opaque
  indexing error. A per-round model
  is the theme model (when the theme defines one), else the repo `model`,
  else the endless `models` entry for that round, else the endless `model`.
  `models` accepts a string (single model) or a list of non-empty strings;
  an empty or null value is unset. An explicit `null` is the unset sentinel
  and falls through to the endless level, then defaults; for text/command
  overrides an empty string or list is treated the same way
  (`false`/`0` remain boolean values). The endless-level `model`/`harness`
  must themselves be strings (a YAML mapping or list there is a configuration
  error), as must every `models` entry and every repo entry's `repo` path (a
  non-empty string). An endless-level `fallback_model` resolves like the
  other overrides (repo > endless > defaults) and is validated like a model
  id (a non-empty string; explicit null falls through).

Git safety: commits are created on the task branch and stage only paths
changed/created by the task; pre-existing dirty/untracked files are left
alone, and the state directory is excluded even when it lives inside the
repository. Pushes require `AUTOPILOT_ALLOW_PUSH=1`, never force-push, and a
failed push makes the run exit `1`.

## 4. First verified task

Safe smoke path using the deterministic stub fixture (no network, no key, no
OpenCode binary):

```bash
.venv/bin/autopilot run --dry-run --tasks src/tests/fixtures/sample-tasks.yaml \
  --state-dir "$AUTOPILOT_HOME"
.venv/bin/autopilot run --tasks src/tests/fixtures/sample-tasks.yaml \
  --state-dir "$AUTOPILOT_HOME"
```

The sample fixture has three tasks: two pass verification and the third fails
intentionally, so a real run exits `1` (partial failure) and leaves a clear
failed task in `$AUTOPILOT_HOME/state.json` and
`$AUTOPILOT_HOME/ledger.jsonl`.

Then run your own list (headless is the runner):

```bash
.venv/bin/autopilot run --tasks tasks.yaml --state-dir "$AUTOPILOT_HOME"
```

The TUI is a read-only projection of the same state/ledger:

```bash
.venv/bin/autopilot tui --state-dir "$AUTOPILOT_HOME"
```

Exit codes: `0` completed, `1` partial failure (failed/blocked task, verify
failure, push failure, or `--max-tasks` truncation with work remaining), `2`
configuration error (including missing tasks file, missing `{env:NAME}`
placeholder, or missing harness binary), `3` cost stop, `4` STOP, `5` other
error (including `stall_policy: end_run`; the default `stop_process_group`
stall fails/blocks the task and exits `1`).

## 5. Terminal operator view (TUI)

```bash
.venv/bin/autopilot tui --state-dir "$AUTOPILOT_HOME"
```

Views: `1` Batch/Queue, `2` Live Ledger, `3` Run & Cost, `4` Provider Status,
`5` Status. `Tab`/`Shift-Tab` cycles; `j`/`k`/arrows move; `Enter` opens detail;
`Esc` backs out; `?` toggles help; `q` quits. Controls: `s` cooperative STOP,
`b` emergency cost brake, `r` requeue a stalled task. Every control goes
through the same policy engine as the CLI. STOP is cooperative: the active
task runs to completion and can commit; queued tasks are marked stopped. No
web server or GUI is required.

For non-interactive environments:

```bash
.venv/bin/autopilot tui --state-dir "$AUTOPILOT_HOME" --export-snapshot
.venv/bin/autopilot tui --state-dir "$AUTOPILOT_HOME" --view cost --export-snapshot
```

Recovery and inspection commands:

```bash
.venv/bin/autopilot --version
.venv/bin/autopilot retry --state-dir "$AUTOPILOT_HOME"          # requeue blocked/failed
.venv/bin/autopilot stop --state-dir "$AUTOPILOT_HOME" --reason "pause"
.venv/bin/autopilot health --state-dir "$AUTOPILOT_HOME" --json
```

## 6. Verify the installation

```bash
bin/autopilot-check
PYTHONPATH=src .venv/bin/python -m unittest discover -s src/tests
```

`bin/autopilot-check` prints `GATE: ALL GREEN` when the lockfile, supervision
config, unit suite, CLI smoke, state assertions, watchdog, health endpoint,
console entry point, TUI snapshot, and install dry-run all pass. Users and CI
run the same gate. A system Python without Textual skips the optional Textual
tests (23 skips); use `.venv/bin/python` for the full zero-skip suite.
