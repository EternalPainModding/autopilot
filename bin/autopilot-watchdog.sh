#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# bin/autopilot-watchdog.sh - neutral watchdog (--check/--fix/--loop).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [ -x "$ROOT/.venv/bin/python" ]; then
  PY="$ROOT/.venv/bin/python"
else
  PY="${PYTHON:-python3}"
fi
export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
exec "$PY" -m autopilot.supervision.watchdog "$@"
