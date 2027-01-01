#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Clean-room product installer: .venv, editable pip install, optional systemd
# user units, and a post-install CLI verification. Never touches secrets.
set -euo pipefail

DRY_RUN=0
WITH_SYSTEMD=0
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="${AUTOPILOT_VENV:-$ROOT/.venv}"
AUTOPILOT_HOME_DIR="${AUTOPILOT_HOME:-$HOME/.local/state/autopilot}"
TASKS_FILE="${AUTOPILOT_TASKS:-$AUTOPILOT_HOME_DIR/tasks.yaml}"
TASKS_EXPLICIT=0
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
PYTHON_BIN="${PYTHON:-python3}"
SUPERVISION_CONFIG="${AUTOPILOT_SUPERVISION_CONFIG:-$ROOT/config/supervision.json}"

log() { printf '[install] %s\n' "$*"; }

usage() {
  cat <<'USAGE'
Usage: src/install.sh [options]

  --dry-run           Print planned actions; verify CLI without installing.
  --with-systemd      Render and install optional systemd user units.
  --venv DIR          Virtualenv path (default: <repo>/.venv).
  --home DIR          State directory (default: $AUTOPILOT_HOME or
                      $HOME/.local/state/autopilot).
  --tasks FILE        tasks.yaml path used by generated units.
  --unit-dir DIR      systemd user unit directory.
  -h, --help          Show this help.

Never touches user secrets or configuration files.
USAGE
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY_RUN=1 ;;
    --with-systemd) WITH_SYSTEMD=1 ;;
    --venv)
      shift; VENV="${1:-}"; [[ -n "$VENV" ]] || { echo "install.sh: --venv requires a path" >&2; exit 2; }
      ;;
    --home)
      shift; AUTOPILOT_HOME_DIR="${1:-}"; [[ -n "$AUTOPILOT_HOME_DIR" ]] || { echo "install.sh: --home requires a path" >&2; exit 2; }
      if [[ "$TASKS_EXPLICIT" -eq 0 ]]; then
        TASKS_FILE="${AUTOPILOT_TASKS:-$AUTOPILOT_HOME_DIR/tasks.yaml}"
      fi
      ;;
    --tasks)
      shift; TASKS_FILE="${1:-}"; [[ -n "$TASKS_FILE" ]] || { echo "install.sh: --tasks requires a path" >&2; exit 2; }
      TASKS_EXPLICIT=1
      ;;
    --unit-dir)
      shift; UNIT_DIR="${1:-}"; [[ -n "$UNIT_DIR" ]] || { echo "install.sh: --unit-dir requires a path" >&2; exit 2; }
      ;;
    -h|--help) usage; exit 0 ;;
    *) echo "install.sh: unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
  shift
done

if [[ "$PYTHON_BIN" == */* ]]; then
  if [[ ! -x "$PYTHON_BIN" ]]; then
    echo "install.sh: python3 is required" >&2
    exit 2
  fi
elif ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "install.sh: python3 is required" >&2
  exit 2
fi
"$PYTHON_BIN" - <<'PY'
import sys
if sys.version_info < (3, 11):
    raise SystemExit("install.sh: Python 3.11+ is required")
PY

# First-run preflight: OpenCode is the default harness runtime.
OPENCODE_BIN="${AUTOPILOT_OPENCODE_BIN:-opencode}"
opencode_ok=0
if [[ "$OPENCODE_BIN" == */* ]]; then
  if [[ -x "$OPENCODE_BIN" ]]; then
    opencode_ok=1
  fi
elif command -v "$OPENCODE_BIN" >/dev/null 2>&1; then
  opencode_ok=1
fi
if [[ "$opencode_ok" -eq 1 ]]; then
  opencode_version=""
  if command -v timeout >/dev/null 2>&1; then
    opencode_version="$(timeout 5 "$OPENCODE_BIN" --version 2>&1 | head -n1 || true)"
  else
    opencode_version="$("$OPENCODE_BIN" --version 2>&1 | head -n1 || true)"
  fi
  log "opencode preflight: ok ($OPENCODE_BIN${opencode_version:+: $opencode_version})"
else
  log "opencode preflight: WARN opencode not found ($OPENCODE_BIN)"
  log "  install OpenCode (so 'opencode --version' works) or set AUTOPILOT_OPENCODE_BIN;"
  log "  the deterministic stub harness and dry-run smoke work without it."
fi

render_unit() {
  local template="$1" dest="$2"
  "$PYTHON_BIN" - "$template" "$dest" \
    "$AUTOPILOT_HOME_DIR" "$VENV/bin/autopilot" \
    "$ROOT/bin/autopilot-watchdog.sh" "$TASKS_FILE" "$ROOT" \
    "$SUPERVISION_CONFIG" <<'PY'
import json
import sys
from pathlib import Path
template, dest, home, ap_bin, watchdog, tasks, workdir, config = sys.argv[1:9]
text = Path(template).read_text(encoding="utf-8")
interval = "300s"
try:
    data = json.loads(Path(config).read_text(encoding="utf-8"))
    watchdog_cfg = data.get("watchdog") if isinstance(data, dict) else {}
    if isinstance(watchdog_cfg, dict):
        raw = watchdog_cfg.get(
            "interval_seconds",
            watchdog_cfg.get(
                "loop_interval_seconds", watchdog_cfg.get("check_interval_seconds")
            ),
        )
        if raw is not None:
            interval = f"{int(round(float(raw)))}s"
except Exception:
    pass
for key, value in {
    "@AUTOPILOT_HOME@": home,
    "@AUTOPILOT_BIN@": ap_bin,
    "@WATCHDOG_BIN@": watchdog,
    "@TASKS_FILE@": tasks,
    "@WORKDIR@": workdir,
    "@WATCHDOG_INTERVAL@": interval,
}.items():
    text = text.replace(key, value)
Path(dest).write_text(text, encoding="utf-8")
PY
}

log "repo: $ROOT"
log "dry_run=$DRY_RUN venv=$VENV home=$AUTOPILOT_HOME_DIR"
log "supervision_config=$SUPERVISION_CONFIG"

if [[ "$DRY_RUN" -eq 1 ]]; then
  log "dry-run: would create/use venv $VENV"
  if [[ -f "$ROOT/src/requirements.lock" ]]; then
    log "dry-run: would install pinned deps from $ROOT/src/requirements.lock (--require-hashes)"
    log "dry-run: would run $VENV/bin/python -m pip install --no-deps -e $ROOT"
  else
    log "dry-run: would run $VENV/bin/python -m pip install -e $ROOT"
  fi
  log "dry-run: would create state/log directories under $AUTOPILOT_HOME_DIR"
  if [[ "$WITH_SYSTEMD" -eq 1 ]]; then
    log "dry-run: would render systemd user units into $UNIT_DIR"
  else
    log "dry-run: systemd units not requested (--with-systemd)"
  fi
else
  if [[ -e "$VENV" && ! -d "$VENV" ]]; then
    echo "install.sh: venv path is not a directory: $VENV" >&2
    exit 2
  fi
  if [[ -d "$VENV" && -x "$VENV/bin/python" ]]; then
    if [[ ! -f "$VENV/pyvenv.cfg" ]]; then
      echo "install.sh: refusing to reuse non-virtualenv directory: $VENV" >&2
      exit 2
    fi
    log "using existing virtualenv: $VENV"
    if ! "$VENV/bin/python" -m pip --version >/dev/null 2>&1; then
      echo "install.sh: existing virtualenv has no working pip: $VENV" >&2
      exit 2
    fi
  elif [[ -d "$VENV" && -f "$VENV/pyvenv.cfg" ]]; then
    echo "install.sh: existing virtualenv is incomplete: $VENV" >&2
    exit 2
  elif [[ -d "$VENV" && -n "$(ls -A "$VENV" 2>/dev/null)" ]]; then
    echo "install.sh: refusing to create virtualenv in non-empty directory: $VENV" >&2
    exit 2
  else
    log "creating virtualenv: $VENV"
    "$PYTHON_BIN" -m venv "$VENV"
  fi
  if [[ -f "$ROOT/src/requirements.lock" ]]; then
    log "installing pinned dependencies from lock: $ROOT/src/requirements.lock"
    "$VENV/bin/python" -m pip install --require-hashes -r "$ROOT/src/requirements.lock"
    log "installing product (editable, no dependency re-resolution): $ROOT"
    "$VENV/bin/python" -m pip install --no-deps -e "$ROOT"
  else
    log "installing product (editable): $ROOT"
    "$VENV/bin/python" -m pip install -e "$ROOT"
  fi
  mkdir -p "$AUTOPILOT_HOME_DIR/logs"
  log "state directory ready: $AUTOPILOT_HOME_DIR"
  if [[ "$WITH_SYSTEMD" -eq 1 ]]; then
    mkdir -p "$UNIT_DIR"
    template_dir="$ROOT/src/packaging/systemd"
    for name in autopilot.service autopilot-watchdog.service autopilot-watchdog.timer; do
      render_unit "$template_dir/${name}.in" "$UNIT_DIR/$name"
      log "installed unit: $UNIT_DIR/$name"
    done
    if command -v systemctl >/dev/null 2>&1; then
      systemctl --user daemon-reload >/dev/null 2>&1 || log "systemctl --user daemon-reload skipped"
    fi
    log "enable units when ready: systemctl --user enable --now autopilot.service autopilot-watchdog.timer"
  fi
fi

# Post-install verification (also used by --dry-run without installing).
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
if [[ -x "$VENV/bin/autopilot" && -x "$VENV/bin/python" ]]; then
  CLI=("$VENV/bin/autopilot")
  CHECK_PY="$VENV/bin/python"
else
  export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
  CLI=("$PYTHON_BIN" -m autopilot.cli.main)
  CHECK_PY="$PYTHON_BIN"
fi
"${CLI[@]}" --help >/dev/null
"${CLI[@]}" --version >/dev/null
if "$CHECK_PY" -c 'import yaml' >/dev/null 2>&1; then
  "${CLI[@]}" run --dry-run --tasks "$ROOT/src/tests/fixtures/sample-tasks.yaml" --state-dir "$TMP/dry-state" >/dev/null
else
  log "dry-run check: PyYAML unavailable in $CHECK_PY; skipped tasks dry-run (full install provides it)"
fi
log "post-install check ok"
log "Done. Secrets/config were never touched."
