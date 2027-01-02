<!-- SPDX-License-Identifier: Apache-2.0 -->
# Autopilot product quickstart

This is the first-run guide for the clean-room product under `src/` and matches
the README Getting Started steps. For architecture, supervision, configuration,
and recovery detail see [PRODUCT_OPERATIONS.md](PRODUCT_OPERATIONS.md).

## 1. Prerequisites

- Linux, WSL2, or a container with `bash` and `git`.
- Python 3.11+ (`python3 --version`).
- For real runs: the **OpenCode CLI** installed **with a model configured**
  (step 3), on `PATH` (`opencode --version`) or via `AUTOPILOT_OPENCODE_BIN`.
  Tests and the deterministic `stub` harness need no OpenCode, no network, and
  no API key.

## 2. Part A — Install the tool (once)

Autopilot is a tool installed in its own checkout; it runs against **your**
repository, which is a separate git checkout.

```bash
git clone https://github.com/EternalPainModding/autopilot.git ~/autopilot
cd ~/autopilot
export AUTOPILOT_HOME="$PWD/.autopilot-state"
./src/install.sh --dry-run   # works without PyYAML or .venv
./src/install.sh
```

The installer checks Python 3.11+, runs the OpenCode preflight (a missing
binary is a warning at install time), creates `.venv`, installs the hashed lock
(`src/requirements.lock`) with `pip --require-hashes`, installs the checkout
editable with `--no-deps`, creates `$AUTOPILOT_HOME/logs`, and verifies the
CLI. It never touches secrets. Use `.venv/bin/autopilot` explicitly or
`source .venv/bin/activate` (bare `autopilot` is not on `PATH`).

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

## 3. Get OpenCode ready

OpenCode is the default real harness and owns provider endpoints and auth in
its own config. Autopilot only passes the selected model id.

Install OpenCode using the official instructions (<https://opencode.ai/docs/>);
on Linux/WSL2 the current curl installer is:

```bash
curl -fsSL https://opencode.ai/install | bash
opencode --version
```

Connect a provider and choose a model in OpenCode: run `opencode`, then use
`/connect` and `/models` (see <https://opencode.ai/docs/providers/> and
<https://opencode.ai/docs/models/>). To store the model as OpenCode's default,
add it to `~/.config/opencode/opencode.json`:

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "model": "provider/model"
}
```

Replace `provider/model` with the exact id shown by `/models`. If `opencode` is not on
`PATH`, set `AUTOPILOT_OPENCODE_BIN` to its absolute path. A real run with a
missing harness binary exits `2` with an actionable message.

## 4. Part B — Point it at your repository and write `tasks.yaml`

Create `~/autopilot/tasks.yaml`. It configures the tool; it is not part of your
target repository. Set `repo:` to the path of the repository Autopilot should
edit (for example `~/code/my-app`):

```yaml
version: 2
defaults:
  repo: ~/code/my-app                # path to YOUR repository, not Autopilot
  branch: work/autopilot
  model: provider/model              # the exact id from OpenCode in step 3
  harness: opencode
  verify: true
tasks:
  - id: t1
    title: First verified task
    prompt: Make a small, focused change and summarize it in one sentence.
    verify_commands:
      - "python3 -m unittest discover -s tests"
```

- `repo` is the git checkout the agent works in; replace `~/code/my-app` with
  the path to your own repository (absolute paths also work).
- `branch` is checked out or created before work. Protected baselines
  (`main`/`master`) are refused unless `AUTOPILOT_ALLOW_PROTECTED_BRANCH=1`.
- `model` must be a real OpenCode `provider/model` id from step 3.
- `verify_commands` runs in the workspace before commit. Verification is
  fail-closed: `verify: true` with empty `verify_commands` is a hard failure
  unless verification is explicitly disabled (`verify: false` or
  `AUTOPILOT_REQUIRE_VERIFY=0`). Replace the example with your project's test
  command.

### Full schema and fields

```yaml
version: 2

defaults:
  repo: ~/code/my-app
  branch: work/autopilot
  model: provider/model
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
- `repo`, `branch` — workspace checkout (for example `<your-repo>` for your
  own repository, or `.` for the current checkout) and branch. Autopilot
  checks out or creates `branch`
  before work and refuses protected baselines (`main`/`master`) unless
  `AUTOPILOT_ALLOW_PROTECTED_BRANCH=1` is set explicitly.
- `model`, `fallback_model` — OpenCode `provider/model` id or profile name,
  plus an ordered comma-separated fallback chain. Fallback applies only to
  classified transient failures (rate limit, quota/credit, timeout,
  unavailable capability), never to auth/config errors.
- `deps` — task ids that must complete first; missing/failed deps block the
  dependent with a clear reason.
- `verify_commands` — shell commands run in the workspace before commit with a
  minimal allowlisted environment. Any non-zero exit fails verification.
  Verification is fail-closed: `verify: true` with empty `verify_commands` is
  a hard failure unless verification is explicitly disabled (`verify: false`
  or `AUTOPILOT_REQUIRE_VERIFY=0`).
- `verify`, `commit_required` — policy switches. A missing required commit is
  distinct from a verification failure.
- `harness` — `opencode` (default real harness) or `stub` (deterministic
  smoke/test adapter). Other names are configuration errors. Adding another
  harness requires implementing the adapter interface in
  `src/autopilot/harness/` and registering it in `harness/factory.py`; there is
  no runtime plugin loader and no `prime-agent` adapter.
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
- `lease_seconds` — lease expiry for crash/stale-lease recovery.
- `endless` — optional block with `enabled`, `model`, `models` (an optional
  rotation of alternate model ids, one per round), `fallback_model`, `repos`,
  `max_consecutive_failures`, `sleep_seconds`, `themes`,
  `snapshot_before_start`, `check_progress`, `max_rounds`, and optional
  `harness`, `verify_commands`, `commit_required`, `verify`, `retries`.
  Repo entries and the endless block also accept `stall_seconds`,
  `stall_policy`/`stall_action`, `stall_windows`, and `verify_timeout_seconds`;
  repo entries may additionally override `model`, `branch`, `harness`,
  `verify_commands`, `verify`, `commit_required`, `retries`, and
  `fallback_model` per round.
  These settings and the endless-level overrides resolve repo entry > endless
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

## 5. Run and observe

```bash
.venv/bin/autopilot run --tasks tasks.yaml --state-dir "$AUTOPILOT_HOME"
.venv/bin/autopilot tui --state-dir "$AUTOPILOT_HOME"
```

`autopilot run` is the runner: it claims tasks, runs OpenCode, verifies,
commits verified work on the task branch, and writes state and ledger. The TUI
is a read-only projection of the same state/ledger plus policy-mediated
controls; it does not execute or edit tasks.
STOP is cooperative: `.venv/bin/autopilot stop` (or TUI `s`) marks queued tasks
stopped and the active task runs to completion and can commit.

Exit codes: `0` completed, `1` partial failure (failed/blocked task, verify
failure, push failure, or `--max-tasks` truncation with work remaining), `2`
configuration error (including missing tasks file, missing `{env:NAME}`
placeholder, or missing harness binary), `3` cost stop, `4` STOP, `5` other
error (including `stall_policy: end_run`; the default `stop_process_group`
stall fails/blocks the task and exits `1`).

## 6. Optional: no-setup smoke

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

## 7. BYOK / advanced: provider registry (env-only)

Secrets live in your process environment only. Provider and model-profile
files are optional validation/status metadata; they name environment variables
and `{env:NAME}` placeholders, never key values. **OpenCode owns the actual
provider endpoint and auth configuration** (its own config/env). Autopilot
selects the model id and forwards a minimal allowlisted environment plus the
provider env variable names named in your registry. They do not configure
provider access.

```bash
export AUTOPILOT_PROVIDERS_CONFIG="$PWD/providers.json"
export AUTOPILOT_MODEL_PROFILES="$PWD/model_profiles.json"
```

If your registry entry names one, set the variable named by `api_key_env` (for
example `PROVIDER_A_KEY`) in your environment. Autopilot only forwards that
variable to the harness; it does not use it to configure OpenCode's provider
access.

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

Optionally point `AUTOPILOT_MODEL_PROFILES` (or `--model-profiles`) at a model
profiles JSON; there is no implicit `config/model_profiles.json` auto-load.
Every profile requires `source` attribution; unknown keys and unscoped
`chat_template_kwargs` are configuration errors:

```json
{
  "profiles": {
    "profile-a": {
      "model": "google/gemini-2.5-flash",
      "source": "provider documentation",
      "provider": "provider-a",
      "params": {"temperature": 0.7},
      "fallback": ["google/gemini-2.5-flash-lite"]
    }
  }
}
```

For a local OpenAI-compatible server, use its URL and omit `api_key_env` (the
provider status becomes `no_key_required`). Remember that this registry is
metadata/status only; OpenCode's own configuration must point at the server.
No provider is hard-coded as the default. Resolved `{env:NAME}` values are
never persisted into `state.json` or the ledger.

## 8. Terminal operator view (TUI)

```bash
.venv/bin/autopilot tui --state-dir "$AUTOPILOT_HOME"
```

Views: `1` Batch/Queue, `2` Live Ledger, `3` Run & Cost, `4` Provider Status,
`5` Status. `Tab`/`Shift-Tab` cycles; `j`/`k`/arrows move; `Enter` opens detail;
`Esc` backs out; `?` toggles help; `q` quits. The TUI is a read-only projection
plus policy-mediated controls: `s` cooperative STOP, `b` emergency cost brake,
`r` requeue a stalled task. Every control goes through the same policy engine
as the CLI; there is no task editing. STOP is cooperative: the active task runs
to completion and can commit; queued tasks are marked stopped. No web server or
GUI is required.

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

## 9. Verify the installation

```bash
bin/autopilot-check
PYTHONPATH=src .venv/bin/python -m unittest discover -s src/tests
```

`bin/autopilot-check` prints `GATE: ALL GREEN` when the lockfile, supervision
config, unit suite, CLI smoke, state assertions, watchdog, health endpoint,
console entry point, TUI snapshot, and install dry-run all pass. Users and CI
run the same gate. A system Python without Textual skips the optional Textual
tests (23 skips); use `.venv/bin/python` for the full zero-skip suite.
