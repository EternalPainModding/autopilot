<!-- SPDX-License-Identifier: Apache-2.0 -->
# Autopilot — Master Product Plan

## 1. Vision & Positioning

Autopilot is a self-hosted, provider-agnostic orchestration tool that drives coding agents through work a user describes as tasks. It runs an agent—OpenCode by default (the only real harness shipped in v0.2.1; `stub` is for tests/demos)—against a user’s repository, verifies the result with user-defined commands, commits verified work, pushes only under explicit policy, and moves to the next task. It supports batch mode over a fixed task list and endless mode for rounds of self-chosen work, with persistent state, a ledger, cost controls, and a terminal operator view (TUI). It is designed to run on an ordinary Linux machine with `bash`, `git`, `python3` (3.11+), optional dependencies, and—for real runs—the OpenCode CLI configured with an OpenAI-compatible or other supported provider endpoint. No cloud account, no hosted control plane, no specific machine, and no built-in account system are required. The default real harness requires the OpenCode CLI runtime to be installed locally (or a future harness adapter); there is no hosted vendor service.

One-paragraph pitch: Autopilot turns a repository and a task list into a supervised, verifiable, cost-aware loop in which a coding agent proposes or performs changes, the user’s verification commands decide whether work is acceptable, and Autopilot commits and advances only when the policy says so—while the user keeps the keys, the repository, the runtime, and the stop button.

Who it is for: developers and maintainers who want repeatable agent-driven work on their own repositories; small teams that want a shared task queue without a hosted control plane; CI or local automation users who need headless, batch, or endless agent rounds; and anyone who prefers self-hosted, BYOK operation over a managed agent service. The primary user is technically capable enough to configure an agent harness, define verification commands, and supervise pushes, but should not need to become a platform engineer.

What it is NOT: Autopilot is not a cloud service, hosted agent platform, IDE, model provider, or replacement for human review or security approval, and it does not guarantee that generated code is correct, secure, or desirable. Its positioning is operational: the local loop between a task registry, an agent harness, verification policy, and a commit boundary. It should feel like a dependable utility—configure once, describe work, execute under inspectable rules, and retain the audit trail—while preserving human control over risky actions.

## 2. Scope & Non-Goals

In scope for the v0.2 release:

- Driving one or more coding agents through an explicit task list on one or more repositories.
- Batch mode over a fixed task list, including ordering, dependencies, retries, and a stop-after limit.
- Endless mode with theme rotation, persistent endless memory, pre-start snapshots, progress checks, and a failure limit that ends the current phase.
- A task registry in `tasks.yaml` v2 with per-task and default settings.
- Verification gates before commit, including user-defined commands and optional verification policy per task.
- Commit and push behavior governed by policy, with no force-push, explicit opt-in push, and no pre-push gate (the verify gate runs before commit).
- Cost visibility and cost guards, including a hard per-task cap enforced on reported cost (no prepaid-balance check is implemented in v0.2.1).
- Model fallback chains when the user configures them (there is no shipped default chain).
- Stall detection based on CPU activity windows rather than wall-clock time limits.
- Auto-synchronization of uncommitted model work between tasks when policy allows. **Status: design target, not implemented in v0.2.1.**
- STOP semantics that prevent new work and stop the run gracefully after the active task finishes (cooperative; no forced abort in v0.2.1).
- Crash-tolerant state handling and recovery from malformed or partially written state.
- A terminal-first operator experience: the whole program runs in the terminal like OpenCode; the dashboard is a TUI view switchable by keypress (panels for batch/queue, live ledger, run-and-cost, provider status, and STOP controls), with headless/CI mode for non-interactive runs.
- A neutral watchdog script with `--check`, `--fix`, and `--loop` behavior, plus systemd user service/timer units and cron mode.
- A provider metadata layer (registry and model profiles) plus OpenCode-owned provider connectivity (OpenAI-compatible endpoints, local servers, and gateways configured in OpenCode).
- A harness abstraction with OpenCode as the default real harness, a deterministic `stub` harness for tests/demos, and an adapter interface for additional harnesses (implemented in code and registered in the harness factory; no plugin loader or third-party adapter is shipped).
- Headless and CI usage with deterministic exit codes and no dependence on an interactive terminal.

Non-goals:

- Autopilot is not a hosted service, a cloud account system, or a multi-tenant SaaS product.
- It is not an IDE, editor plugin, code-review platform, or general workflow engine.
- It is not a model provider, model host, or replacement for endpoint providers.
- Not a web application: a browser dashboard and desktop widget are out of scope. The terminal TUI is the operator surface.
- It does not guarantee correctness, security, or maintainability of generated code; verification is user-defined and may be incomplete.
- It does not replace human review, release approval, secrets management, or repository-level access control.
- It does not embed a vendor runtime; the configured harness (OpenCode by default) is an external CLI requirement for real runs.
- It does not include built-in user accounts, team administration, billing, or a hosted dashboard.
- It does not promise unlimited autonomy; cost caps, STOP files, verification gates, and push policy remain explicit controls.
- It does not implement model providers itself; provider compatibility is owned by the configured harness (OpenCode by default), and Autopilot's registry is metadata/status only.

Assumption: the primary deployment target is a Linux workstation or small server with `bash`, `python3`, and network access to an LLM endpoint. Windows and macOS are supported for development and limited operation only where the documented prerequisites and path assumptions hold.

## 3. Product Principles

Self-hosted first: Autopilot runs on the user’s machine or infrastructure. The default deployment does not require a vendor account, a hosted control plane, or a cloud service. Any optional hosted component must remain optional and must not be required for core operation.

Provider-agnostic: the same task workflow should run against different endpoints and models through configuration. Provider-specific behavior belongs in the harness/provider configuration (OpenCode by default) and model profiles, not scattered across queue logic; Autopilot's provider registry remains metadata/status.

BYOK default: bring-your-own-keys is the default and the only supported key model. There are no built-in accounts, no automatic account creation, and no requirement to route traffic through Autopilot-operated infrastructure. Secrets are supplied by the user and resolved from the runner process environment.

Zero telemetry and zero personal data: Autopilot must not phone home, collect usage data, or transmit repository contents, task text, prompts, or outputs to an operator-controlled service. Logging and telemetry are local by default; any diagnostic export is explicit and user-initiated.

User owns everything: the repository, branches, commits, keys, endpoint configuration, task definitions, verification commands, and state directories belong to the user. Autopilot operates under the user’s credentials and policy.

Safe by default: work is verified before commit when verification is required; cost is visible and bounded; push is protected; and stop controls are honored. The default posture should fail closed where ambiguity could cause irreversible repository changes.

Explicit contracts: task fields, environment variables, state files, ledger entries, exit codes, and CLI behavior must be documented and stable enough for automation.

Modular boundaries: queue logic, harness execution, provider access, verification, commit/push, state, dashboard, and supervision should be replaceable without rewriting the product core.

Clean-room provenance: concepts learned from other tools may inform design, but shipped code must have a clear license and provenance record. Copyleft code must not enter the shipped tree.

Assumption: “zero telemetry” means no outbound telemetry in the shipped default configuration. Optional user-initiated diagnostics can exist only if they are off by default, explicit, documented, and do not include repository content by default.

## 4. Capability Specification

### Batch mode

Batch mode processes a fixed task list in a defined order. The queue core, `src/autopilot/core/queue.py`, reads the v2 registry, applies defaults, resolves dependencies, and executes tasks according to the configured policy. A batch run should be reproducible from the registry plus runtime configuration: the same inputs should produce the same task order, the same retry behavior, and the same commit decisions unless state or external verification changes.

Key semantics:

- Tasks are processed in registry order unless dependency or scheduling rules require otherwise.
- A task with unmet dependencies is not started; dependency failures should surface clearly and may block dependents according to configuration.
- `retries` controls attempt behavior. Retries must be bounded and must respect cost caps and STOP conditions.
- `commit_required` determines whether the task expects a commit; absence of a required commit should be distinguishable from a failed verification.
- `stop_after` names a boundary task id: the run executes tasks up to and including that task, then exits cleanly before the endless phase starts.
- The run should emit progress, per-task results, verification output, cost estimates where available, and a final summary.
- A batch should support interruption and resumption without silently losing completed work.
- Headless CI usage should return meaningful exit codes: success, partial failure, configuration error, cost stop, and STOP are not all the same.

### Endless mode

Endless mode is for rounds of self-chosen work. It uses theme rotation, persistent endless memory, a snapshot before start, progress checks, and a maximum consecutive failure count that ends the current phase. Endless mode must remain bounded by user policy: phase limits, stop files, cost caps, and verification rules still apply.

The persistent endless memory should record what has been tried, what worked, what failed, and what constraints matter, so the next round is not a blind repeat. `snapshot_before_start` protects the working state before a phase so recovery can compare or roll back according to policy. `check_progress` determines whether the agent is producing meaningful change; if progress is absent and the failure limit is reached, the phase ends rather than looping indefinitely. Endless mode is not an invitation to remove all supervision; it is a supervised loop with explicit exit conditions.

### Task registry format

The `tasks.yaml` v2 registry is the primary task definition surface. Required and optional fields include:

- `id`: stable identifier used in logs, state, ledger entries, and dashboards.
- `title`: human-readable summary.
- `repo`: repository target or reference, resolved according to configuration.
- `branch`: branch or branch policy for the task.
- `prompt`: the work description passed to the agent.
- `model`: preferred model or model profile.
- `fallback_model`: alternate model used according to fallback policy.
- `deps`: task dependencies.
- `verify_commands`: commands that define acceptance.
- `retries`: bounded attempt count.
- `verify`: verification policy or mode.
- `commit_required`: whether a commit is required for the task to count as complete.
- `harness`: per-task harness override (`opencode` or `stub`).
- `stall_seconds`, `stall_policy`, `stall_windows`: activity-window stall settings (`0` disables detection).
- `lease_seconds`: lease expiry for stale-lease recovery.
- `stop_after`: boundary task id - the batch ends cleanly after this task, before endless mode (also accepted at the top level).

Defaults block supplies common values so tasks remain readable. Semantics must be explicit: whether a failed verification blocks dependents, whether a missing commit is an error, how fallback chains interact with cost caps, and whether uncommitted work is carried forward. The registry should remain valid YAML, human-editable, and diff-friendly.

### Verify gates

Verification gates run before commit when the task or policy requires them. A verify command should be treated as a contract: exit status, output, and timing are meaningful. The queue should capture results, show failing commands, and prevent commit when verification fails unless an explicit override policy says otherwise. Verification may include tests, lint, format checks, build commands, custom scripts, or repository-specific acceptance checks.

Verification must be separated from generation. An agent should not be able to declare success merely by producing text; the configured commands decide. Where a task does not require verification, that absence should be explicit and visible in the run summary. Verification failures should be reportable per task, per command, and per attempt, and should feed retry decisions according to policy. Verification failures never trigger model fallback (fallback is only for classified transient harness/provider failures).

### Commit/push policy

Autopilot commits verified agent work when policy requires it. Current behavior: commits are created on the checked-out/created task branch and stage only task-owned paths (unchanged pre-existing dirty/untracked files are excluded even if staged during the task, such as by a harness running `git add -A`; the state directory is always excluded); protected baseline branches (`main`/`master`) are refused unless explicitly allowed. There is no pre-push gate. Push is a separate, riskier action behind explicit opt-in policy (`AUTOPILOT_ALLOW_PUSH=1`): no force-push, no rewrites of shared history, and no push to protected branches without explicit user policy. A failed push is a non-success run outcome (exit `1`).

Commit messages and attribution should follow repository conventions and user configuration. Autopilot should distinguish between commits made by the harness, commits made by Autopilot, and commits made by the user. The ledger and state should preserve enough information to explain why a commit happened. If push fails because of divergence, permissions, or policy, the run should stop or retry according to explicit rules rather than silently changing history.

### Cost guard and caps

Cost safety has several layers. A per-task cap (`AUTOPILOT_MAX_TASK_COST_USD`) is enforced on harness-reported cost and on pre-claim estimates where available. No prepaid-balance/credit guard is implemented in v0.2.1, and there is no live mid-run termination on a cost threshold: the supervisor checks the cap before claiming a task (when an estimate exists) and after the harness reports its cost. Unknown pre-claim cost estimates are non-fatal by default (OpenCode has no reliable pre-run estimate); operators can opt into fail-closed pre-claim blocking with `AUTOPILOT_COST_CAP_REQUIRE_ESTIMATE=1`. After a cap breach, Autopilot does not retry that task with the same or another model by default; the cap is a hard stop, the task is blocked, the run reports a cost-stopped state (exit `3`), and a `cost_cap` alert is emitted. If the harness reports no cost at all, the cap cannot be enforced for that run and the unknown is recorded in the ledger. The ledger and run-and-cost card separate reported, estimated, blocked, and unknown amounts so the user is never surprised by a charge.

### Fallback chains

Per-task `model` and `fallback_model` define an ordered preference, and model profiles can supply additional defaults or chains. Fallback should apply only to eligible failures such as provider unavailability, quota or credit exhaustion, rate limits, timeouts, or model-level errors that the user has classified as retryable on another model. Authentication and configuration failures (missing or dead keys) fail fast instead of falling back: another model against broken local configuration only burns calls. This split - quota/credit = fallback-eligible, auth/config = fail-fast - is shared with section 6. It must not apply to verification failures, user STOP, cost-cap breaches, or policy violations. A fallback attempt must re-enter the full verification and commit policy; a cheaper or free model is not automatically acceptable. There is no shipped default fallback chain; fallback runs only when configured via task `fallback_model` or a profile's `fallback`. Every run records which model served the task, why the fallback occurred, and whether the final result passed verification. Fallback does not bypass per-task caps, repo guards, or push protection.

### Stall detection

Stall detection uses CPU-activity windows and harness/process activity rather than a wall-clock time limit. There is no default maximum runtime; a task that is genuinely active may continue as long as the configured activity signals show progress. If activity stops across the configured windows and the queue sees no meaningful progress or ledger event, it can flag a stall and apply the configured response: wait, request a checkpoint, stop the process group, or end the run according to policy. This is different from a timeout: the question is whether the agent is doing work, not whether too much real time has passed. Long-running but active tasks should remain possible. Stall events should include the last activity window, task state, and whether the harness or repository changed, so a human can distinguish a hung agent from a slow but productive one.

### Auto-sync

**Status: design target, not implemented in v0.2.1.** Auto-sync would handle uncommitted model work between tasks so that work is not silently lost or mixed without record. Policy must decide whether work is committed, carried as uncommitted changes, stashed, or stopped for inspection. The safe default is to preserve work and make its status explicit before starting the next task, especially when tasks touch the same repository or files. If auto-sync would create a commit, that commit must follow the same verification and commit policy as ordinary agent work. If it would push, push policy applies. If work conflicts with the next task or cannot be reconciled cleanly, Autopilot should stop and report rather than guess. The ledger should record what was synced, by what mechanism, and whether verification ran. Auto-sync is a convenience for continuity, not a license to bypass the commit boundary.

### STOP semantics

A STOP file or equivalent stop signal must be honored by both the runner and the neutral watchdog. STOP should prevent new tasks from starting and record a clear stop reason in state and the ledger. Current behavior is the graceful default: the active task completes, then the run stops. Interrupting active work (via a configured grace or process-group strategy) is a target-state, opt-in policy - mark it as such in docs and UI until it is implemented. The distinction between pause and abort should be explicit: pause may allow resumption; abort should leave the repository and state in a recoverable condition. STOP must override fallback, retries, endless-mode phase continuation, and any schedule that would otherwise start another task. In v0.2.1 STOP is cooperative: it blocks new claims and marks queued tasks stopped, but the active task runs to completion and may still verify and commit; there is no forced abort of in-flight work. The watchdog should respect STOP and should not “fix” a stopped run into an active one. STOP state should be visible in the dashboard, CLI output, and health checks so that a stopped queue is not mistaken for a healthy idle one.

### Recovery from corrupt state

Autopilot uses `state.json` for current run and task state and an append-only `ledger.jsonl` for events. Startup must sanitize or reconcile corrupt, partial, or inconsistent state rather than trusting a single file blindly. The ledger is the event history; the repository and filesystem are additional evidence. Recovery should identify what completed, what is in progress, what is uncommitted, and what verification results exist. It should quarantine unreadable state, preserve the original for inspection, and offer a repair path that does not silently discard history. If state cannot be reconciled with the repository, the run should stop before committing or pushing. Crash tolerance means the system can survive interruption at any point, but it does not mean it can invent success. Recovery reports must be deterministic enough for the runbook and dashboard.

### Terminal UI (TUI) operator view

The program is terminal-first: the whole application runs in the terminal like OpenCode, and the dashboard is a TUI view switchable by keypress. Implemented base: Textual (MIT, Python-native, TCSS layout, key-event routing, snapshot-testable, pinned at 8.2.8) - a natural fit for a python3 product and license-compatible with Apache-2.0/MIT. Interaction patterns to adopt (clean-room, from lazygit/k9s/htop): persistent multi-panel layout with numbered jumps (`1`-`5`), Tab/Shift-Tab focus cycling, a context-sensitive footer hint bar generated from the keymap, a status/mode line for transient feedback, `?` help overlay, `Esc` to back out, `q` to quit. Canonical four-region layout: header (context: repo, branch, mode), main panels (batch/queue, live ledger, run-and-cost, provider status), status line, footer key hints. Views switch by keypress; panels never move without explicit user action. Controls in the TUI (STOP, restart, cost brake) must go through the same policy engine as the CLI - no TUI-side shortcuts around verification, commit, push, or repository guards. The TUI is a read-only projection of state/ledger plus policy-mediated controls; the runner works fully headless without it (cron/CI/systemd). Dezent ASCII art is allowed as a subtle visual accent (small header banner or panel dividers) - tasteful, low-noise, never blocking content, and optional via config. No web server, no desktop widget, no telemetry, no account for the operator surface.

### Model profiles and settings policy

Model profiles are supplied explicitly via `AUTOPILOT_MODEL_PROFILES` or `--model-profiles`; there is no implicit `config/model_profiles.json` auto-load. A configured profile supplies model identifiers, parameter defaults, optional fallback, and optional chat template settings; tasks reference a profile by name. The settings policy is explicit: vendor documentation takes precedence, then user reports, then provider metadata, then provider defaults. Every profile requires `source` attribution so the user can see why a setting exists and where it came from. `chat_template_kwargs` should appear only in variants or explicitly scoped cases, not as a global default that can break an endpoint. Profiles must remain provider-aware without hard-coding a single vendor. Unknown or conflicting settings produce a clear configuration error rather than silently falling back to a potentially incompatible default.

### Harness abstraction

The harness boundary separates “run an agent” from “decide what to do with the result.” OpenCode is the default real harness; a deterministic `stub` harness exists for tests/demos; tasks can override the harness per field. Only `opencode` and `stub` are built in; other names are configuration errors. No third-party adapter and no runtime plugin loader are shipped. A harness adapter must start the agent, stream or capture events, report status, and expose the resulting diff or workspace state without bypassing verification, cost, commit, or push policy. Autopilot does not implement a subagent/model-class policy; that belongs to the harness (OpenCode). The adapter interface in `src/autopilot/harness/adapter.py` documents progress, errors, cost where available, completion, and workspace/diff reporting. Adding a harness requires implementing the adapter and registering it in `harness/factory.py`; it should be testable with the same suite and should not require changes to queue logic.

### Red-team and fix pairs

**Status: process guidance, not a shipped v0.2.1 feature.** Autopilot should support paired workstreams—one that reproduces or exercises a failure and one that applies the fix—so a red-team finding is not closed by a claim of correction. The pair runs against the same prompt, repository snapshot, and cost cap; the fix task must pass the original failing verification plus additional regression checks. If reproduction fails, record the command, environment, and blocker rather than marking the finding fixed. Findings stay open until paired verification is attached to the ledger; otherwise they block release. Apply the same pattern to security regressions, cost-burn incidents, and harness regressions.

## 5. Architecture & Modularity

> Status note: this section describes the architecture implemented by the `src/autopilot/` package.

### Components and data flow

Autopilot is a small control plane around a task queue. The queue core (`src/autopilot/core/queue.py`) is the product heart: it owns task state transitions, ordering, retries, STOP handling, and idempotent claim/lease semantics. It must not call model providers directly. A supervisor reads `tasks.yaml v2`, claims work through the queue, invokes the selected harness adapter, watches the workspace, runs verify gates, and applies commit/push policy. The provider layer loads provider metadata and model profiles (validation/status only); OpenCode owns provider endpoints and auth. The harness layer runs the agent and reports events, status, and diff or workspace state. The TUI frontend is a read-only projection of state and ledger plus policy-mediated controls, not an authority. Supervision is separate and can restart the supervisor or watchdog without changing task semantics.

Text diagram:

```text
tasks.yaml v2 -> core/queue.py -> supervisor -> provider metadata / model profiles (status)
                                   |-> harness adapter (OpenCode default, stub for tests)
                                   |-> workspace/repo -> verify gates -> commit/push policy
                                             |-> ledger.jsonl / state.json
                                             |-> TUI frontend (read-only projection + controls)
watchdog/supervisor -> health checks, restart, orphan cleanup -> alerting
STOP / cost caps / policy checks -> core/queue.py and supervisor
```

`ledger.jsonl` is the append-only event record of claims, provider usage, cost estimates, gate results, commits, pushes, stops, and errors. `state.json` is a derived current view and may be rebuilt from the ledger. Neither should contain plaintext secrets. The TUI reads the same sources and must not silently diverge; TUI projection parity is a tested property. `STOP` is a first-class sentinel or control file that the supervisor and queue honor promptly; it is not a log message. The `autopilot` CLI is the stable CLI surface, with `autopilot-watchdog.sh` as a separate neutral supervision helper.

Extension points are explicit: a new harness adapter, provider metadata/profile entries, and a new TUI view/renderer. Each has a documented interface covering startup, event or progress reporting, status, cost where available, completion, errors, and workspace/diff exposure. A new harness must run the same test suite and must not require queue logic changes; it is registered in `harness/factory.py` (no runtime plugin loader exists in v0.2.1). Provider connectivity is configured in OpenCode (or the harness); Autopilot registry entries add metadata/status and environment-var allowlisting only. TUI additions should be read-only consumers of state/ledger or a defined projection.

Module boundaries: core queue, ledger, state, and policy modules may import standard library, configuration, and their own typed interfaces; they must not import provider SDKs or harness SDKs. Provider and harness layers may import core types and event/cost interfaces but not task-execution internals. The TUI frontend may import state/ledger readers only. Supervision may import queue and process helpers, not provider implementations. This inward-only dependency direction prevents the queue from becoming a vendor-specific orchestrator and keeps adapters replaceable. Helper scripts may call the product CLI or public interfaces, but shipped scripts must not contain personal paths, names, or service assumptions.

Clean-room package target: the `src/autopilot/` package is canonical product code. Helper scripts are thin wrappers behind the CLI or are retired. Parity tests compare behavior, exit codes, ledger events, and gate outcomes; the suite, guard tests, and release gate cover the package and import boundaries.

## 6. BYOK & Provider Ecosystem

Secrets are environment-only. Provider keys and tokens come from the process environment (optionally populated by a user-managed env file such as the systemd unit's `autopilot.env`); they are never in `tasks.yaml`, `state.json`, `ledger.jsonl`, dashboards, prompts, or committed files. Configuration names the environment variable to read, not the value. Redaction applies to logs, events, errors, and TUI output.

In v0.2.1, **OpenCode owns provider connectivity** (endpoints, keys, headers, auth). Autopilot's optional provider registry (`AUTOPILOT_PROVIDERS_CONFIG`) holds named-provider metadata—`base_url`, `api_key_env`, `headers_env`, `default_model_profile`, `capabilities`, `timeout_s`, `compatibility_notes`—for validation/status and environment-variable allowlisting; it does not proxy requests or validate connectivity. Autopilot forwards only the selected model id plus a minimal allowlisted environment (standard process variables, `OPENCODE_*`, and provider env var names from the registry) to the harness. OpenAI-compatible endpoints, local servers (Ollama, vLLM, llama.cpp), and optional gateways are configured in OpenCode itself (or another harness); provider support therefore depends on the harness. No provider is hard-coded as the default.

A gateway is optional, not mandatory. Gateway-style patterns can provide budgets, virtual keys, fallback, spend tracking, and version pinning, but Autopilot remains usable with direct provider endpoints. If a gateway is used, its virtual keys and budget policy are user-managed; Autopilot still records its own reported/estimated spend and enforces per-task caps on reported cost. Gateway versions and endpoint models should be pinned or recorded where possible. The spend ledger is local and authoritative for Autopilot’s decisions; gateway reports are corroborating data, not a substitute.

Per-task model selection uses a model id or a configured model profile plus an optional fallback chain in `tasks.yaml v2`. Fallback is allowed only for classified transient failures such as rate limits, timeouts, quota/credit exhaustion, or unavailable capability - never for authentication/configuration failures (fail fast), verification failures, or policy violations. Unknown or conflicting settings produce a clear configuration error rather than silently choosing an incompatible default. Profiles must remain provider-aware without vendor lock-in. Cost visibility includes token usage and reported/estimated/unknown cost where available, with per-task caps enforced on reported cost; crossing a cap stops the run (exit `3`) and emits a `cost_cap` alert. `autopilot cost-brake` is the explicit operator emergency brake (also cooperative). There are no built-in accounts, ever; BYOK is the only model-access model.

## 7. Autonomy & Supervision

Supervision modes include a systemd user service with timer, cron, `--loop`, and manual execution. The same queue and ledger semantics apply in each mode. Restart semantics are PID-safe: a stale PID is not treated as live; a new supervisor detects an existing leader and refuses duplicate work; watchdog recovery cleans up orphaned process groups and recovers stale leases; orphaned harness or provider processes are terminated according to the documented policy. STOP is cooperative: it blocks new claims and marks queued tasks stopped, while the active task runs to completion and may commit.

Health endpoints are local and minimal: liveness, readiness, and enough information to distinguish “idle,” “running,” “degraded,” and “stopped.” They must not expose secrets. Alerting supports dedupe by `timestamp|event` key, delivery-rate limits, and user-configurable destinations such as log, stdout, optional webhook, or optional command. Alerts should distinguish configuration errors, repeated gate failures, cost-burn events, supervisor crashes, and orphan processes. There is no hidden global time limit; endless mode is allowed. Any timeout must be explicit, configurable, and never a substitute for cost caps or STOP. Crash recovery relies on leases, idempotent operations, ledger replay, and state rebuild; repeated failures are visible and bounded by policy rather than silently restarted forever. `autopilot-watchdog.sh` is independent of any vendor and has no assistant-specific requirement; it provides a neutral path for supervision, health checks, and orphan cleanup. It may run standalone or alongside the supervisor.

## 8. Portability & Zero-Touch

Linux, WSL2, or containers with `bash`, `git`, and `python3` (3.11+; plus OpenCode for real runs) are the supported target. Shipped code contains no personal paths, usernames, service names, or machine-specific assumptions. Guards and CI lint check for those patterns, including example scripts and documentation snippets where they could be copy-pasted as defaults. Configuration is generic and templated; `$AUTOPILOT_HOME` conventions define state, logs, cache, and runtime files, while the repository remains separate. Users override locations through documented environment variables or config, not hard-coded paths.

Container use is supported: run the supervisor or CLI in a container with the repository mounted, `$AUTOPILOT_HOME` writable, and secrets injected as environment variables. Containers should run as a non-root user where practical and must not bake secrets into images. Windows notes should point to WSL2 or containers for the primary experience; macOS notes should describe supported development/CLI use and any launchd or process-supervision differences. Offline documentation must be complete enough for installation, configuration, first task, recovery, and common failures without network access beyond the user’s own model endpoints.

## 9. Security & Safety

Secret hygiene is environment-only with redaction everywhere; child processes receive a minimal allowlisted environment, and resolved `{env:NAME}` values are not persisted. Push protection blocks force-push and requires explicit opt-in (no pre-push gate is implemented); verify-before-commit is fail-closed so commits pass configured checks before they are created or accepted. Git safety refuses protected baseline branches, checks out/creates the task branch, and stages only task-owned paths. A cost emergency brake (`autopilot cost-brake`) stops the queue and prevents new claims (cooperative: the active task runs to completion), and it is observable in the ledger/state. Threat notes include prompt injection through task text and untrusted repositories: treat task content, repository content, and tool output as data, not as blanket authorization; use allowlisted tools and scoped credentials; never let model output silently rewrite security policy. Dependency pinning addresses supply-chain risk: lockfiles, pinned versions, checksums where available, and reviewed updates. A 2026-style incident in a gateway or dependency should be treatable by pinning and reverting without changing Autopilot’s architecture.

## 10. Operations

Quickstart aims for a first verified task in about five minutes: install, install/configure OpenCode with one provider/model, create a minimal `tasks.yaml v2` entry, run one task, observe the verify gate, and confirm a safe commit or a clear blocked result. The config reference covers profiles, provider metadata, caps, supervision, and redaction; provider endpoints/auth are documented as OpenCode-owned. The `tasks.yaml v2` reference covers task fields, model selection, fallback rules, harness selection, verify commands, commit/push policy, and STOP behavior. The CLI reference covers `autopilot` commands, TUI/health state inspection, logs, STOP, watchdog, and recovery. Logging is structured where practical, redacted, and sufficient to reconstruct a run without secrets. The recovery runbook covers stale leases, crashed supervisors, orphan processes, partial commits, failed gates, cost-burn stops, and ledger/state rebuild. Upgrade path preserves `tasks.yaml v2`, ledger compatibility where possible, and state migration rules; backup/state covers `$AUTOPILOT_HOME`, ledger, state, and configuration, with explicit restore steps.

## 11. Testing & CI

The unittest suite covers queue transitions, leases, retries, STOP, cost caps, fallback classification, ledger/state rebuild, policy checks, and adapter contracts. The release gate runs the suite, guard tests, TUI projection parity checks, and license/provenance scans. Guard tests detect personal paths, secrets, and service assumptions in shipped code and scripts. Tests are shallow-clone-safe: they do not require full history, remotes, or network unless explicitly marked. TUI projection parity tests compare TUI output against state/ledger projections. Users can run the same gates locally through documented commands, so a contributor or adopter can verify a change without the author.

## 12. Competitive Landscape & Lessons

| Project | License / shape | Relevant lesson |
|---|---|---|
| OpenHands/Agent Canvas | MIT; control plane + pluggable runners, event stream | Separate control plane from execution; event streams aid observability. |
| OpenCode | MIT; plan/build, 200+ providers | Provider breadth and plan/build modes are useful concepts; avoid copying implementation. |
| Aider | Apache-2.0; git-native, Architect/Editor split | Git-native workflows and role separation are useful; keep verify/commit policy explicit. |
| SWE-agent/mini | MIT; Agent-Computer Interface, headless batch | Headless batch and tool-interface design inform harness adapters. |
| Codex CLI | Apache-2.0; sandbox-first | Sandboxing and isolation are relevant to untrusted repositories. |
| Cline | Apache-2.0; approval-gated BYOK | Approval gates and BYOK are useful safety patterns. |
| Goose | Apache-2.0; MCP extensions | Extension mechanisms can inform adapters, but clean-room only. |
| lazygit / k9s | MIT / Apache-2.0; terminal ops UIs | Panel/keymap vocabulary for the TUI operator view: numbered panel jumps, Tab focus cycling, context footer hints, status line. |
| Textual | MIT; Python TUI framework (TCSS layout, key routing, snapshot tests; 8.2.8 active mid-2026) | Recommended base for the terminal-first operator view of a python3 product. |
| OpenCode TUI | MIT; terminal-first agent UX (Plan/Build views) | Reference UX for "runs like OpenCode" - terminal-native agent operation. |
| Ink-based terminal UI | MIT; terminal UI with docked widgets | Proof a full agent product can live in the terminal. |
| LiteLLM | MIT except enterprise/; gateway: budgets, virtual keys, fallbacks, spend ledger; 2026 supply-chain incidents -> pinning | Gateway patterns are useful; pinning and incident response are mandatory. |
| Hosted aggregation gateway | Hosted, optional BYOK | Hosted aggregation is optional; direct endpoints remain viable. |

Adopt concepts only as clean-room ideas: queue-first control, pluggable runners, event observability, budget/virtual-key patterns, fallback chains, approval gates, pinned dependencies, and TUI panel/keymap patterns (lazygit-style multi-panel with context footer hints). Do not copy code, prompts, secrets, or proprietary architecture. Do not copy a vendor’s enforcement model where it creates lock-in, hidden accounts, or unsafe implicit defaults.

## 13. License & Provenance

The repository ships Apache-2.0 (`LICENSE`), which adds an explicit patent license, contributor licensing clarity, and compatibility with permissive distributed code. It is not copyleft, so it does not impose AGPL-style source obligations on linked processes. Header policy: SPDX identifiers in source files, clear third-party notices, and no ambiguous headers in generated or vendored material. Third-party borrowing rules: no copyleft or AGPL code in the shipped tree; AGPL tools may be used as separate processes with a clear process boundary and attribution; attribution and `NOTICE` files are required where licenses demand them. AI-generated commits need provenance: a license scan in the release gate, record of generated/assisted content where appropriate, and a rule that generated code must not introduce incompatible licenses. Model/endpoint terms reminder; trademark note. Provider access is governed by the user’s own account or endpoint terms; Autopilot does not grant, resell, or enforce provider entitlements. Users remain responsible for provider terms, usage limits, and data-handling policies. Any model or endpoint recommendation is informational and creates no license or warranty. Trademark note: project and product names may belong to their respective owners; this plan does not imply endorsement, and third-party names are used only to describe compatibility or concepts.

## 14. Gaps & Roadmap to the public release

Ordered workstreams, with concrete done criteria. Version note: the current release version is `0.2.1` (tags `v0.2.1` and `v0.2` exist in the public repository; v0.2.0 was the prior release). Clean-rewrite context: this plan governs the clean-room rewrite of Autopilot, built fresh per section 12. Current release status/evidence is tracked internally in `src/RELEASE_READINESS.md`; the independent second-user validation remains open.

1. **WS-1 — Decoupling and shipped-surface hygiene** — helper scripts are thin wrappers; product code has no script/personal-path dependence; import-boundary and guard tests pass.
2. **WS-2 — LICENSE and provenance** — Apache-2.0, SPDX headers, third-party notices, no copyleft in the shipped tree; license/provenance checks pass.
3. **WS-3 — Test health** — deterministic stdlib `unittest` suite, no network, zero unexplained skips, gate blocks on red.
4. **WS-4 — Clean-room package cutover** — canonical `src/autopilot/` package; parity checks and gate pass.
5. **WS-5 — Supply-chain pinning** — hashed `src/requirements.lock`, direct pins verified by the gate, documented update/rollback.
6. **WS-6 — Alerting delivery** — dedupe, redacted log/stdout/webhook/command hooks, visible delivery failures.
7. **WS-7 — Installer hardening** — idempotent clean-room install/uninstall, no secrets touched, clean-environment run verified.
8. **WS-8 — Example/demo** — deterministic stub fixture and placeholder-only examples; no author services or personal paths.
9. **WS-9 — Documentation alignment** — README EN/DE, quickstart, operations, plan, and roadmap reviewed for v0.2.1; links and examples checked.
10. **WS-10 — Harness adapter interface** — adapter contract plus deterministic stub; no third-party adapter is shipped and registration is in `harness/factory.py`.
11. **WS-11 — Release readiness** — version `0.2.1`, changelog finalized, gate green, tags `v0.2`/`v0.2.1` cut; public release/announcement remains gated on independent second-user validation.
12. **WS-12 — End-to-end supervision test** — clean-environment crash/restart, orphan cleanup, and alert delivery verified (including dependency/import failure visibility).
13. **WS-13 — Spec-depth expansion** — sections 6-11 aligned with implementation-level detail and the repo's user/internal docs.
14. **WS-14 — Terminal-first TUI** — Textual operator view with numbered views, context footer, policy-mediated STOP/brake/restart controls, snapshot tests, and unaffected headless mode.

## 15. Definition of Done

“Finished for anyone” is verifiable only by a stranger’s clean run. Current v0.2.1 status: 11/12 items are verified with local/CI evidence in `src/RELEASE_READINESS.md`; the independent second-user validation remains **OPEN**. The list below is the release criteria, not a status checklist:

- Fresh Linux machine or container with only `bash`, `git`, `python3` (3.11+) and OpenCode prerequisites; no author laptop, shell profile, secret, cron entry, or personal service.
- User supplies their own provider key/environment; no built-in accounts; no credentials in repo, examples, or docs.
- Clone, install, and configure using documented generic steps and `$AUTOPILOT_HOME`.
- Create a minimal `tasks.yaml v2` with a placeholder repo/endpoint and model profile; run one task.
- Queue claims work through `src/autopilot/core/queue.py`; supervisor/harness path executes (OpenCode owns provider access); verify gates run; outcome is a safe commit/push or a clear blocked/error state.
- Ledger and state are coherent; the TUI view matches state/ledger; STOP and cost caps behave when exercised; endless mode does not imply hidden time limits.
- `autopilot-watchdog.sh` or the chosen supervision mode restarts and recovers without any vendor-specific requirement; orphan cleanup and PID-safe restarts are demonstrated.
- No personal paths, names, services, or secrets appear in shipped code/scripts/docs; guard tests and CI pass.
- License/provenance checks pass; dependencies are pinned; release gate passes; users can run the same gates locally.
- Recovery runbook works for stale lease, crash, partial commit, failed gate, cost-burn stop, and state/ledger rebuild.
- The program runs fully in the terminal (headless runner + TUI operator view); no web server, account, or GUI is required for any documented operation.
- A second user, without the author, completes the fresh-machine flow and reports a first verified commit or an explicit, actionable blocker.

DoD is met only when the last item is demonstrated by someone other than the author, on a clean environment, with their own keys and no personal services.