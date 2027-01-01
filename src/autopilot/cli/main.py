# SPDX-License-Identifier: Apache-2.0
"""CLI: ``autopilot run`` (headless) and ``autopilot tui`` (operator view).

Plan section: 4 (headless/CI deterministic exit codes) and section 10
(Operations). Boundary: stdlib, YAML registry loading, core modules, provider
config loaders, supervisor, and the TUI entry point only; no legacy imports.
"""

from __future__ import annotations

import argparse
import os
import sys
from enum import IntEnum
from pathlib import Path
from typing import Sequence

from autopilot import __version__
from autopilot.core.errors import AutopilotError, ConfigError
from autopilot.core.ledger import Ledger, cost_summary
from autopilot.core.policy import Policy
from autopilot.core.queue import Queue
from autopilot.core.state import StateStore
from autopilot.providers.config import (
    DEFAULT_PROFILES_ENV,
    DEFAULT_PROVIDER_CONFIG_ENV,
    load_model_profiles_file,
    load_provider_registry,
    resolve_optional_config_path,
)
from autopilot.providers.registry import ProviderRegistry
from autopilot.supervision.config import load_supervision_config
from autopilot.supervision.health import (
    health_payload,
    resolve_health_bind,
    serve_health,
)
from autopilot.harness.factory import preflight_harness
from autopilot.supervisor import RunOutcome, Supervisor, task_harness_factory
from .check import run_check_command
from .controls import (
    OperatorControls,
    apply_cost_brake,
    apply_restart_stalled,
    apply_retry_blocked,
    apply_stop,
    record_stop_effect,
)


class ExitCode(IntEnum):
    """Deterministic exit codes for headless/CI usage."""

    OK = 0
    PARTIAL_FAILURE = 1
    CONFIG_ERROR = 2
    COST_STOP = 3
    STOP = 4
    ERROR = 5


_OUTCOME_EXIT = {
    RunOutcome.COMPLETED: ExitCode.OK,
    RunOutcome.PARTIAL_FAILURE: ExitCode.PARTIAL_FAILURE,
    RunOutcome.STOPPED: ExitCode.STOP,
    RunOutcome.COST_STOPPED: ExitCode.COST_STOP,
    RunOutcome.STALLED: ExitCode.ERROR,
    RunOutcome.ERROR: ExitCode.ERROR,
}


def _resolve_state_dir(raw: str | None) -> Path:
    if raw:
        return Path(raw)
    env = os.environ.get("AUTOPILOT_HOME", "").strip()
    if env:
        return Path(env)
    return Path.home() / ".local" / "state" / "autopilot"


def _load_provider_layers(args: argparse.Namespace):
    provider_path = resolve_optional_config_path(
        getattr(args, "providers_config", None), DEFAULT_PROVIDER_CONFIG_ENV
    )
    profiles_path = resolve_optional_config_path(
        getattr(args, "model_profiles", None), DEFAULT_PROFILES_ENV
    )
    registry = (
        load_provider_registry(provider_path)
        if provider_path is not None
        else ProviderRegistry()
    )
    profiles = (
        load_model_profiles_file(profiles_path)
        if profiles_path is not None
        else {}
    )
    return registry, profiles


def _record_early_stop(store: StateStore, reason: str) -> None:
    record_stop_effect(store, Ledger(store.ledger_path), reason)


def _env_flag(raw: str | None) -> bool:
    return str(raw or "").strip().lower() in {"1", "true", "yes", "on"}


def cmd_run(args: argparse.Namespace) -> int:
    if args.max_tasks is not None and args.max_tasks < 0:
        raise ConfigError("--max-tasks must be >= 0")
    state_dir = _resolve_state_dir(args.state_dir)
    store = StateStore(state_dir)
    policy = Policy.from_env(state_dir=state_dir)
    if store.stop_requested() or policy.stop_requested():
        reason = store.stop_reason() or "stop requested"
        print("STOP is active; refusing to start new work", file=sys.stderr)
        if not args.dry_run:
            _record_early_stop(store, reason)
        return int(ExitCode.STOP)
    tasks_path = Path(args.tasks) if args.tasks else None
    if tasks_path is None and Path("tasks.yaml").exists():
        tasks_path = Path("tasks.yaml")
    if tasks_path is None:
        print(
            "autopilot run: no tasks file found "
            "(pass --tasks or create ./tasks.yaml)",
            file=sys.stderr,
        )
        return int(ExitCode.CONFIG_ERROR)
    from .registry import load_registry

    registry = load_registry(tasks_path)
    if args.dry_run:
        queue = Queue(registry.tasks, stop_after=registry.stop_after)
        queue.refresh_ready()
        tasks = queue.tasks()
        if args.max_tasks is not None:
            tasks = tasks[: max(0, args.max_tasks)]
        print(f"tasks={len(tasks)} file={tasks_path} mode=dry-run")
        if registry.stop_after is not None:
            print(f"stop_after={registry.stop_after}")
        if registry.endless.enabled:
            print(
                "endless=enabled "
                f"model={registry.endless.model} "
                f"repos={len(registry.endless.repos)} "
                f"max_consecutive_failures={registry.endless.max_consecutive_failures}"
            )
        for task in tasks:
            print(f"  {task.id}: {task.state.value} (retries={task.retries})")
        return int(ExitCode.OK)

    providers, profiles = _load_provider_layers(args)
    default_harness = getattr(args, "harness", None) or "opencode"
    preflight_harness(
        registry.tasks,
        default=default_harness,
        endless_harness=(
            (registry.endless.harness or default_harness)
            if getattr(registry.endless, "enabled", False)
            else None
        ),
    )
    provider_env_names = sorted(
        {
            name
            for spec in providers.all()
            for name in (
                ([spec.api_key_env] if spec.api_key_env else [])
                + list((spec.headers_env or {}).values())
            )
            if name
        }
    )
    ledger = Ledger(store.ledger_path)
    queue = Queue(
        registry.tasks,
        ledger=ledger,
        stop_after=registry.stop_after,
    )
    if args.rebuild_state:
        rebuilt = store.rebuild_from_ledger(ledger)
        ledger.append("state_rebuilt", tasks=len(rebuilt.get("tasks", [])))
    supervisor = Supervisor(
        queue,
        store,
        ledger,
        policy,
        registry=registry,
        providers=providers,
        profiles=profiles,
        harness_factory=task_harness_factory(
            default=default_harness,
            env_allowlist=provider_env_names,
        ),
        lease_ttl_s=registry.defaults.lease_seconds,
        max_tasks=args.max_tasks,
        pid_metadata={
            "tasks": str(tasks_path.resolve()),
            "state_dir": str(state_dir.resolve()),
        },
    )
    report = supervisor.run()
    summary = cost_summary(ledger.read_all())
    print(
        f"tasks={len(queue.tasks())} file={tasks_path} "
        f"mode=headless outcome={report.outcome.value}"
    )
    for task in queue.tasks():
        print(
            f"  {task.id}: {task.state.value} "
            f"(attempts={task.attempts}, retries={task.retries})"
        )
    print(
        "cost="
        f"reported_usd:{summary['reported_usd']:.4f} "
        f"estimated_usd:{summary['estimated_usd']:.4f} "
        f"unknown:{summary['unknown_count']} "
        f"blocked:{summary['blocked_count']}"
    )
    if report.stop_reason:
        print(f"stop_reason={report.stop_reason}")
    return int(_OUTCOME_EXIT[report.outcome])


def cmd_tui(args: argparse.Namespace) -> int:
    state_dir = _resolve_state_dir(args.state_dir)
    config_path = getattr(args, "supervision_config", None)
    supervision_config = load_supervision_config(config_path, state_dir=state_dir)
    env_banner = os.environ.get("AUTOPILOT_TUI_BANNER")
    if args.banner:
        banner = True
    elif env_banner is not None and str(env_banner).strip():
        banner = _env_flag(env_banner)
    else:
        banner = bool(supervision_config.tui.banner)
    if getattr(args, "export_snapshot", False):
        from autopilot.tui import export_snapshots

        print(
            export_snapshots(
                state_dir,
                banner=banner,
                view=getattr(args, "view", None),
                config_path=config_path,
            )
        )
        return int(ExitCode.OK)
    from autopilot.tui import run_tui

    controller = OperatorControls(state_dir)
    try:
        return int(
            run_tui(
                state_dir,
                banner=banner,
                controller=controller,
                config_path=config_path,
            )
        )
    except (ImportError, RuntimeError) as exc:
        print(f"autopilot tui unavailable: {exc}", file=sys.stderr)
        return int(ExitCode.CONFIG_ERROR)


def _cmd_control(args: argparse.Namespace, action: str) -> int:
    state_dir = _resolve_state_dir(args.state_dir)
    reason = str(getattr(args, "reason", "") or "")
    if action == "stop":
        result = apply_stop(state_dir, reason or "operator stop")
    elif action == "cost_brake":
        result = apply_cost_brake(state_dir, reason or "operator cost brake")
    else:
        result = apply_restart_stalled(state_dir, reason or "operator restart")
    print(result.message)
    return int(ExitCode.OK if result.ok else ExitCode.ERROR)


def cmd_health(args: argparse.Namespace) -> int:
    state_dir = _resolve_state_dir(args.state_dir)
    if getattr(args, "serve", False):
        supervision_config = load_supervision_config(
            getattr(args, "supervision_config", None),
            state_dir=state_dir,
        )
        host, port = resolve_health_bind(
            config=supervision_config,
            host=getattr(args, "host", None),
            port=getattr(args, "port", None),
        )
        return int(
            serve_health(
                state_dir,
                host=host,
                port=port,
                config=supervision_config,
            )
        )
    payload = health_payload(state_dir)
    if getattr(args, "json", False):
        import json

        print(json.dumps(payload, indent=2, sort_keys=True))
        return int(ExitCode.OK)
    supervisor = payload.get("supervisor", {})
    stall = payload.get("stall", {})
    print(
        f"health={payload.get('status')} ready={payload.get('ready')} "
        f"supervisor_status={supervisor.get('status')} "
        f"current_task={payload.get('current_task') or '-'} "
        f"stop_requested={payload.get('stop_requested')} "
        f"stop_reason={payload.get('stop_reason') or '-'} "
        f"stall_detected={stall.get('detected', False)}"
    )
    issues = payload.get("issues") or []
    if issues:
        print("issues=" + ",".join(str(item) for item in issues))
    return int(ExitCode.OK)


def cmd_check(args: argparse.Namespace) -> int:
    only_raw = str(getattr(args, "only", "") or "")
    only = [item.strip() for item in only_raw.split(",") if item.strip()]
    if only_raw.strip() and not only:
        print("autopilot check: no gate steps selected", file=sys.stderr)
        return int(ExitCode.CONFIG_ERROR)
    return int(
        run_check_command(
            root=getattr(args, "root", None),
            only=only,
            list_only=bool(getattr(args, "list", False)),
        )
    )


def cmd_stop(args: argparse.Namespace) -> int:
    return _cmd_control(args, "stop")


def cmd_cost_brake(args: argparse.Namespace) -> int:
    return _cmd_control(args, "cost_brake")


def cmd_restart_stalled(args: argparse.Namespace) -> int:
    return _cmd_control(args, "restart_stalled")


def cmd_retry(args: argparse.Namespace) -> int:
    state_dir = _resolve_state_dir(args.state_dir)
    result = apply_retry_blocked(
        state_dir,
        task_id=getattr(args, "task", None),
        reason=str(getattr(args, "reason", "") or "operator retry"),
    )
    print(result.message)
    return int(ExitCode.OK if result.ok else ExitCode.ERROR)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="autopilot",
        description="Autopilot: supervised, provider-agnostic coding-agent orchestration.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"autopilot {__version__}",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="run the queue headlessly (CI/cron/systemd)")
    run.add_argument("--tasks", help="path to tasks.yaml v2 (default: ./tasks.yaml)")
    run.add_argument("--state-dir", help="state directory (default: $AUTOPILOT_HOME)")
    run.add_argument("--dry-run", action="store_true", help="validate and print plan only")
    run.add_argument("--max-tasks", type=int, default=None, help="limit tasks processed/shown")
    run.add_argument(
        "--providers-config",
        help="path to provider registry JSON (default: $AUTOPILOT_PROVIDERS_CONFIG)",
    )
    run.add_argument(
        "--model-profiles",
        help="path to model profiles JSON (default: $AUTOPILOT_MODEL_PROFILES)",
    )
    run.add_argument(
        "--rebuild-state",
        action="store_true",
        help="rebuild state.json from ledger.jsonl before running",
    )
    run.add_argument(
        "--harness",
        default=None,
        help="default harness name (default: opencode; per-task harness overrides)",
    )
    run.set_defaults(func=cmd_run)

    tui = sub.add_parser("tui", help="open the terminal operator view")
    tui.add_argument("--state-dir", help="state directory (default: $AUTOPILOT_HOME)")
    tui.add_argument(
        "--supervision-config",
        help="central supervision config JSON (default: $AUTOPILOT_SUPERVISION_CONFIG or config/supervision.json)",
    )
    tui.add_argument(
        "--banner", action="store_true", help="show the optional ASCII-art header"
    )
    tui.add_argument(
        "--export-snapshot",
        action="store_true",
        help="print read-only TUI snapshots from state and exit",
    )
    tui.add_argument(
        "--view",
        choices=("queue", "ledger", "cost", "providers", "status"),
        help="limit --export-snapshot to one view",
    )
    tui.set_defaults(func=cmd_tui)

    stop = sub.add_parser("stop", help="request a graceful STOP (shared policy path)")
    stop.add_argument("--state-dir", help="state directory (default: $AUTOPILOT_HOME)")
    stop.add_argument("--reason", default="operator stop")
    stop.set_defaults(func=cmd_stop)

    brake = sub.add_parser("cost-brake", help="engage the emergency cost brake")
    brake.add_argument("--state-dir", help="state directory (default: $AUTOPILOT_HOME)")
    brake.add_argument("--reason", default="operator cost brake")
    brake.set_defaults(func=cmd_cost_brake)

    restart = sub.add_parser(
        "restart-stalled", help="requeue a stalled task through policy gates"
    )
    restart.add_argument("--state-dir", help="state directory (default: $AUTOPILOT_HOME)")
    restart.add_argument("--reason", default="operator restart")
    restart.set_defaults(func=cmd_restart_stalled)

    retry = sub.add_parser(
        "retry", help="requeue blocked/failed tasks so a rerun processes them"
    )
    retry.add_argument("--state-dir", help="state directory (default: $AUTOPILOT_HOME)")
    retry.add_argument("--task", default=None, help="specific task id to requeue")
    retry.add_argument("--reason", default="operator retry")
    retry.set_defaults(func=cmd_retry)

    health = sub.add_parser(
        "health", help="print or serve the minimal local health endpoint"
    )
    health.add_argument("--state-dir", help="state directory (default: $AUTOPILOT_HOME)")
    health.add_argument("--json", action="store_true", help="print JSON payload")
    health.add_argument(
        "--serve", action="store_true", help="serve GET /health on loopback"
    )
    health.add_argument(
        "--supervision-config",
        help="central supervision config JSON (default: $AUTOPILOT_SUPERVISION_CONFIG or config/supervision.json)",
    )
    health.add_argument(
        "--host", default=None, help="bind host (default from supervision config)"
    )
    health.add_argument(
        "--port", type=int, default=None, help="bind port (default from supervision config)"
    )
    health.set_defaults(func=cmd_health)

    check = sub.add_parser(
        "check", help="run the shared release gate (unit + product smoke)"
    )
    check.add_argument("--root", default=None, help="repository root (default: cwd)")
    check.add_argument(
        "--only",
        default="",
        help="comma-separated gate steps to run",
    )
    check.add_argument(
        "--list", action="store_true", help="list gate step names and exit"
    )
    check.set_defaults(func=cmd_check)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return int(ExitCode.CONFIG_ERROR)
    except AutopilotError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return int(ExitCode.ERROR)
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return int(ExitCode.ERROR)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
