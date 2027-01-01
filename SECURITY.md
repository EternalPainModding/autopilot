<!-- SPDX-License-Identifier: Apache-2.0 -->
# Security Policy

## Supported versions

| Version | Supported |
|---------|-----------|
| 0.2.x   | yes       |

## Reporting a vulnerability

This is a private repository. Report security issues privately to the
repository owner (for example via a GitHub security advisory or direct
message), not in a public issue. Include:

- affected version and component,
- reproduction steps or a proof of concept,
- impact assessment,
- any suggested fix.

Do not include real API keys, tokens, or personal data in the report.

## Security model (summary)

- **Secrets are environment-only.** Provider and profile files reference
  environment variable names (`api_key_env`, `headers_env`, `{env:NAME}`),
  never inline key values. Resolved values are not persisted into
  `state.json` or the ledger.
- **Least-privilege child environments.** The OpenCode harness and verify
  commands receive a minimal allowlisted environment; provider environment
  variable names explicitly named by the provider registry are forwarded to
  the harness, while unrelated process secrets are withheld.
- **Redaction.** Harness output, ledger messages, alerts, and errors are
  scrubbed for common secret shapes before leaving their boundary.
- **Fail-closed verification.** `verify: true` with no `verify_commands` is a
  hard failure unless verification is explicitly disabled (`verify: false` or
  `AUTOPILOT_REQUIRE_VERIFY=0`).
- **Git safety.** Tasks refuse protected baseline branches (`main`/`master`)
  unless `AUTOPILOT_ALLOW_PROTECTED_BRANCH=1`, check out or create
  `task.branch`, commit only task-owned paths (never blind `git add -A`), and
  exclude the state directory. Push requires explicit opt-in, never force-pushes,
  and a push failure is a non-success run outcome.
- **STOP is cooperative.** `autopilot stop` blocks new claims and marks queued
  tasks stopped, but the active task runs to completion and can commit. There
  is no forced-abort control in this release.
- **Dependency pinning.** Runtime dependencies are pinned with SHA-256 hashes
  in `src/requirements.lock`; `bin/autopilot-check` verifies the lockfile.

## Out of scope / known limits

- Verification commands are user-defined and may be incomplete.
- Autopilot does not sandbox untrusted repositories or agent output; run it
  with scoped credentials and review commits/pushes.
- Provider endpoints and keys are configured in OpenCode itself; Autopilot's
  provider registry is metadata/status only.
