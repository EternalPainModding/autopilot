<!-- SPDX-License-Identifier: Apache-2.0 -->
# Autopilot product quickstart

This is the first-run guide for the clean-room product under `src/`. For
architecture, supervision, configuration, and recovery detail see
[PRODUCT_OPERATIONS.md](PRODUCT_OPERATIONS.md).

## 1. Install

Prerequisites: Linux/WSL2/container with `bash`, `git`, and Python 3.11+.

```bash
git clone <your-repo-url> autopilot
cd autopilot
export AUTOPILOT_HOME="$PWD/.autopilot-state"
./src/install.sh --dry-run
./src/install.sh
```

The installer creates `.venv`, installs the hashed lock
(`src/requirements.lock`) with `pip --require-hashes`, installs the checkout
editable with `--no-deps`, creates `$AUTOPILOT_HOME/logs`, and verifies the CLI.
It never touches secrets. Supervision defaults live in
`config/supervision.json` (watchdog interval/failure bound, health host/port,
alert dedupe window and delivery hooks); override the path with
`AUTOPILOT_SUPERVISION_CONFIG` or place `supervision.json` in
`$AUTOPILOT_HOME`. The health server defaults to `127.0.0.1:18765` to avoid
common dev/proxy port collisions. To remove the venv and generated systemd units later:

```bash
./src/uninstall.sh --dry-run
./src/uninstall.sh
```

## 2. Configure provider access (BYOK, env-only)

Secrets live in your process environment only. Put a provider registry JSON
where you want and point `AUTOPILOT_PROVIDERS_CONFIG` at it:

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
default.

## 3. Write `tasks.yaml` v2

```yaml
version: 2

defaults:
  repo: <your-repo>
  branch: experimental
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
- `repo`, `branch` — workspace checkout and branch. Autonomous runs refuse
  `main`/`master` as the baseline branch.
- `model`, `fallback_model` — profile name or `provider/model` id, plus an
  ordered comma-separated fallback chain. Fallback applies only to classified
  transient failures (rate limit, quota/credit, timeout, unavailable
  capability), never to auth/config errors.
- `deps` — task ids that must complete first; missing/failed deps block the
  dependent with a clear reason.
- `verify_commands` — shell commands run in the workspace before commit. Any
  non-zero exit fails verification and retries per `retries`.
- `verify`, `commit_required` — policy switches. A missing required commit is
  distinct from a verification failure.
- `harness` — `opencode` (default), `stub` (deterministic smoke/test adapter),
  or an installed extension adapter name.
- `stop_after` — boundary task id; after that task reaches a terminal state the
  batch ends cleanly before any endless phase.
- `stall_seconds` — activity-window length (not a total runtime limit; `0`
  disables detection), with `stall_policy` (`stop_process_group`, `wait`,
  `checkpoint_request`, `end_run`) and `stall_windows`.
- `lease_seconds` — lease expiry for crash/stale-lease recovery.
- `endless` — optional block with `enabled`, `model`, `repos`,
  `max_consecutive_failures`, `sleep_seconds`, `themes`,
  `snapshot_before_start`, `check_progress`, `max_rounds`.

## 4. First verified task

Safe smoke path using the deterministic stub fixture (no network, no key):

```bash
autopilot run --dry-run --tasks src/tests/fixtures/sample-tasks.yaml \
  --state-dir "$AUTOPILOT_HOME"
autopilot run --tasks src/tests/fixtures/sample-tasks.yaml \
  --state-dir "$AUTOPILOT_HOME"
```

The sample fixture has three tasks: two pass verification and the third fails
intentionally, so a real run exits `1` (partial failure) and leaves a clear
blocked/error state in `$AUTOPILOT_HOME/state.json` and
`$AUTOPILOT_HOME/ledger.jsonl`.

Then run your own list:

```bash
autopilot run --tasks tasks.yaml --state-dir "$AUTOPILOT_HOME"
```

Exit codes: `0` completed, `1` partial failure/blocked, `2` configuration
error, `3` cost stop, `4` STOP, `5` other error (including stalled).

## 5. Terminal operator view (TUI)

```bash
autopilot tui --state-dir "$AUTOPILOT_HOME"
```

Views: `1` Batch/Queue, `2` Live Ledger, `3` Run & Cost, `4` Provider Status,
`5` Status. `Tab`/`Shift-Tab` cycles; `j`/`k`/arrows move; `Enter` opens detail;
`Esc` backs out; `?` toggles help; `q` quits. Controls: `s` graceful STOP, `b`
emergency cost brake, `r` requeue a stalled task. Every control goes through the
same policy engine as the CLI. No web server or GUI is required.

For non-interactive environments:

```bash
autopilot tui --state-dir "$AUTOPILOT_HOME" --export-snapshot
autopilot tui --state-dir "$AUTOPILOT_HOME" --view cost --export-snapshot
```

## 6. Verify the installation

```bash
bin/autopilot-check
PYTHONPATH=src python3 -m unittest discover -s src/tests
```

`bin/autopilot-check` prints `GATE: ALL GREEN` when the lockfile, supervision
config, unit suite, CLI smoke, state assertions, watchdog, health endpoint,
console entry point, TUI snapshot, and install dry-run all pass. Users and CI run the same gate.
