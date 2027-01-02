<!-- SPDX-License-Identifier: Apache-2.0 -->
# Autopilot — Master Product Plan

## 1. Vision & Positioning

Autopilot is a self-hosted, provider-agnostic orchestration tool that drives coding agents through work a user describes as tasks. It runs an agent—OpenCode by default, with other harnesses available—against a user’s repository, verifies the result with user-defined commands, commits verified work, pushes only under explicit policy, and moves to the next task. It supports batch mode over a fixed task list and endless mode for rounds of self-chosen work, with persistent state, a ledger, cost controls, and a dashboard. It is designed to run on an ordinary Linux machine with `python3`, optional dependencies, and an OpenAI-compatible LLM endpoint. No cloud account, no hosted control plane, no specific machine, and no built-in account system are required. The default real harness requires the OpenCode CLI runtime to be installed locally (or another harness adapter); there is no hosted vendor service.

One-paragraph pitch: Autopilot turns a repository and a task list into a supervised, verifiable, cost-aware loop in which a coding agent proposes or performs changes, the user’s verification commands decide whether work is acceptable, and Autopilot commits and advances only when the policy says so—while the user keeps the keys, the repository, the runtime, and the stop button.

Who it is for: developers and maintainers who want repeatable agent-driven work on their own repositories; small teams that want a shared task queue without a hosted control plane; CI or local automation users who need headless, batch, or endless agent rounds; and anyone who prefers self-hosted, BYOK operation over a managed agent service. The primary user is technically capable enough to provide an endpoint, define verification commands, and supervise pushes, but Autopilot should not require them to become a platform engineer.

What it is NOT: Autopilot is not a cloud service, not a hosted agent platform, not an IDE, not a model provider, and not a replacement for human review or security approval. It is not a guarantee that generated code is correct, secure, or desirable. Autopilot’s positioning is operational: it is the local loop between a task registry, an agent harness, verification policy, and a commit boundary. It belongs with self-hosted automation scaffolds and headless batch runners, not with chat clients or hosted orchestration platforms. The product should feel like a dependable utility: configure it once, describe work, execute under rules you can inspect, and retain the audit trail. Its value is reducing repeated manual orchestration—starting an agent, noticing failure, retrying, verifying, committing, and moving on—while preserving human control over risky actions.

## 2. Scope & Non-Goals

In scope for the v0.2 release:

- Driving one or more coding agents through an explicit task list on one or more repositories.
- Batch mode over a fixed task list, including ordering, dependencies, retries, and a stop-after limit.
- Endless mode with theme rotation, persistent endless memory, pre-start snapshots, progress checks, and a failure limit that ends the current phase.
- A task registry in `tasks.yaml` v2 with per-task and default settings.
- Verification gates before commit, including user-defined commands and optional verification policy per task.
- Commit and push behavior governed by policy, with no force-push, explicit opt-in push, and no pre-push gate (the verify gate runs before commit).
- Cost visibility and cost guards, including prepaid-balance checks where the endpoint supports them and a hard per-task cost cap.
- Model fallback chains and free-first behavior where the user configures it.
- Stall detection based on CPU activity windows rather than wall-clock time limits.
- Auto-synchronization of uncommitted model work between tasks when policy allows.
- STOP semantics that interrupt or prevent further work according to the configured mode.
- Crash-tolerant state handling and recovery from malformed or partially written state.
- A terminal-first operator experience: the whole program runs in the terminal like OpenCode; the dashboard is a TUI view switchable by keypress (panels for batch/queue, live ledger, run-and-cost, provider status, and STOP controls), with headless/CI mode for non-interactive runs.
- A neutral watchdog script with `--check`, `--fix`, and `--loop` behavior, plus systemd user service/timer units and cron mode.
- A provider layer that supports OpenAI-compatible endpoints, local servers, and optional gateways or load balancers.
- A harness abstraction with OpenCode as the default real harness, a deterministic `stub` harness for tests/demos, and a documented extension path for additional harnesses (no third-party adapter is shipped).
- Headless and CI usage with deterministic exit codes and no dependence on an interactive terminal.

Non-goals:

- Autopilot is not a hosted service, a cloud account system, or a multi-tenant SaaS product.
- It is not an IDE, editor plugin, code-review platform, or general workflow engine.
- It is not a model provider, model host, or replacement for endpoint providers.
- Not a web application: a browser dashboard and desktop widget are out of scope. The terminal TUI is the operator surface.
- It does not guarantee correctness, security, or maintainability of generated code; verification is user-defined and may be incomplete.
- It does not replace human review, release approval, secrets management, or repository-level access control.
- It does not require, embed, or depend on any single vendor runtime, including any specific agent framework beyond the configured harness.
- It does not include built-in user accounts, team administration, billing, or a hosted dashboard.
- It does not promise unlimited autonomy; cost caps, STOP files, verification gates, and push policy remain explicit controls.
- It does not support every possible model provider natively; compatibility is through the OpenAI-compatible contract or a configured gateway.

Assumption: the primary deployment target is a Linux workstation or small server with `bash`, `python3`, and network access to an LLM endpoint. Windows and macOS are supported for development and limited operation only where the documented prerequisites and path assumptions hold.

## 3. Product Principles

Self-hosted first: Autopilot runs on the user’s machine or infrastructure. The default deployment does not require a vendor account, a hosted control plane, or a cloud service. Any optional hosted component must remain optional and must not be required for core operation.

Provider-agnostic: the same task workflow should run against different endpoints and models through configuration. Provider-specific behavior belongs in the provider layer or model profiles, not scattered across queue logic.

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
- `harness`: per-task harness override, when supported.
- `stop_after`: boundary task id - the batch ends cleanly after this task, before endless mode.

Defaults block supplies common values so tasks remain readable. Semantics must be explicit: whether a failed verification blocks dependents, whether a missing commit is an error, how fallback chains interact with cost caps, and whether uncommitted work is carried forward. The registry should remain valid YAML, human-editable, and diff-friendly.

### Verify gates

Verification gates run before commit when the task or policy requires them. A verify command should be treated as a contract: exit status, output, and timing are meaningful. The queue should capture results, show failing commands, and prevent commit when verification fails unless an explicit override policy says otherwise. Verification may include tests, lint, format checks, build commands, custom scripts, or repository-specific acceptance checks.

Verification must be separated from generation. An agent should not be able to declare success merely by producing text; the configured commands decide. Where a task does not require verification, that absence should be explicit and visible in the run summary. Verification failures should be reportable per task, per command, and per attempt, and should feed retry or fallback decisions according to policy.

### Commit/push policy

Autopilot commits verified agent work when policy requires it. Current behavior: commits are created on the checked-out/created task branch and stage only task-owned paths (unchanged pre-existing dirty/untracked files are excluded even if staged during the task, such as by a harness running `git add -A`; the state directory is always excluded); protected baseline branches (`main`/`master`) are refused unless explicitly allowed. There is no pre-push gate. Push is a separate, riskier action behind explicit opt-in policy (`AUTOPILOT_ALLOW_PUSH=1`): no force-push, no rewrites of shared history, and no push to protected branches without explicit user policy. A failed push is a non-success run outcome (exit `1`).

Commit messages and attribution should follow repository conventions and user configuration. Autopilot should distinguish between commits made by the harness, commits made by Autopilot, and commits made by the user. The ledger and state should preserve enough information to explain why a commit happened. If push fails because of divergence, permissions, or policy, the run should stop or retry according to explicit rules rather than silently changing history.

### Cost guard and caps

Cost safety has several layers. A credit guard may check a prepaid balance before paid tasks, depending on provider support. A per-task cap (`AUTOPILOT_MAX_TASK_COST_USD`) is enforced before and during paid work. The queue estimates cost where possible, checks the configured cap for the task, and uses process-group termination if an attempt exceeds it. After a cap breach, Autopilot does not retry that task with the same or another model by default; the cap is a hard stop, and the run reports a cost-blocked state. If a different policy is configured, it must be explicit and visible in the run summary. Estimates should distinguish provider-reported usage, token-count estimates, and unknown costs. Unknown pre-claim cost estimates are non-fatal by default (OpenCode has no reliable pre-run estimate); operators can opt into fail-closed pre-claim blocking with `AUTOPILOT_COST_CAP_REQUIRE_ESTIMATE=1`. The cap is enforced on reported cost after a run; if the harness reports no cost, the cap cannot be enforced for that run and the unknown is recorded in the ledger. The ledger and run-and-cost card should separate estimated, spent, blocked, and unknown amounts so the user is never surprised by a charge.

### Fallback chains

Per-task `model` and `fallback_model` define an ordered preference, and model profiles can supply additional defaults or chains. Fallback should apply only to eligible failures such as provider unavailability, quota or credit exhaustion, rate limits, timeouts, or model-level errors that the user has classified as retryable on another model. Authentication and configuration failures (missing or dead keys) fail fast instead of falling back: another model against broken local configuration only burns calls. This split - quota/credit = fallback-eligible, auth/config = fail-fast - is shared with section 6. It must not apply to verification failures, user STOP, cost-cap breaches, or policy violations. A fallback attempt must re-enter the full verification and commit policy; a cheaper or free model is not automatically acceptable. Free-first fallback chains are a user policy, not a hidden default. (The shipped default chain is free-first today - the principle is that this stays visible, documented user policy; align the shipped default's docs accordingly.) Every run should record which model served the task, why the fallback occurred, and whether the final result passed verification. Fallback should not bypass per-task caps, repo guards, or push protection.

### Stall detection

Stall detection uses CPU-activity windows and harness/process activity rather than a wall-clock time limit. There is no default maximum runtime; a task that is genuinely active may continue as long as the configured activity signals show progress. If activity stops across the configured windows and the queue sees no meaningful progress or ledger event, it can flag a stall and apply the configured response: wait, request a checkpoint, stop the process group, or end the run according to policy. This is different from a timeout: the question is whether the agent is doing work, not whether too much real time has passed. Long-running but active tasks should remain possible. Stall events should include the last activity window, task state, and whether the harness or repository changed, so a human can distinguish a hung agent from a slow but productive one.

### Auto-sync

Auto-sync handles uncommitted model work between tasks so that work is not silently lost or mixed without record. Policy must decide whether work is committed, carried as uncommitted changes, stashed, or stopped for inspection. The safe default is to preserve work and make its status explicit before starting the next task, especially when tasks touch the same repository or files. If auto-sync would create a commit, that commit must follow the same verification and commit policy as ordinary agent work. If it would push, push policy applies. If work conflicts with the next task or cannot be reconciled cleanly, Autopilot should stop and report rather than guess. The ledger should record what was synced, by what mechanism, and whether verification ran. Auto-sync is a convenience for continuity, not a license to bypass the commit boundary.

### STOP semantics

A STOP file or equivalent stop signal must be honored by both the runner and the neutral watchdog. STOP should prevent new tasks from starting and record a clear stop reason in state and the ledger. Current behavior is the graceful default: the active task completes, then the run stops. Interrupting active work (via a configured grace or process-group strategy) is a target-state, opt-in policy - mark it as such in docs and UI until it is implemented. The distinction between pause and abort should be explicit: pause may allow resumption; abort should leave the repository and state in a recoverable condition. STOP must override fallback, retries, endless-mode phase continuation, and any schedule that would otherwise start another task. A STOP during verification or commit should prevent further irreversible actions unless the user has configured an explicit continuation policy. The watchdog should respect STOP and should not “fix” a stopped run into an active one. STOP state should be visible in the dashboard, CLI output, and health checks so that a stopped queue is not mistaken for a healthy idle one.

### Recovery from corrupt state

Autopilot uses `state.json` for current run and task state and an append-only `ledger.jsonl` for events. Startup must sanitize or reconcile corrupt, partial, or inconsistent state rather than trusting a single file blindly. The ledger is the event history; the repository and filesystem are additional evidence. Recovery should identify what completed, what is in progress, what is uncommitted, and what verification results exist. It should quarantine unreadable state, preserve the original for inspection, and offer a repair path that does not silently discard history. If state cannot be reconciled with the repository, the run should stop before committing or pushing. Crash tolerance means the system can survive interruption at any point, but it does not mean it can invent success. Recovery reports must be deterministic enough for the runbook and dashboard.

### Terminal UI (TUI) operator view

The new program is terminal-first: the whole application runs in the terminal like OpenCode, and the dashboard is a TUI view switchable by keypress. Recommended base: Textual (MIT, Python-native, TCSS layout, key-event routing, snapshot-testable, active as of 8.2.8 in mid-2026) - a natural fit for a python3 product and license-compatible with Apache-2.0/MIT. Interaction patterns to adopt (clean-room, from lazygit/k9s/htop): persistent multi-panel layout with numbered jumps (`1`-`5`), Tab/Shift-Tab focus cycling, a context-sensitive footer hint bar generated from the keymap, a status/mode line for transient feedback, `?` help overlay, `Esc` to back out, `q` to quit. Canonical four-region layout: header (context: repo, branch, mode), main panels (batch/queue, live ledger, run-and-cost, provider status), status line, footer key hints. Views switch by keypress; panels never move without explicit user action. Controls in the TUI (STOP, restart, cost brake) must go through the same policy engine as the CLI - no TUI-side shortcuts around verification, commit, push, or repository guards. The TUI is a read-only projection of state/ledger plus policy-mediated controls; the runner works fully headless without it (cron/CI/systemd). Dezent ASCII art is allowed as a subtle visual accent (small header banner or panel dividers) - tasteful, low-noise, never blocking content, and optional via config. No web server, no desktop widget, no telemetry, no account for the operator surface.

### Model profiles and settings policy

`config/model_profiles.json` provides named profiles that supply model identifiers, parameter defaults, and optional chat template settings. Profiles are loaded automatically when a task or default references a profile. The settings policy is explicit: vendor documentation takes precedence, then user reports, then provider metadata, then provider defaults. Every profile should carry source attribution so the user can see why a setting exists and where it came from. `chat_template_kwargs` should appear only in variants or explicitly scoped cases, not as a global default that can break an endpoint. Profiles must remain provider-aware without hard-coding a single vendor. Unknown or conflicting settings should produce a clear configuration error rather than silently falling back to a potentially incompatible default.

### Harness abstraction

The harness boundary separates “run an agent” from “decide what to do with the result.” OpenCode is the default real harness; a deterministic `stub` harness exists for tests/demos; tasks can override the harness per field. No third-party adapter is shipped. A harness adapter must start the agent, stream or capture events, report status, and expose the resulting diff or workspace state without bypassing verification, cost, commit, or push policy. Autopilot does not implement a subagent/model-class policy; that belongs to the harness (OpenCode). The harness abstraction is extendable through a documented adapter interface, including how to report progress, errors, cost where available, and completion. A new harness should be testable with the same suite and should not require changes to queue logic.

### Red-team and fix pairs

Autopilot should support paired workstreams—one that reproduces or exercises a failure and one that applies the fix—so a red-team finding is not closed by a claim of correction. The pair runs against the same prompt, repository snapshot, and cost cap; the fix task must pass the original failing verification plus additional regression checks. If reproduction fails, record the command, environment, and blocker rather than marking the finding fixed. Findings stay open until paired verification is attached to the ledger; otherwise they block release. Apply the same pattern to security regressions, cost-burn incidents, and harness regressions.

## 5. Architecture & Modularity

> Status note: this section describes the architecture implemented by the `src/autopilot/` package.

### Components and data flow

Autopilot is a small control plane around a task queue. The queue core (`src/autopilot/core/queue.py`) is the product heart: it owns task state transitions, ordering, retries, STOP handling, and idempotent claim/lease semantics. It must not call model providers directly. A supervisor reads `tasks.yaml v2`, claims work through the queue, invokes the provider layer and selected harness adapter, watches the workspace, runs verify gates, and applies commit/push policy. The provider layer resolves model profiles and endpoints. The harness layer runs the agent and reports events, status, and diff or workspace state. The TUI frontend is a read-only projection of state and ledger, not an authority. Supervision is separate and can restart the supervisor or watchdog without changing task semantics.

Text diagram:

```text
tasks.yaml v2 -> core/queue.py -> supervisor -> provider registry / model profiles
                                   |-> harness adapter (OpenCode default, stub for tests)
                                   |-> workspace/repo -> verify gates -> commit/push policy
                                             |-> ledger.jsonl / state.json
                                             |-> TUI frontend (read-only)
watchdog/supervisor -> health checks, restart, orphan cleanup -> alerting
STOP / cost caps / policy checks -> core/queue.py and supervisor
```

`ledger.jsonl` is the append-only event record of claims, provider usage, cost estimates, gate results, commits, pushes, stops, and errors. `state.json` is a derived current view and may be rebuilt from the ledger. Neither should contain plaintext secrets. The TUI reads the same sources and must not silently diverge; TUI projection parity is a tested property. `STOP` is a first-class sentinel or control file that the supervisor and queue honor promptly; it is not a log message. The `autopilot` CLI is the stable CLI surface, with `autopilot-watchdog.sh` as a separate neutral supervision helper.

Extension points are explicit: a new harness adapter, a new provider adapter, and a new TUI view/renderer. Each has a documented interface covering startup, event or progress reporting, status, cost where available, completion, errors, and workspace/diff exposure. A new harness must run the same test suite and must not require queue logic changes. Provider additions should require only registry entries and model-profile definitions unless the endpoint has genuinely incompatible semantics. TUI additions should be read-only consumers of state/ledger or a defined projection.

Module boundaries: core queue, ledger, state, and policy modules may import standard library, configuration, and their own typed interfaces; they must not import provider SDKs or harness SDKs. Provider and harness layers may import core types and event/cost interfaces but not task-execution internals. The TUI frontend may import state/ledger readers only. Supervision may import queue and process helpers, not provider implementations. This inward-only dependency direction prevents the queue from becoming a vendor-specific orchestrator and keeps adapters replaceable. Helper scripts may call the product CLI or public interfaces, but shipped scripts must not contain personal paths, names, or service assumptions.

Clean-room package target: the `src/autopilot/` package is canonical product code. Helper scripts are thin wrappers behind the CLI or are retired. Parity tests compare behavior, exit codes, ledger events, and gate outcomes; the suite, guard tests, and release gate cover the package and import boundaries.

## 6. BYOK & Provider Ecosystem

Secrets are environment-only. Provider keys and tokens come from the process environment or a user-injected environment file that the supervisor loads; they are never in `tasks.yaml`, `state.json`, `ledger.jsonl`, dashboards, prompts, or committed files. Configuration names the environment variable to read, not the value. Redaction applies to logs, events, errors, and TUI output.

The provider registry contains named providers and endpoints with capability metadata, required environment variables, default model profile, timeout/cost assumptions, and compatibility notes. OpenAI-compatible endpoints are first-class: base URL, API key environment variable, model name, optional headers, and timeout settings are enough for many deployments. Local models through Ollama, vLLM, or llama.cpp are supported through the same provider/profile model where the endpoint is compatible; otherwise a documented adapter covers the difference. No provider is hard-coded as the default.

A gateway is optional, not mandatory. Gateway-style patterns can provide budgets, virtual keys, fallback, spend tracking, and version pinning, but Autopilot must remain usable with direct provider endpoints. If a gateway is used, its virtual keys and budget policy are user-managed; Autopilot still records its own spend estimates and enforces cost caps. Gateway versions and endpoint models should be pinned or recorded where possible. The spend ledger is local and authoritative for Autopilot’s decisions; gateway reports are corroborating data, not a substitute.

Per-task model selection uses a model profile plus an optional fallback chain in `tasks.yaml v2`. Fallback is allowed only for classified failures such as rate limits, timeouts, quota/credit exhaustion, or unavailable capability - never for authentication/configuration failures (fail fast) or policy violations. Unknown or conflicting settings produce a clear configuration error rather than silently choosing an incompatible default. Profiles must remain provider-aware without vendor lock-in. Cost visibility includes token usage and estimated or reported cost where available, with per-task and cumulative caps; crossing a cap triggers alert and then the configured emergency brake. There are no built-in accounts, ever; BYOK is the only model-access model.

## 7. Autonomy & Supervision

Supervision modes include a systemd user service with timer, cron, `--loop`, and manual execution. The same queue and ledger semantics apply in each mode. Restart semantics are PID-safe: a stale PID is not treated as live; a new supervisor detects an existing leader and refuses duplicate work; process groups and child processes are cleaned up on stop; orphaned harness or provider processes are terminated or reassigned according to a documented policy. Graceful shutdown honors STOP and in-flight task leases, then requeues or fails work as configured.

Health endpoints are local and minimal: liveness, readiness, and enough information to distinguish “idle,” “running,” “degraded,” and “stopped.” They must not expose secrets. Alerting supports dedupe by incident key, delivery-rate limits, and user-configurable destinations such as log, stdout, optional webhook, or optional command. Alerts should distinguish configuration errors, repeated gate failures, cost-burn events, supervisor crashes, and orphan processes. There is no hidden global time limit; endless mode is allowed. Any timeout must be explicit, configurable, and never a substitute for cost caps or STOP. Crash recovery relies on leases, idempotent operations, ledger replay, and state rebuild; repeated failures are visible and bounded by policy rather than silently restarted forever. `autopilot-watchdog.sh` is independent of any vendor and has no assistant-specific requirement; it provides a neutral path for supervision, health checks, and orphan cleanup. It may run standalone or alongside the supervisor.

## 8. Portability & Zero-Touch

Any Linux system with `python3` is a supported target. Shipped code contains no personal paths, usernames, service names, or machine-specific assumptions. Guards and CI lint check for those patterns, including example scripts and documentation snippets where they could be copy-pasted as defaults. Configuration is generic and templated; `$AUTOPILOT_HOME` conventions define state, logs, cache, and runtime files, while the repository remains separate. Users override locations through documented environment variables or config, not hard-coded paths.

Container use is supported: run the supervisor or CLI in a container with the repository mounted, `$AUTOPILOT_HOME` writable, and secrets injected as environment variables. Containers should run as a non-root user where practical and must not bake secrets into images. Windows notes should point to WSL2 or containers for the primary experience; macOS notes should describe supported development/CLI use and any launchd or process-supervision differences. Offline documentation must be complete enough for installation, configuration, first task, recovery, and common failures without network access beyond the user’s own model endpoints.

## 9. Security & Safety

Secret hygiene is environment-only with redaction everywhere; child processes receive a minimal allowlisted environment, and resolved `{env:NAME}` values are not persisted. Push protection blocks force-push and requires explicit opt-in (no pre-push gate is implemented); verify-before-commit is fail-closed so commits pass configured checks before they are created or accepted. Git safety refuses protected baseline branches, checks out/creates the task branch, and stages only task-owned paths. A cost emergency brake can stop the queue, disable new claims, or halt a running task according to configuration, and it must be observable in the ledger. Threat notes include prompt injection through task text and untrusted repositories: treat task content, repository content, and tool output as data, not as blanket authorization; use allowlisted tools and scoped credentials; never let model output silently rewrite security policy. Dependency pinning addresses supply-chain risk: lockfiles, pinned versions, checksums where available, and reviewed updates. A 2026-style incident in a gateway or dependency should be treatable by pinning and reverting without changing Autopilot’s architecture.

## 10. Operations

Quickstart aims for a first verified task in about five minutes: install, configure one provider key in the environment, create a minimal `tasks.yaml v2` entry, run one task, observe the verify gate, and confirm a safe commit or a clear blocked result. The config reference covers profiles, endpoints, caps, supervision, and redaction. The `tasks.yaml v2` reference covers task fields, model selection, fallback rules, harness selection, verify commands, commit/push policy, and STOP behavior. The CLI reference covers `autopilot` commands, queue inspection, logs, state, STOP, watchdog, and recovery. Logging is structured where practical, redacted, and sufficient to reconstruct a run without secrets. The recovery runbook covers stale leases, crashed supervisors, orphan processes, partial commits, failed gates, cost-burn stops, and ledger/state rebuild. Upgrade path preserves `tasks.yaml v2`, ledger compatibility where possible, and state migration rules; backup/state covers `$AUTOPILOT_HOME`, ledger, state, and configuration, with explicit restore steps.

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

Ordered workstreams, with concrete done criteria. Version note: the current release version is `0.2.1` (tag `v0.2.1` in the private repository; v0.2.0 was the prior release). Clean-rewrite context: this plan governs the clean-room rewrite of Autopilot, built fresh per section 12.

1. **WS-1 — Decoupling and shipped-surface hygiene** (queue tasks P1/P2/P3). Separate helper scripts from product code; remove or wrap personal references; add CI lint for shipped scripts and product imports. Done when: helper scripts run as wrappers or are retired; product code has no direct dependence on script internals; CI fails on personal paths, names, services, or secrets in shipped scripts; a clean clone with only `$AUTOPILOT_HOME` set runs the smoke path; import-boundary test passes.
2. **WS-2 — LICENSE addition and provenance** (new task). Add the recommended `LICENSE`, header policy, `NOTICE`/attribution where required, and a release-gate license scan. Done when: the repository has a clear license; no copyleft/AGPL code is in the shipped tree; any AGPL use is a separate process with attribution; the scan passes; the AI/generated-commit provenance rule is documented and enforced.
3. **WS-3 — C4/C5 test health** (queue tasks C4/C5). Make core tests deterministic and fast enough for every push; separate unit, adapter-contract, and integration layers; use fake provider/harness by default. Done when: the core suite passes without network; C4/C5 health checks identify flaky or slow tests; no unexplained skips; failures reproduce from ledger/state logs; the release gate blocks on red.
4. **WS-4 — Clean-room package cutover.** Keep canonical product code in `src/autopilot/`; keep helper scripts as thin wrappers; run parity checks. Done when: queue transitions, exit codes, ledger events, and gate outcomes match across paths for representative tasks; the full suite, guard tests, and release gate pass.
5. **WS-5 — Supply-chain pinning.** Pin dependencies and tool versions; use lockfiles/checksums; document update and rollback. Done when: a fresh install resolves from the pinned set; rebuild is reproducible; the release gate scans for unpinned direct dependencies; a simulated gateway or dependency incident can be handled by pin/rollback without an architecture change.
6. **WS-6 — Alerting delivery.** Implement dedupe, delivery options, and failure alerts. Done when: alert dedupe works by incident key; log/stdout and optional webhook/command paths are tested; secret redaction is verified; cost-burn, repeated gate failure, supervisor crash, and orphan-process alerts fire; delivery failure is visible.
7. **WS-7 — `install.sh` hardening.** Make installation idempotent and safe on clean systems. Done when: `install.sh` checks `python3`, creates or uses `$AUTOPILOT_HOME`, does not bake secrets, handles existing installs, and passes shell/static checks; installation in a clean container or VM succeeds; rollback is documented.
8. **WS-8 — Example repo/demo.** Provide a minimal example repository and safe demo. Done when: the example uses placeholders (`<your-repo>`, `provider-a`), user-provided keys, one or two tasks, verify gates, and a clear commit/push or blocked outcome; the demo runs without author services or personal paths; docs explain the first verified task.
9. **WS-9 — Documentation alignment.** Align all 15 existing docs with `tasks.yaml v2`, env-only secrets, generic paths, supervision modes, and STOP/cost behavior. Done when: every existing doc is reviewed and versioned for the release baseline; examples use placeholders; no doc instructs personal paths, built-in accounts, or unsafe defaults; docs links and checks pass in CI or a documented offline check.
10. **WS-10 — Harness adapter interface and reference adapter.** Document the adapter contract (startup, event/progress reporting, status, cost where available, completion, errors, workspace/diff exposure) and ship a contract test plus a stub adapter. Done when: the interface is documented; a new harness passes the same suite without queue-logic changes (demonstrated by the stub in tests).
11. **WS-11 — Release-readiness (private `v0.2` tag cut; public release pending).** Prepare everything a release needs: version decision (`0.2.1`), CHANGELOG finalization, RELEASE_CHECKLIST executed green, install/uninstall verified on a clean machine. Done when: the release-readiness verdict is documented and the checklist is green; the private `v0.2` tag is cut; a public release happens only on the owner's explicit go after independent second-user validation.
12. **WS-12 — End-to-end supervision test.** On a clean container/VM: `install.sh` + `autopilot-watchdog.sh --loop` (and systemd units where available); simulate a runner crash and a missing dependency environment; verify the watchdog restarts, the ledger shows a fresh event, and the alert is delivered. Done when: the restart path is proven end-to-end - including the dependency-env class of bug, where a restart that crashes on import must be visible and recoverable, not a silent loop.
13. **WS-13 — Spec-depth expansion of sections 6-11.** Expand the BYOK setup walkthrough, supervision runbook detail, security hardening checklist, operations reference, and testing matrix to full spec depth (they are currently summary-level next to sections 1-5). Done when: each of sections 6-11 carries implementation-level detail consistent with this plan, reviewed against the repo's existing docs so they complement rather than duplicate.
14. **WS-14 — Terminal-first TUI operator view.** Build the Textual-based operator view (panels: batch/queue, live ledger, run-and-cost, provider status; numbered keypress view switching; context footer hints; STOP/restart controls via the policy engine; dezent ASCII-art accent, config-optional) and keep the shipped scope terminal-first (no web dashboard or desktop widget). Done when: the TUI renders and controls a live run through the same policy engine as the CLI, snapshot tests cover the views, headless mode is unaffected, and no web server is required for operation.

## 15. Definition of Done

“Finished for anyone” is verifiable only by a stranger’s clean run. Checklist:

- [ ] Fresh Linux machine or container with only `python3` prerequisites; no author laptop, shell profile, secret, cron entry, or personal service.
- [ ] User supplies their own provider key/environment; no built-in accounts; no credentials in repo, examples, or docs.
- [ ] Clone, install, and configure using documented generic steps and `$AUTOPILOT_HOME`.
- [ ] Create a minimal `tasks.yaml v2` with a placeholder repo/endpoint and model profile; run one task.
- [ ] Queue claims work through `src/autopilot/core/queue.py`; supervisor/harness/provider path executes; verify gates run; outcome is a safe commit/push or a clear blocked/error state.
- [ ] Ledger and state are coherent; the TUI view matches state/ledger; STOP and cost caps behave when exercised; endless mode does not imply hidden time limits.
- [ ] `autopilot-watchdog.sh` or the chosen supervision mode restarts and recovers without any vendor-specific requirement; orphan cleanup and PID-safe restarts are demonstrated.
- [ ] No personal paths, names, services, or secrets appear in shipped code/scripts/docs; guard tests and CI pass.
- [ ] License/provenance checks pass; dependencies are pinned; release gate passes; users can run the same gates locally.
- [ ] Recovery runbook works for stale lease, crash, partial commit, failed gate, cost-burn stop, and state/ledger rebuild.
- [ ] The program runs fully in the terminal (headless runner + TUI operator view); no web server, account, or GUI is required for any documented operation.
- [ ] A second user, without the author, completes the fresh-machine flow and reports a first verified commit or an explicit, actionable blocker.

DoD is met only when the last item is demonstrated by someone other than the author, on a clean environment, with their own keys and no personal services.