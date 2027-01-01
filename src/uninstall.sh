#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Clean-room product uninstaller: removes optional systemd user units and the
# project virtualenv. Never touches user data under $AUTOPILOT_HOME or secrets.
set -euo pipefail

DRY_RUN=0
KEEP_VENV=0
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="${AUTOPILOT_VENV:-$ROOT/.venv}"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

log() { printf '[uninstall] %s\n' "$*"; }

usage() {
  cat <<'USAGE'
Usage: src/uninstall.sh [options]

  --dry-run        Print what would be removed; delete nothing.
  --venv DIR       Virtualenv path (default: <repo>/.venv).
  --unit-dir DIR   systemd user unit directory.
  --keep-venv      Keep the virtualenv.
  -h, --help       Show this help.

Removes only autopilot.service, autopilot-watchdog.service,
autopilot-watchdog.timer, and the project venv. Never touches state, ledger,
logs, STOP, tasks, secrets, or user repositories.
USAGE
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY_RUN=1 ;;
    --keep-venv) KEEP_VENV=1 ;;
    --venv)
      shift; VENV="${1:-}"; [[ -n "$VENV" ]] || { echo "uninstall.sh: --venv requires a path" >&2; exit 2; }
      ;;
    --unit-dir)
      shift; UNIT_DIR="${1:-}"; [[ -n "$UNIT_DIR" ]] || { echo "uninstall.sh: --unit-dir requires a path" >&2; exit 2; }
      ;;
    -h|--help) usage; exit 0 ;;
    *) echo "uninstall.sh: unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
  shift
done

run() {
  if [[ "$DRY_RUN" -eq 1 ]]; then
    log "dry-run: $*"
  else
    log "+ $*"
    "$@"
  fi
}

log "repo: $ROOT dry_run=$DRY_RUN"

for name in autopilot.service autopilot-watchdog.service autopilot-watchdog.timer; do
  target="$UNIT_DIR/$name"
  if [[ -e "$target" || -L "$target" ]]; then
    run rm -f "$target"
  else
    log "absent (skipped): $target"
  fi
done
if command -v systemctl >/dev/null 2>&1 && [[ "$DRY_RUN" -eq 0 ]]; then
  systemctl --user daemon-reload >/dev/null 2>&1 || log "systemctl --user daemon-reload skipped"
fi

if [[ "$KEEP_VENV" -eq 1 ]]; then
  log "venv kept (--keep-venv): $VENV"
else
  resolve_target() {
    local target="$1"
    if [[ -d "$target" ]]; then
      (cd -P "$target" 2>/dev/null && pwd)
      return
    fi
    local parent base
    parent="$(dirname "$target")"
    base="$(basename "$target")"
    if [[ -d "$parent" ]]; then
      local resolved_parent
      resolved_parent="$(cd -P "$parent" 2>/dev/null && pwd)"
      if [[ -n "$resolved_parent" ]]; then
        printf '%s/%s\n' "$resolved_parent" "$base"
        return
      fi
    fi
    printf '%s\n' "$target"
  }
  ROOT_P="$(cd -P "$ROOT" 2>/dev/null && pwd)"
  HOME_P=""
  if [[ -n "${HOME:-}" ]]; then
    HOME_P="$(resolve_target "$HOME")"
  fi
  VENV_ABS="$(resolve_target "$VENV")"
  dangerous=0
  if [[ -z "$VENV" || -z "$VENV_ABS" || "$VENV_ABS" == "/" || "$VENV_ABS" == "." || "$VENV_ABS" == ".." ]]; then
    dangerous=1
  elif [[ "$VENV_ABS" =~ ^/[^/]+$ ]]; then
    dangerous=1
  elif [[ "$VENV_ABS" == "$ROOT_P" || "$ROOT_P" == "$VENV_ABS"/* ]]; then
    dangerous=1
  elif [[ -n "$HOME_P" && ( "$VENV_ABS" == "$HOME_P" || "$HOME_P" == "$VENV_ABS"/* ) ]]; then
    dangerous=1
  fi
  if [[ "$dangerous" -eq 1 ]]; then
    echo "uninstall.sh: refusing dangerous venv target: $VENV" >&2
    exit 1
  fi
  if [[ -e "$VENV" || -L "$VENV" ]]; then
    run rm -rf "$VENV"
  else
    log "absent (skipped): $VENV"
  fi
fi
log "Done. User data under \$AUTOPILOT_HOME and secrets were never touched."
