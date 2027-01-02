# SPDX-License-Identifier: Apache-2.0
"""Neutral watchdog: check, fix (PID-safe restart), loop, orphan cleanup.

Plan section: 7 (supervision modes, PID-safe restart semantics, duplicate
leader refusal, orphan cleanup, STOP respected, alerting on crashes/orphans)
and section 4 (STOP semantics: watchdog must not "fix" a stopped run).
Boundary: stdlib plus core state/ledger/process helpers and sibling
supervision health/alerts modules only; no provider or harness
implementations, no TUI imports, no legacy code.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from autopilot.core.errors import ConfigError
from autopilot.core.ledger import Ledger, redact_text
from autopilot.core.process import (
    PID_FILENAME,
    clear_pid_file,
    process_group_alive,
    read_pid_file,
    supervisor_leader_alive,
    supervisor_lock_held,
    terminate_process_group,
)
from autopilot.core.state import StateStore
from .alerts import AlertManager, emit_alerts_from_ledger
from .config import SupervisionConfig, load_supervision_config
from .health import HealthStatus, evaluate_health, health_payload

_ACTIVE_STATES = frozenset({"claimed", "running", "verifying"})
_QUEUED_STATES = frozenset({"pending", "ready", "claimed", "running", "verifying"})
_TERMINAL_STATUSES = frozenset(
    {
        "completed",
        "partial_failure",
        "stopped_after_boundary",
        "stopped",
        "stalled",
        "cost_stopped",
    }
)
_WATCHDOG_STATE = "watchdog-state.json"
_WATCHDOG_LOCK = "watchdog.lock"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _env_int(raw: str | None, default: int) -> int:
    if raw is None or not str(raw).strip():
        return default
    try:
        return max(1, int(str(raw).strip()))
    except ValueError:
        return default


def _safe_nonneg_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return default


@dataclass(frozen=True)
class WatchdogReport:
    action: str
    health: str
    stopped: bool
    issues: tuple[str, ...] = field(default_factory=tuple)
    detail: str = ""
    healthy: bool = True
    pid: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "health": self.health,
            "stopped": self.stopped,
            "issues": list(self.issues),
            "detail": self.detail,
            "healthy": self.healthy,
            "pid": self.pid,
        }


class WatchdogHooks:
    """Check/fix/loop supervision hooks with real process restart semantics."""

    def __init__(
        self,
        state_dir: Path,
        *,
        tasks_path: Path | str | None = None,
        log_file: Path | str | None = None,
        startup_wait_s: float | None = None,
        max_consecutive_failures: int | None = None,
        env: Mapping[str, str] | None = None,
        config: SupervisionConfig | None = None,
        config_path: Path | str | None = None,
    ) -> None:
        self.state_dir = Path(state_dir)
        self.store = StateStore(self.state_dir)
        self.env = os.environ if env is None else env
        self.config = config or load_supervision_config(
            config_path, state_dir=self.state_dir, env=self.env
        )
        self.loop_interval_seconds = float(
            self.config.watchdog.interval_seconds
        )
        self.tasks_path = Path(tasks_path) if tasks_path else None
        if log_file is not None:
            self.log_path = Path(log_file)
        else:
            configured = str(self.env.get("AUTOPILOT_WATCHDOG_LOG", "")).strip()
            if configured:
                self.log_path = Path(configured)
            else:
                log_value = Path(self.config.watchdog.log_file)
                self.log_path = (
                    log_value
                    if log_value.is_absolute()
                    else self.state_dir / log_value
                )
        wait = (
            self.config.watchdog.startup_wait_seconds
            if startup_wait_s is None
            else startup_wait_s
        )
        self.startup_wait_s = max(0.0, float(wait))
        if max_consecutive_failures is not None:
            self.max_consecutive_failures = max(1, int(max_consecutive_failures))
        else:
            env_max = self.env.get("AUTOPILOT_WATCHDOG_MAX_FAILURES")
            if env_max is not None and str(env_max).strip():
                self.max_consecutive_failures = _env_int(
                    env_max, self.config.watchdog.max_consecutive_failures
                )
            else:
                self.max_consecutive_failures = max(
                    1, int(self.config.watchdog.max_consecutive_failures)
                )
        self.watchdog_state_path = self.state_dir / _WATCHDOG_STATE

    # -- logging / watchdog state ---------------------------------------
    def _log(self, message: str) -> None:
        line = f"{_utc_now()} {redact_text(message, limit=1000)}\n"
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as handle:
                handle.write(line)
                handle.flush()
        except OSError:
            pass

    def _load_watchdog_state(self) -> dict[str, Any]:
        if not self.watchdog_state_path.exists():
            return {
                "consecutive_failures": 0,
                "last_failure": None,
                "suppressed_alerted": False,
            }
        try:
            parsed = json.loads(
                self.watchdog_state_path.read_text(encoding="utf-8")
            )
        except (OSError, ValueError, RecursionError):
            parsed = {}
        if not isinstance(parsed, dict):
            parsed = {}
        return {
            "consecutive_failures": _safe_nonneg_int(
                parsed.get("consecutive_failures", 0)
            ),
            "last_failure": parsed.get("last_failure"),
            "suppressed_alerted": bool(parsed.get("suppressed_alerted", False)),
        }

    def _save_watchdog_state(self, state: Mapping[str, Any]) -> None:
        tmp: Path | None = None
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                dir=str(self.state_dir),
                prefix=f"{self.watchdog_state_path.name}.",
                suffix=".tmp",
            )
            tmp = Path(tmp_name)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(dict(state), handle, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
            os.replace(tmp, self.watchdog_state_path)
        except OSError:
            if tmp is not None:
                try:
                    tmp.unlink()
                except OSError:
                    pass

    def _emit_alerts(self) -> None:
        try:
            emit_alerts_from_ledger(self.state_dir)
        except Exception:
            pass

    def _alert(
        self,
        event: str,
        message: str,
        *,
        severity: str = "warning",
        data: Mapping[str, Any] | None = None,
    ) -> None:
        try:
            AlertManager(self.state_dir).emit(
                event,
                message,
                severity=severity,
                data=dict(data or {}),
                source="watchdog",
            )
        except Exception:
            pass

    # -- check -----------------------------------------------------------
    def check(self) -> WatchdogReport:
        state = self.store.load()
        issues: list[str] = []
        if self.store.recovered_from is not None:
            issues.append("state_quarantined")
        stopped = self.store.stop_requested()
        payload = health_payload(
            self.state_dir,
            state=state,
            issues=tuple(issues),
        )
        self._emit_alerts()
        if payload.get("supervisor", {}).get("leader_alive"):
            wd_state = self._load_watchdog_state()
            if _safe_nonneg_int(wd_state.get("consecutive_failures", 0)) > 0:
                wd_state["consecutive_failures"] = 0
                wd_state["suppressed_alerted"] = False
                self._save_watchdog_state(wd_state)
        payload_issues = tuple(str(item) for item in payload.get("issues", []))
        critical = {
            "state_quarantined",
            "stale_supervisor_pid",
            "supervisor_not_running",
            "ledger_unreadable",
            "restart_failed",
            "restart_limit_reached",
        }
        healthy = (
            str(payload.get("status")) in {"idle", "running", "stopped"}
            and not any(issue in critical for issue in payload_issues)
        )
        report = WatchdogReport(
            action="check",
            health=str(payload.get("status") or "idle"),
            stopped=stopped,
            issues=payload_issues,
            detail=str(payload.get("detail") or ""),
            healthy=healthy,
            pid=payload.get("supervisor", {}).get("pid"),
        )
        self._log(
            f"check health={report.health} healthy={report.healthy} "
            f"stopped={report.stopped} issues={','.join(report.issues) or '-'}"
        )
        return report

    # -- repair helpers --------------------------------------------------
    def _resolve_tasks_path(
        self,
        *,
        pid_entry: Mapping[str, Any] | None,
        state: Mapping[str, Any],
    ) -> Path | None:
        candidates: list[Path] = []
        if self.tasks_path is not None:
            candidates.append(self.tasks_path)
        env_tasks = str(self.env.get("AUTOPILOT_TASKS", "")).strip()
        if env_tasks:
            candidates.append(Path(env_tasks))
        if isinstance(pid_entry, Mapping) and pid_entry.get("tasks"):
            candidates.append(Path(str(pid_entry["tasks"])))
        if state.get("tasks_file"):
            candidates.append(Path(str(state["tasks_file"])))
        candidates.append(self.state_dir / "tasks.yaml")
        candidates.append(Path.cwd() / "tasks.yaml")
        for candidate in candidates:
            try:
                if candidate.exists():
                    return candidate
            except OSError:
                continue
        return None

    def _needs_restart(
        self, state: Mapping[str, Any], tasks_path: Path | None
    ) -> bool:
        if not state:
            return bool(tasks_path is not None and tasks_path.exists())
        status = str(state.get("status") or "")
        if status in _TERMINAL_STATUSES:
            return False
        tasks = state.get("tasks")
        if isinstance(tasks, list):
            if any(
                isinstance(task, Mapping)
                and str(task.get("state", "")) in _QUEUED_STATES
                for task in tasks
            ):
                return True
            if tasks and status != "running":
                return False
        if status == "running":
            return True
        return bool(tasks_path is not None and tasks_path.exists())

    def _recover_stale_tasks(self, state: dict[str, Any]) -> int:
        if supervisor_lock_held(self.state_dir):
            # A live leader owns queue reconciliation: requeueing its tasks
            # would duplicate work. The flock (released automatically on
            # leader exit) is authoritative even when the exported
            # active_pgid or PID entry is stale/missing.
            return 0
        tasks = state.get("tasks")
        if not isinstance(tasks, list):
            return 0
        original_status = str(state.get("status") or "")
        recovered = 0
        ledger = Ledger(self.store.ledger_path)
        for task in tasks:
            if not isinstance(task, dict):
                continue
            old = str(task.get("state") or "")
            if old not in _ACTIVE_STATES:
                continue
            try:
                attempts = max(0, int(task.get("attempts", 0)))
                retries = max(0, int(task.get("retries", 0)))
            except (TypeError, ValueError, OverflowError):
                attempts, retries = 0, 0
            exhausted = attempts > retries
            task["state"] = "blocked" if exhausted else "ready"
            task["lease_owner"] = None
            task["leased_at"] = None
            task["lease_expires_at"] = None
            task["last_error"] = (
                "retries_exhausted" if exhausted else "stale_lease_recovered"
            )
            recovered += 1
            ledger.append(
                "stale_lease_recovered",
                task_id=str(task.get("id") or ""),
                old=old,
                new="blocked" if exhausted else "ready",
                reason="retries_exhausted" if exhausted else "supervisor_dead",
                source="watchdog",
            )
        if recovered:
            if original_status not in _TERMINAL_STATUSES:
                state["status"] = "ready"
            state["running"] = False
            state["current_task"] = None
            state["active_pgid"] = None
        return recovered

    def _cleanup_orphans(
        self, state: dict[str, Any], *, stopped: bool
    ) -> tuple[bool, int | None]:
        if stopped:
            return False, None
        if supervisor_lock_held(self.state_dir):
            # A live supervisor's active_pgid is not an orphan; killing it
            # would disrupt running work. The lock is authoritative even if
            # the exported active_pgid/pid entry are stale.
            return False, None
        raw_pgid = state.get("active_pgid")
        if raw_pgid is None:
            return False, None
        pgid: int | None = None
        if not isinstance(raw_pgid, bool):
            try:
                pgid = int(raw_pgid)
            except (TypeError, ValueError):
                pgid = None
        if pgid is None or pgid <= 1:
            state["active_pgid"] = None
            return True, None
        if not process_group_alive(pgid):
            state["active_pgid"] = None
            return True, None
        terminated = terminate_process_group(pgid)
        state["active_pgid"] = None
        Ledger(self.store.ledger_path).append(
            "orphan_process_cleaned",
            pgid=pgid,
            terminated=bool(terminated),
            source="watchdog",
        )
        self._alert(
            "orphan_process",
            f"cleaned orphaned process group {pgid}",
            severity="warning",
            data={"pgid": pgid, "terminated": bool(terminated)},
        )
        self._log(f"orphan process group cleaned pgid={pgid} terminated={terminated}")
        return True, pgid

    def _spawn_supervisor(self, tasks_path: Path) -> tuple[bool, int, str, int | None]:
        """Spawn the headless supervisor in its own session and verify startup."""
        self.store.ensure_dir()
        log_dir = self.state_dir / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        supervisor_log = log_dir / "supervisor.log"
        env = dict(self.env)
        env["AUTOPILOT_HOME"] = str(self.state_dir)
        command = [
            sys.executable,
            "-m",
            "autopilot.cli.main",
            "run",
            "--tasks",
            str(tasks_path),
            "--state-dir",
            str(self.state_dir),
        ]
        try:
            with supervisor_log.open("a", encoding="utf-8") as handle:
                proc = subprocess.Popen(
                    command,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=handle,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
        except OSError as exc:
            return False, -1, f"spawn_error:{exc.__class__.__name__}", None
        self._log(f"spawned supervisor pid={proc.pid} tasks={tasks_path}")
        deadline = time.monotonic() + self.startup_wait_s
        while time.monotonic() < deadline:
            rc = proc.poll()
            if rc is not None:
                tail = self._log_tail(supervisor_log)
                if rc == 0:
                    return True, rc, tail, proc.pid
                return False, rc, tail, proc.pid
            time.sleep(0.05)
        rc = proc.poll()
        if rc is not None:
            tail = self._log_tail(supervisor_log)
            return rc == 0, rc, tail, proc.pid
        return True, 0, "", proc.pid

    @staticmethod
    def _log_tail(path: Path, *, lines: int = 8, limit: int = 600) -> str:
        try:
            content = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return ""
        text = "\n".join(content[-lines:])
        return redact_text(text, limit=limit)

    # -- fix -------------------------------------------------------------
    def _acquire_fix_lock(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        handle = (self.state_dir / _WATCHDOG_LOCK).open("a+", encoding="utf-8")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return None
        try:
            handle.seek(0)
            handle.truncate()
            handle.write(f"{os.getpid()}\n")
            handle.flush()
        except OSError:
            pass
        return handle

    @staticmethod
    def _release_fix_lock(handle) -> None:
        if handle is None:
            return
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            handle.close()
        except OSError:
            pass

    def fix(self) -> WatchdogReport:
        """Repair safe issues; never clears STOP or starts a stopped run."""
        lock = self._acquire_fix_lock()
        if lock is None:
            check = self.check()
            self._log("fix skipped: another watchdog fix is running")
            return WatchdogReport(
                action="none",
                health=check.health,
                stopped=check.stopped,
                issues=check.issues + ("watchdog_busy",),
                detail="another watchdog fix is running",
                healthy=check.healthy,
                pid=check.pid,
            )
        try:
            return self._fix_locked()
        finally:
            self._release_fix_lock(lock)

    def _fix_locked(self) -> WatchdogReport:
        check = self.check()
        if check.stopped:
            self._log("fix skipped: STOP active")
            return WatchdogReport(
                action="none",
                health=HealthStatus.STOPPED.value,
                stopped=True,
                issues=check.issues,
                detail="STOP active; watchdog will not resume work",
                healthy=True,
            )
        if "state_quarantined" in check.issues:
            # Rebuild the task queue from the ledger before writing any
            # state. The ledger outlives a corrupt/partial state.json and
            # holds task transitions/completions; replacing it with an empty
            # task list would make the next run redo completed work.
            rebuilt = self.store.rebuild_from_ledger(save=False)
            tasks = rebuilt.get("tasks")
            if isinstance(tasks, list) and tasks:
                rebuilt["recovered"] = True
                rebuilt["recovered_from_ledger"] = True
                self.store.save(rebuilt)
                self._log(
                    "quarantined corrupt state and rebuilt "
                    f"{len(tasks)} task(s) from ledger"
                )
                return WatchdogReport(
                    action="quarantined_state",
                    health=HealthStatus.IDLE.value,
                    stopped=False,
                    issues=check.issues,
                    detail=(
                        "corrupt state quarantined; rebuilt "
                        f"{len(tasks)} task(s) from ledger"
                    ),
                    healthy=True,
                )
            state = self.store.load()
            self.store.save({"recovered": True, "tasks": state.get("tasks", [])})
            self._log("quarantined corrupt state and wrote clean state")
            return WatchdogReport(
                action="quarantined_state",
                health=HealthStatus.IDLE.value,
                stopped=False,
                issues=check.issues,
                detail="corrupt state quarantined; clean state written",
                healthy=True,
            )

        pid_path = self.state_dir / PID_FILENAME
        pid_entry = read_pid_file(pid_path)
        if supervisor_leader_alive(pid_entry, self.state_dir):
            # The held leader lock can prove liveness without a PID entry (the
            # supervisor exports the PID file only after acquiring the lock),
            # so the entry may legitimately be missing here.
            alive_pid = (
                pid_entry.get("pid") if isinstance(pid_entry, Mapping) else None
            )
            self._log(f"fix no-op: supervisor alive pid={alive_pid}")
            return WatchdogReport(
                action="none",
                health=check.health,
                stopped=False,
                issues=check.issues,
                detail="supervisor already running",
                healthy=check.healthy,
                pid=(int(alive_pid) if str(alive_pid).isdigit() else None),
            )
        if pid_entry is not None and not supervisor_leader_alive(
            pid_entry, self.state_dir
        ):
            try:
                stale_pid = int(pid_entry.get("pid"))
            except (TypeError, ValueError):
                stale_pid = None
            clear_pid_file(pid_path, expected_pid=stale_pid)
            Ledger(self.store.ledger_path).append(
                "watchdog_stale_pid_cleared",
                pid=pid_entry.get("pid"),
                source="watchdog",
            )
            self._log(f"cleared stale pid file pid={pid_entry.get('pid')}")

        state = self.store.load()
        tasks_path = self._resolve_tasks_path(pid_entry=pid_entry, state=state)
        orphan_cleaned, orphan_pgid = self._cleanup_orphans(
            state, stopped=False
        )
        if orphan_cleaned:
            self.store.save(state)
        recovered = self._recover_stale_tasks(state)
        if recovered:
            self.store.save(state)
            self._log(f"requeued {recovered} stale active task(s)")
        # Re-read after any non-restarting repair (stale PID clear, orphan
        # cleanup, stale recovery) so the report reflects post-repair state.
        # Returning the pre-repair snapshot would report a cleared stale PID
        # (and its degraded issue) as still present.
        recomputed = self.check()
        if not self._needs_restart(state, tasks_path):
            if orphan_pgid is not None:
                return WatchdogReport(
                    action="orphan_cleaned",
                    health=recomputed.health,
                    stopped=False,
                    issues=recomputed.issues,
                    detail=f"orphaned process group {orphan_pgid} cleaned",
                    healthy=recomputed.healthy,
                )
            detail = (
                "cleared stale active_pgid"
                if orphan_cleaned
                else "no repair needed"
            )
            self._log(f"fix no-op: {detail}")
            return WatchdogReport(
                action="none",
                health=recomputed.health,
                stopped=False,
                issues=recomputed.issues,
                detail=detail,
                healthy=recomputed.healthy,
            )
        if tasks_path is None:
            self._log("fix no-op: no tasks file found for restart")
            return WatchdogReport(
                action="none",
                health=recomputed.health,
                stopped=False,
                issues=recomputed.issues + ("tasks_file_missing",),
                detail="no tasks file found for restart",
                healthy=False,
            )

        wd_state = self._load_watchdog_state()
        failures = _safe_nonneg_int(wd_state.get("consecutive_failures", 0))
        if failures >= self.max_consecutive_failures:
            if not wd_state.get("suppressed_alerted"):
                self._alert(
                    "crash",
                    f"supervisor restart suppressed after {failures} failures",
                    severity="critical",
                    data={
                        "consecutive_failures": failures,
                        "last_failure": wd_state.get("last_failure"),
                        "reason": "restart_limit_reached",
                    },
                )
                wd_state["suppressed_alerted"] = True
                self._save_watchdog_state(wd_state)
            self._log("fix suppressed: restart failure limit reached")
            return WatchdogReport(
                action="restart_suppressed",
                health=HealthStatus.DEGRADED.value,
                stopped=False,
                issues=recomputed.issues + ("restart_limit_reached",),
                detail=(
                    f"restart suppressed after {failures} consecutive failures; "
                    "inspect logs and clear watchdog-state.json"
                ),
                healthy=False,
            )

        crash_detected = bool(
            (pid_entry is not None and not supervisor_leader_alive(
                pid_entry, self.state_dir
            ))
            or any(
                issue in check.issues
                for issue in ("stale_supervisor_pid", "supervisor_not_running")
            )
        )
        if crash_detected:
            self._alert(
                "crash",
                "supervisor down; attempting PID-safe restart",
                severity="critical",
                data={
                    "old_pid": pid_entry.get("pid") if isinstance(pid_entry, Mapping) else None,
                    "issues": list(check.issues),
                    "tasks": str(tasks_path),
                },
            )
        ok, rc, tail, child_pid = self._spawn_supervisor(tasks_path)
        ledger = Ledger(self.store.ledger_path)
        if ok:
            ledger.append(
                "watchdog_restart",
                pid=child_pid,
                exit_code=rc,
                tasks=str(tasks_path),
                state_dir=str(self.state_dir),
                source="watchdog",
            )
            wd_state["consecutive_failures"] = 0
            wd_state["last_failure"] = None
            wd_state["suppressed_alerted"] = False
            self._save_watchdog_state(wd_state)
            self._log(f"restart ok pid={child_pid} rc={rc}")
            if _wait_for_supervisor_leader(self.state_dir, child_pid):
                # Return a fresh report now that the new leader is verifiable;
                # the pre-repair snapshot can still show the cleared stale
                # PID (and its degraded issue).
                recomputed = self.check()
                health = recomputed.health
                issues = recomputed.issues
                healthy = recomputed.healthy
            else:
                health = (
                    HealthStatus.RUNNING.value
                    if rc == 0 and child_pid
                    else recomputed.health
                )
                issues = recomputed.issues
                healthy = True
            return WatchdogReport(
                action="restarted",
                health=health,
                stopped=False,
                issues=issues,
                detail=f"restarted supervisor pid={child_pid}",
                healthy=healthy,
                pid=child_pid,
            )
        failures += 1
        failure = {
            "ts": _utc_now(),
            "exit_code": rc,
            "log_tail": tail,
            "tasks": str(tasks_path),
        }
        wd_state["consecutive_failures"] = failures
        wd_state["last_failure"] = failure
        self._save_watchdog_state(wd_state)
        ledger.append(
            "watchdog_restart_failed",
            pid=child_pid,
            exit_code=rc,
            consecutive_failures=failures,
            log_tail=tail,
            source="watchdog",
        )
        self._alert(
            "crash",
            f"supervisor restart failed (exit {rc})",
            severity="critical",
            data=failure,
        )
        self._log(f"restart failed exit_code={rc} failures={failures} tail={tail}")
        return WatchdogReport(
            action="restart_failed",
            health=HealthStatus.DEGRADED.value,
            stopped=False,
            issues=check.issues + ("restart_failed",),
            detail=f"supervisor restart failed (exit {rc}): {tail}",
            healthy=False,
            pid=child_pid,
        )

    # -- loop ------------------------------------------------------------
    def loop(
        self,
        iterations: int = 1,
        interval_s: float = 0.0,
        *,
        repair: bool = False,
    ) -> list[WatchdogReport]:
        reports: list[WatchdogReport] = []
        for index in range(max(0, int(iterations))):
            reports.append(self.fix() if repair else self.check())
            if index + 1 < iterations and interval_s > 0:
                time.sleep(interval_s)
        return reports


def _wait_for_supervisor_leader(
    state_dir: Path, pid: int, *, timeout_s: float = 2.0
) -> bool:
    """Wait until the state dir publishes ``pid`` as the live leader."""
    deadline = time.monotonic() + timeout_s
    pid_path = Path(state_dir) / PID_FILENAME
    while True:
        entry = read_pid_file(pid_path)
        if entry is not None:
            try:
                current = int(entry.get("pid"))
            except (TypeError, ValueError, OverflowError):
                current = -1
            if current == int(pid) and supervisor_leader_alive(entry, state_dir):
                return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)


def _resolve_state_dir(raw: str | None) -> Path:
    if raw:
        return Path(raw)
    env = os.environ.get("AUTOPILOT_HOME", "").strip()
    if env:
        return Path(env)
    return Path.home() / ".local" / "state" / "autopilot"


def _print_report(report: WatchdogReport, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(report.to_dict(), sort_keys=True))
        return
    print(
        f"watchdog action={report.action} health={report.health} "
        f"healthy={report.healthy} stopped={report.stopped} "
        f"issues={','.join(report.issues) or '-'} detail={report.detail}"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="autopilot-watchdog",
        description="Neutral Autopilot watchdog: check, fix, or loop.",
    )
    parser.add_argument("--state-dir", help="state directory (default: $AUTOPILOT_HOME)")
    parser.add_argument("--tasks", help="tasks.yaml path for restarts")
    parser.add_argument("--log-file", help="watchdog log file path")
    parser.add_argument(
        "--supervision-config",
        help="central supervision config JSON (default: $AUTOPILOT_SUPERVISION_CONFIG or config/supervision.json)",
    )
    parser.add_argument("--startup-wait", type=float, default=None)
    parser.add_argument("--max-failures", type=int, default=None)
    parser.add_argument("--json", action="store_true", help="print JSON report")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="report health only")
    group.add_argument("--fix", action="store_true", help="repair/restart if needed")
    group.add_argument(
        "--loop",
        nargs="?",
        const=-1.0,
        type=float,
        default=None,
        help="supervise continuously (optional interval seconds; default from config)",
    )
    parser.add_argument("--interval", type=float, default=None)
    parser.add_argument("--iterations", type=int, default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.iterations is not None and args.iterations < 0:
        print("watchdog: --iterations must be >= 0", file=sys.stderr)
        return 2
    state_dir = _resolve_state_dir(args.state_dir)
    try:
        hooks = WatchdogHooks(
            state_dir,
            tasks_path=args.tasks,
            log_file=args.log_file,
            startup_wait_s=args.startup_wait,
            max_consecutive_failures=args.max_failures,
            config_path=args.supervision_config,
        )
    except (ConfigError, OSError) as exc:
        print(f"watchdog configuration error: {exc}", file=sys.stderr)
        return 2
    if args.loop is not None:
        if args.interval is not None:
            interval = max(0.0, float(args.interval))
        elif args.loop < 0:
            interval = max(0.0, float(hooks.loop_interval_seconds))
        else:
            interval = max(0.0, float(args.loop))
        iterations = args.iterations
        last = WatchdogReport(action="check", health="idle", stopped=False)
        try:
            index = 0
            while iterations is None or index < max(0, int(iterations)):
                last = hooks.fix()
                _print_report(last, as_json=args.json)
                index += 1
                if iterations is not None and index >= int(iterations):
                    break
                if interval > 0:
                    time.sleep(interval)
        except KeyboardInterrupt:
            return 0
        return 0 if last.healthy else 1
    if args.fix:
        report = hooks.fix()
    else:
        report = hooks.check()
    _print_report(report, as_json=args.json)
    return 0 if report.healthy else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
