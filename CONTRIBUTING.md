<!-- SPDX-License-Identifier: Apache-2.0 -->
# Contributing to Autopilot

Thanks for helping improve Autopilot. This repository is currently a private
project; open changes against `main` and keep the scope focused.

## Development setup

Prerequisites: Linux, WSL2, or a container with `bash`, `git`, Python 3.11+,
and (for real runs) the OpenCode CLI (`opencode --version` or
`AUTOPILOT_OPENCODE_BIN`). Tests and demos use the deterministic `stub`
harness and need no network or provider key.

```bash
export AUTOPILOT_HOME="$PWD/.autopilot-state"
./src/install.sh --dry-run
./src/install.sh
```

Use the installed console script explicitly (`.venv/bin/autopilot`) or activate
the virtualenv (`source .venv/bin/activate`).

## Tests and release gate

```bash
PYTHONPATH=src .venv/bin/python -m unittest discover -s src/tests
bin/autopilot-check
```

- The suite is standard-library `unittest` (not pytest). Run it from `.venv`
  so the pinned Textual dependency is present; a system Python without Textual
  skips the optional Textual tests.
- `bin/autopilot-check` prints `GATE: ALL GREEN` when the lockfile,
  supervision config, unit suite, CLI/watchdog/health smoke, TUI snapshot, and
  install dry-run all pass. CI runs the same gate plus a clean-container
  quickstart job.
- Add regression tests under `src/tests/` for every behavior change. Do not
  weaken assertions or skip failing tests to hide bugs.

## Conventions

- **License:** Apache-2.0. New source files carry
  `SPDX-License-Identifier: Apache-2.0`.
- **Python:** 3.11+, `src/` layout, stdlib first. Runtime dependencies are
  pinned in `pyproject.toml` and `src/requirements.lock`; update both together
  and regenerate hashes.
- **Import boundaries:** keep layers inward-only (`core` <- `providers`/`harness`,
  `core` <- `supervision`; TUI reads state/ledger projections only). See
  `src/tests/test_import_boundaries.py`.
- **Secrets:** environment-only. Never commit keys, `.env` files, tokens, or
  resolved `{env:NAME}` values in state/ledger/logs. Child processes receive a
  minimal allowlisted environment.
- **Git safety:** never use blind `git add -A` in product code. Tasks run on a
  non-protected branch and only task-owned paths are committed.
- **Docs:** keep `README.md` and `README.de.md` in sync, including the language
  switcher. Update `docs/PRODUCT_*.md` when behavior changes.
- **Commits:** conventional-commit style (`fix(scope): ...`, `docs: ...`).

## Reporting bugs and security issues

- Bugs: include reproduction steps, expected vs actual behavior, and relevant
  non-secret output. Never paste API keys or resolved secrets.
- Security: follow [SECURITY.md](SECURITY.md) instead of opening a public
  issue with exploit details.
