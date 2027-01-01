<!-- SPDX-License-Identifier: Apache-2.0 -->

> **Internal engineering document.** Not a user-facing guide; see README.md and docs/PRODUCT_*.md.
# Clean-environment verification (WS-7 / WS-12)

Date: 2027-01-01
Result: **PASS** (all steps exit 0; simulated crash recovered; uninstall clean
and state preserved).

> **Historical scope:** the clean-environment procedure below was executed for
> v0.2.0 (the install output recorded `autopilot-0.2.0`). The current release is
> v0.2.1; its validation evidence is in `src/RELEASE_READINESS.md` (386-test
> suite and 15-step gate).

## Environment

- Container runtime check: `docker info` exited `1` (no daemon available) and
  `podman` was not installed, so the documented container-equivalent was used:
  an isolated fresh directory containing a clean checkout (no `.git`, no
  `.venv`, no `__pycache__`, no egg-info), a fresh `HOME`, `XDG_CONFIG_HOME`,
  `AUTOPILOT_HOME`, and a freshly created virtualenv with no prior state.
- Python: system `python3` 3.14.9 (Python 3.11+ requirement enforced by
  installer); `systemctl` was not present on this host, so systemd units were
  rendered/installed into an isolated `--unit-dir` and verified as files (the
  optional `systemctl --user daemon-reload` was skipped by the installer).
- Network access was used only by `pip` to resolve the hashed lock from the
  package index; no author services, keys, or personal paths were involved.

## Exact commands (with placeholders)

```bash
SRC=<path-to-checkout>
CLEAN_DIR="$(mktemp -d)"
mkdir -p "$CLEAN_DIR/repo" "$CLEAN_DIR/home" "$CLEAN_DIR/config" \
  "$CLEAN_DIR/state" "$CLEAN_DIR/systemd-user"
tar -C "$SRC" --exclude=.git --exclude=.venv --exclude='__pycache__' \
  --exclude='*.egg-info' -cf - . | tar -C "$CLEAN_DIR/repo" -xf -

export HOME="$CLEAN_DIR/home"
export XDG_CONFIG_HOME="$CLEAN_DIR/config"
export AUTOPILOT_HOME="$CLEAN_DIR/state"
unset PYTHONPATH
cd "$CLEAN_DIR/repo"

# tasks used for the live crash simulation (stub harness, no network)
cat > "$CLEAN_DIR/tasks.yaml" <<EOF
version: 2
defaults:
  repo: $CLEAN_DIR/repo
  branch: experimental
  model: provider-a/model-a
  harness: stub
  commit_required: false
  verify: false
  retries: 0
  stall_seconds: 30
tasks:
  - id: t1
    title: Clean environment supervised task
    prompt: hold the supervisor open for crash simulation
    stub_delay_seconds: 30
EOF

# 1. install (fresh venv, hashed lock, rendered systemd user units)
./src/install.sh --venv "$CLEAN_DIR/repo/.venv" --home "$AUTOPILOT_HOME" \
  --tasks "$CLEAN_DIR/tasks.yaml" --with-systemd \
  --unit-dir "$CLEAN_DIR/systemd-user"

# 2. release gate (same gate as local/CI)
bin/autopilot-check

# 3. first dry-run
.venv/bin/autopilot run --dry-run \
  --tasks src/tests/fixtures/sample-tasks.yaml \
  --state-dir "$CLEAN_DIR/dry-state"

# 4. live supervisor + watchdog healthy check
setsid .venv/bin/autopilot run --tasks "$CLEAN_DIR/tasks.yaml" \
  --state-dir "$AUTOPILOT_HOME" >"$CLEAN_DIR/live1.log" 2>&1 &
LIVE_PID=$!
# wait until state.json has current_task=t1 and supervisor.pid exists
bin/autopilot-watchdog.sh --check --state-dir "$AUTOPILOT_HOME" \
  --log-file "$AUTOPILOT_HOME/logs/watchdog.log"

# 5. simulate crash (kill the supervisor process group)
kill -KILL -- "-$LIVE_PID"
wait "$LIVE_PID" 2>/dev/null || true
bin/autopilot-watchdog.sh --check --state-dir "$AUTOPILOT_HOME" \
  --log-file "$AUTOPILOT_HOME/logs/watchdog.log"

# 6. watchdog --fix restarts a new PID-safe leader
bin/autopilot-watchdog.sh --fix --state-dir "$AUTOPILOT_HOME" \
  --tasks "$CLEAN_DIR/tasks.yaml" --startup-wait 1.0 \
  --log-file "$AUTOPILOT_HOME/logs/watchdog.log"
# verify new PID != old PID, ledger events, and crash alert
kill -KILL -- "-$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["pid"])' "$AUTOPILOT_HOME/supervisor.pid")" 2>/dev/null || true

# 7. uninstall clean while preserving user state
./src/uninstall.sh --venv "$CLEAN_DIR/repo/.venv" \
  --unit-dir "$CLEAN_DIR/systemd-user"
test ! -e "$CLEAN_DIR/repo/.venv"
test ! -e "$CLEAN_DIR/systemd-user/autopilot.service"
test ! -e "$CLEAN_DIR/systemd-user/autopilot-watchdog.service"
test ! -e "$CLEAN_DIR/systemd-user/autopilot-watchdog.timer"
test -f "$AUTOPILOT_HOME/state.json"
test -f "$AUTOPILOT_HOME/ledger.jsonl"
```

## Results

| Step | Exit code | Observed result |
|------|-----------|-----------------|
| Runtime availability | `docker info` = 1; `podman` absent | Container-equivalent isolated dir + fresh venv used |
| 1. `src/install.sh` (fresh venv + lock + systemd) | `0` | Created `.venv`; installed `pyyaml==6.0.4`, `textual==8.2.8` and 8 transitives from `src/requirements.lock` with `--require-hashes`; installed editable `autopilot-0.2.0` (the version at the time of this run) with `--no-deps`; rendered `autopilot.service`, `autopilot-watchdog.service`, `autopilot-watchdog.timer`; created `$AUTOPILOT_HOME/logs`; printed `post-install check ok` and `Done. Secrets/config were never touched.` |
| 2. `bin/autopilot-check` | `0` | All 15 steps `OK` (`import`, `lockfile`, `supervision-config`, `unit`, `cli-help`, `cli-dryrun`, `cli-run`, `state-assert`, `watchdog-check`, `health-endpoint`, `check-list`, `check-only`, `console-bin`, `tui-snap`, `install-dryrun`); printed `GATE: ALL GREEN` |
| 3. First dry-run | `0` | Printed `tasks=3 file=src/tests/fixtures/sample-tasks.yaml mode=dry-run`, `stop_after=t3`, `t1: ready`, `t2: pending`, `t3: pending` |
| 4. Live supervisor + `watchdog --check` | `0` | `watchdog action=check health=running healthy=True stopped=False issues=- detail=task active: t1` |
| 5. Simulated crash + `watchdog --check` | `1` (expected unhealthy) | `watchdog action=check health=degraded healthy=False stopped=False issues=stale_supervisor_pid,degraded` |
| 6. `watchdog --fix` | `0` | `watchdog action=restarted health=running healthy=True ... detail=restarted supervisor pid=<new-pid>`; new PID differed from `<old-pid>`; ledger contained `watchdog_stale_pid_cleared`, `stale_lease_recovered`, `watchdog_restart`; `alerts.jsonl` contained a `crash` alert |
| 7. `src/uninstall.sh` | `0` | Removed `.venv` and all three generated unit files; preserved `state.json` and `ledger.jsonl` under `$AUTOPILOT_HOME`; printed `Done. User data under $AUTOPILOT_HOME and secrets were never touched.` |

## Additional verification (repository checkout)

- `bin/autopilot-check` on the working checkout: `GATE: ALL GREEN` (all 15
  steps including `lockfile`, `supervision-config`, and product-path
  `console-bin`/`tui-snap`).
- `PYTHONPATH=src python3 -m unittest discover -s src/tests`: 386 tests,
  `OK` (21 explicit skips for optional Textual tests on the system interpreter
  without Textual; the full `.venv` run executes them and also passes).
- `PYTHONPATH=src .venv/bin/python -m unittest discover -s src/tests`:
  386 tests, `OK` (zero failures/errors/skips with pinned Textual installed).
- `src/install.sh --dry-run` verified CLI without creating venv/state; unit
  tests cover uninstall preserving state and STOP files.
- R7 clean-env smoke (working checkout, placeholder state fixture):
  `src/install.sh --dry-run` -> exit `0` (`post-install check ok`,
  `supervision_config=<checkout>/config/supervision.json`);
  `bin/autopilot-watchdog.sh --check --state-dir <fixture>` on an idle
  `state.json` fixture -> exit `0` (`health=idle healthy=True`); health default
  bind comes from `config/supervision.json` (`127.0.0.1:18765`, not a common
  dev/proxy port).
