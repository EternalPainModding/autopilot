<!-- SPDX-License-Identifier: Apache-2.0 -->
# Autopilot — Product Roadmap

Forward-looking milestone scope for the Autopilot product. This file is the
durable home for future milestones — recorded in the repo (persistent, in git,
loadable as context), per project convention.
Release notes live in `src/CHANGELOG.md`; internal current-release status and
evidence live in `src/RELEASE_READINESS.md`. The 0.2 build spec is
`docs/PRODUCT_PLAN.md`.

## 0.2.1 — current (review-fix release)

Fixes all findings from three independent adversarial reviews: git safety
(protected branch refusal, task-branch checkout, task-owned staging, state-dir
exclusion), fail-closed verification, honest BYOK/provider ownership and env
allowlisting, non-bricking cost caps, first-run/opencode preflight and
`.venv/bin/autopilot` docs, recovery (`autopilot retry`), atomic STOP state,
push-failure exit semantics, and an honest GitHub page/status page.

## 0.2 — prior release (v0.2)

Terminal-first, provider-agnostic coding-agent orchestration:

- Headless runner + TUI operator view (studio palette, keypress-switchable
  views, responsive layout, WCAG-aware color, ASCII fallback).
- BYOK / env-only secrets, provider registry, model profiles, fallback chains
  (quota/credit → fallback; auth/config → fail-fast), cost guards.
- Supervision: neutral PID-safe watchdog, systemd/cron modes, local health
  endpoint, alerting with dedupe.
- `install.sh` / `uninstall.sh`, hashed dependency lockfile, 15-step release
  gate (`bin/autopilot-check` / `autopilot check`).
- DoD (plan §15): 11/12 items verified with evidence; the only open item is the
  independent second-user clean-machine validation (the human gate before a
  public release).
- Version `0.2.0` (superseded by 0.2.1). Tagged `v0.2` in the public
  repository; release announcement pending second-user validation.

## 0.3 — milestone (FUTURE; not current scope)

**Goal: full modularity + addon support — Autopilot is community-easy to extend.**

- A stable **addon / extension API** so the community can extend Autopilot
  without forking: harness adapters, provider backends, monitors/dashboards,
  supervisors, and other operator surfaces.
- Builds on the existing modular architecture — inward-only `src/` boundaries,
  the harness-adapter interface, the provider registry, the harness factory.
  0.3 adds the public extension surface on top; **no rewrite**.
- Candidate addon ecosystems (deferred ideas that fit here):
  - An **assistant-surface addon** to monitor/control Autopilot from external
    assistant or chat surfaces.
  - **Mobile/desktop monitoring** views as addons (read-only state/ledger
    projection), delivered over the extension API instead of a built-in
    dashboard.
- Community-friendliness: documented extension points, worked examples, and a
  plugin contract with tests — so anyone can extend it.

Status: **Ziel für die Zukunft** — recorded here (repo, persistent) instead of
agent memory. Not scheduled; 0.2.x ships first.

## Later / backlog

- (to be shaped when 0.3 approaches)