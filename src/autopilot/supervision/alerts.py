# SPDX-License-Identifier: Apache-2.0
"""Alerting: timestamp+event dedupe, redacted delivery, visible failures.

Plan section: 7 (alerting supports dedupe by incident key, delivery-rate
limits, and user-configurable destinations such as log, stdout, optional
webhook, or optional command; distinguishes cost-burn, crashes, stalls, and
phase ends) and WS-6.
Boundary: stdlib plus core ledger redaction helpers only; never imports
provider/harness implementations, TUI, or legacy code.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import signal
import subprocess
import tempfile
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from autopilot.core.ledger import Ledger, redact_text, scrub
from .config import AlertConfig, SupervisionConfig, load_supervision_config

_ALERT_LOG = "alerts.jsonl"
_ALERT_STATE = "alerts-state.json"
_MAX_SEEN = 1000
_MAX_ALERTED = 5000
_MAX_FAILURES = 100


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _env_flag(raw: str | None) -> bool:
    return str(raw or "").strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(raw: str | None, default: int) -> int:
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(str(raw).strip())
    except ValueError:
        return default
    if value < 0:
        # Negative values are invalid input, not a request to disable the
        # limit: 0 is the "unlimited" sentinel, so clamping negatives to 0
        # would silently fail open. Fall back to the configured default
        # (the safe direction), matching the JSON config parser which
        # rejects negatives outright.
        return default
    return value


def _safe_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return default


def _kill_process_group(proc: subprocess.Popen[str]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass


def _parse_timestamp(raw: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


@dataclass(frozen=True)
class AlertDelivery:
    """Outcome of one alert emission (dedupe, rate limit, destinations)."""

    event: str
    ts: str
    dedupe_key: str
    delivered: bool
    deduped: bool = False
    rate_limited: bool = False
    destinations: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "event": self.event,
            "ts": self.ts,
            "dedupe_key": self.dedupe_key,
            "delivered": self.delivered,
            "deduped": self.deduped,
            "rate_limited": self.rate_limited,
            "destinations": list(self.destinations),
            "errors": list(self.errors),
            "message": self.message,
        }


class AlertManager:
    """Deduplicating alert dispatcher backed by local state and log files."""

    def __init__(
        self,
        state_dir: Path,
        *,
        log_path: Path | None = None,
        stdout: bool | None = None,
        webhook: str | None = None,
        command: str | None = None,
        max_per_minute: int | None = None,
        dedupe_window_seconds: float | None = None,
        env: Mapping[str, str] | None = None,
        webhook_timeout_s: float | None = None,
        command_timeout_s: float | None = None,
        config: SupervisionConfig | None = None,
        config_path: Path | str | None = None,
    ) -> None:
        source = os.environ if env is None else env
        self.state_dir = Path(state_dir)
        self.config = config or load_supervision_config(
            config_path, state_dir=self.state_dir, env=source
        )
        alert_cfg: AlertConfig = self.config.alerts
        self.state_path = self.state_dir / _ALERT_STATE
        configured_log = str(source.get("AUTOPILOT_ALERT_LOG", "") or "").strip()
        if log_path is not None:
            self.log_path = Path(log_path)
        elif configured_log:
            self.log_path = Path(configured_log)
        else:
            log_value = Path(alert_cfg.log_file)
            self.log_path = (
                log_value if log_value.is_absolute() else self.state_dir / log_value
            )
        if stdout is not None:
            self.stdout = bool(stdout)
        elif "AUTOPILOT_ALERT_STDOUT" in source:
            self.stdout = _env_flag(source.get("AUTOPILOT_ALERT_STDOUT"))
        else:
            self.stdout = bool(alert_cfg.stdout)
        env_webhook = str(source.get("AUTOPILOT_ALERT_WEBHOOK", "") or "").strip()
        self.webhook = (
            webhook
            if webhook is not None
            else env_webhook or alert_cfg.webhook
        )
        env_command = str(source.get("AUTOPILOT_ALERT_COMMAND", "") or "").strip()
        self.command = (
            command
            if command is not None
            else env_command or alert_cfg.command
        )
        env_rate = source.get("AUTOPILOT_ALERT_MAX_PER_MINUTE")
        if max_per_minute is not None:
            self.max_per_minute = max(0, int(max_per_minute))
        elif env_rate is not None and str(env_rate).strip():
            self.max_per_minute = _parse_int(env_rate, alert_cfg.max_per_minute)
        else:
            self.max_per_minute = int(alert_cfg.max_per_minute)
        self.dedupe_window_seconds = max(
            0.0,
            (
                float(dedupe_window_seconds)
                if dedupe_window_seconds is not None
                else float(alert_cfg.dedupe_window_seconds)
            ),
        )
        self.webhook_timeout_s = (
            float(webhook_timeout_s)
            if webhook_timeout_s is not None
            else float(alert_cfg.webhook_timeout_seconds)
        )
        self.command_timeout_s = (
            float(command_timeout_s)
            if command_timeout_s is not None
            else float(alert_cfg.command_timeout_seconds)
        )

    # -- state -----------------------------------------------------------
    def _load_state(self) -> dict[str, Any]:
        if not self.state_path.exists():
            return {
                "seen": [],
                "alerted": [],
                "recent": [],
                "duplicates": 0,
                "rate_limited": 0,
                "delivered": 0,
                "delivery_failures": [],
            }
        try:
            parsed = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            parsed = {}
        if not isinstance(parsed, dict):
            parsed = {}
        state = {
            "seen": parsed.get("seen") if isinstance(parsed.get("seen"), list) else [],
            "alerted": (
                parsed.get("alerted")
                if isinstance(parsed.get("alerted"), list)
                else []
            ),
            "recent": (
                parsed.get("recent") if isinstance(parsed.get("recent"), list) else []
            ),
            "duplicates": _safe_int(parsed.get("duplicates", 0)),
            "rate_limited": _safe_int(parsed.get("rate_limited", 0)),
            "delivered": _safe_int(parsed.get("delivered", 0)),
            "delivery_failures": (
                parsed.get("delivery_failures")
                if isinstance(parsed.get("delivery_failures"), list)
                else []
            ),
        }
        return state

    def _save_state(self, state: Mapping[str, Any]) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.state_dir),
            prefix=f"{self.state_path.name}.",
            suffix=".tmp",
        )
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(state, handle, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.state_path)
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise

    def _prune_seen(self, seen: list[str], now_ts: str) -> list[str]:
        """Drop dedupe keys older than the configured dedupe window."""
        now = _parse_timestamp(now_ts)
        if now is None:
            return seen
        kept: list[str] = []
        for item in seen:
            if item.startswith("legacy:"):
                # Stable content-hash keys for legacy ledger events without a
                # timestamp never expire; repeated backfills must dedupe.
                kept.append(item)
                continue
            raw_ts = item.split("|", 1)[0]
            then = _parse_timestamp(raw_ts)
            if then is None:
                # Unparseable dedupe keys can never expire; drop them.
                continue
            try:
                # One-sided relative to ``now``: replaying an old ledger
                # event must not evict keys emitted after it (an absolute
                # difference did exactly that on every backfill).
                within = 0 <= (now - then).total_seconds() <= self.dedupe_window_seconds
            except (OverflowError, ValueError):
                within = False
            if within:
                kept.append(item)
        return kept

    @staticmethod
    def _recent_in_window(recent: list[Any], now_ts: str) -> list[str]:
        now = _parse_timestamp(now_ts)
        if now is None:
            return []
        kept: list[str] = []
        for raw in recent:
            if not isinstance(raw, str):
                continue
            then = _parse_timestamp(raw)
            if then is None:
                continue
            try:
                within = 0 <= (now - then).total_seconds() < 60.0
            except (OverflowError, ValueError):
                within = False
            if within:
                kept.append(raw)
        return kept

    def _lock_state(self):
        """Serialize read-modify-write cycles across concurrent emitters."""
        self.state_dir.mkdir(parents=True, exist_ok=True)
        handle = (self.state_dir / "alerts.lock").open("a+", encoding="utf-8")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        except OSError:
            handle.close()
            return None
        return handle

    @staticmethod
    def _unlock_state(handle) -> None:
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

    # -- delivery --------------------------------------------------------
    def _deliver_command(self, payload: Mapping[str, Any]) -> str | None:
        if not self.command:
            return None
        try:
            proc = subprocess.Popen(
                str(self.command),
                shell=True,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                errors="replace",
                start_new_session=True,
            )
            try:
                proc.communicate(
                    input=json.dumps(payload, sort_keys=True),
                    timeout=self.command_timeout_s,
                )
            except subprocess.TimeoutExpired:
                _kill_process_group(proc)
                try:
                    proc.communicate(timeout=0.5)
                except subprocess.TimeoutExpired:
                    try:
                        proc.kill()
                    except OSError:
                        pass
                    for stream in (proc.stdout, proc.stderr):
                        try:
                            if stream is not None:
                                stream.close()
                        except OSError:
                            pass
                return "command:TimeoutExpired"
        except (OSError, subprocess.SubprocessError) as exc:
            return f"command:{exc.__class__.__name__}"
        if proc.returncode != 0:
            return f"command:exit_{proc.returncode}"
        return None

    def _deliver_webhook(self, payload: Mapping[str, Any]) -> str | None:
        if not self.webhook:
            return None
        try:
            body = json.dumps(payload, sort_keys=True).encode("utf-8")
            request = urllib.request.Request(
                str(self.webhook),
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(
                request, timeout=self.webhook_timeout_s
            ) as response:
                status = int(getattr(response, "status", 200))
            if status >= 400:
                return f"webhook:http_{status}"
        except Exception as exc:  # network failures must stay visible, not crash
            return f"webhook:{exc.__class__.__name__}"
        return None

    def emit(
        self,
        event: str,
        message: str = "",
        *,
        ts: str | None = None,
        severity: str = "warning",
        task_id: str | None = None,
        incident_key: str | None = None,
        data: Mapping[str, Any] | None = None,
        source: str = "supervisor",
        stable_dedupe_key: str | None = None,
    ) -> AlertDelivery:
        """Emit an alert, deduped by timestamp+event, and deliver it."""
        raw_timestamp = str(ts or _utc_now())
        timestamp = (
            raw_timestamp
            if _parse_timestamp(raw_timestamp) is not None
            else _utc_now()
        )
        event_name = str(event or "unknown").strip() or "unknown"
        dedupe_key = (
            str(stable_dedupe_key)
            if stable_dedupe_key
            else f"{timestamp}|{event_name}"
        )
        safe_message = redact_text(message, limit=500)
        payload = scrub(
            {
                "ts": timestamp,
                "event": event_name,
                "severity": str(severity or "warning"),
                "task_id": task_id,
                "incident_key": incident_key,
                "source": str(source or "supervisor"),
                "message": safe_message,
                "data": dict(data or {}),
            }
        )
        lock = self._lock_state()
        try:
            state = self._load_state()
            seen = [
                str(item) for item in state.get("seen", []) if isinstance(item, str)
            ]
            alerted = [
                str(item) for item in state.get("alerted", []) if isinstance(item, str)
            ]
            seen = self._prune_seen(seen, timestamp)
            # ``alerted`` is the permanent backfill guard: window pruning
            # (and the \"seen\" ring cap) must never let a replayed historical
            # ledger event be delivered a second time.
            if dedupe_key in seen or dedupe_key in alerted:
                state["duplicates"] = _safe_int(state.get("duplicates", 0)) + 1
                if dedupe_key not in alerted:
                    alerted.append(dedupe_key)
                state["alerted"] = alerted[-_MAX_ALERTED:]
                self._save_state(state)
                return AlertDelivery(
                    event=event_name,
                    ts=timestamp,
                    dedupe_key=dedupe_key,
                    delivered=False,
                    deduped=True,
                    message=safe_message,
                )
            recent = self._recent_in_window(
                list(state.get("recent", [])), timestamp
            )
            if self.max_per_minute > 0 and len(recent) >= self.max_per_minute:
                state["rate_limited"] = _safe_int(
                    state.get("rate_limited", 0)
                ) + 1
                state["recent"] = recent[-_MAX_SEEN:]
                self._save_state(state)
                return AlertDelivery(
                    event=event_name,
                    ts=timestamp,
                    dedupe_key=dedupe_key,
                    delivered=False,
                    rate_limited=True,
                    message=safe_message,
                )
            destinations: list[str] = []
            errors: list[str] = []
            if self.stdout:
                try:
                    print(
                        f"ALERT [{payload.get('severity')}] {event_name}: "
                        f"{safe_message}",
                        flush=True,
                    )
                    destinations.append("stdout")
                except OSError:
                    errors.append("stdout:write_failed")
            command_error = self._deliver_command(payload)
            if command_error is not None:
                errors.append(command_error)
            elif self.command:
                destinations.append("command")
            webhook_error = self._deliver_webhook(payload)
            if webhook_error is not None:
                errors.append(webhook_error)
            elif self.webhook:
                destinations.append("webhook")
            record = dict(payload)
            record["dedupe_key"] = dedupe_key
            record["destinations"] = list(destinations) + ["file"]
            record["delivery_errors"] = list(errors)
            try:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                with self.log_path.open("a", encoding="utf-8") as handle:
                    handle.write(
                        json.dumps(
                            record, sort_keys=True, separators=(",", ":")
                        )
                        + "\n"
                    )
                    handle.flush()
                    os.fsync(handle.fileno())
                destinations.append("file")
            except OSError as exc:
                errors.append(f"file:{exc.__class__.__name__}")
                record["destinations"] = list(destinations)
                record["delivery_errors"] = list(errors)
            seen.append(dedupe_key)
            state["seen"] = seen[-_MAX_SEEN:]
            if dedupe_key not in alerted:
                # Keep a permanent record so later backfill replays (which
                # arrive after the window and ring cap have forgotten the
                # key) stay deduped without re-delivery.
                alerted.append(dedupe_key)
            state["alerted"] = alerted[-_MAX_ALERTED:]
            recent.append(timestamp)
            state["recent"] = recent[-_MAX_SEEN:]
            if destinations:
                state["delivered"] = _safe_int(state.get("delivered", 0)) + 1
            if errors:
                failures = list(state.get("delivery_failures", []))
                failures.append(
                    {
                        "ts": timestamp,
                        "event": event_name,
                        "dedupe_key": dedupe_key,
                        "errors": list(errors),
                    }
                )
                state["delivery_failures"] = failures[-_MAX_FAILURES:]
            self._save_state(state)
            return AlertDelivery(
                event=event_name,
                ts=timestamp,
                dedupe_key=dedupe_key,
                delivered=bool(destinations),
                destinations=tuple(destinations),
                errors=tuple(errors),
                message=safe_message,
            )
        finally:
            self._unlock_state(lock)


_ALERT_EVENT_MAP = {
    "stall_detected": ("stall", "warning"),
    "cost_stop": ("cost_cap", "critical"),
    "endless_phase_end": ("phase_end", "info"),
    "phase_end": ("phase_end", "info"),
}


def emit_alert_for_ledger_event(
    state_dir: Path,
    event: Mapping[str, Any],
    *,
    manager: AlertManager | None = None,
) -> AlertDelivery | None:
    """Emit an alert when a ledger event maps to an alert-worthy incident."""
    kind = str(event.get("kind") or "")
    mapped = _ALERT_EVENT_MAP.get(kind)
    if mapped is None:
        return None
    event_name, severity = mapped
    active = manager or AlertManager(Path(state_dir))
    reason = (
        event.get("reason")
        or event.get("detail")
        or event.get("error")
        or event.get("message")
        or ""
    )
    message = f"{kind}: {reason}" if reason else f"{kind} for task {event.get('task_id') or '-'}"
    data = {
        key: event.get(key)
        for key in (
            "kind",
            "task_id",
            "reason",
            "policy",
            "window_s",
            "empty_windows",
            "amount_usd",
            "rounds",
            "failures",
            "round",
            "status",
        )
        if event.get(key) is not None
    }
    raw_ts = event.get("ts")
    valid_ts: str | None = None
    if raw_ts is not None and _parse_timestamp(raw_ts) is not None:
        valid_ts = str(raw_ts)
    stable_key: str | None = None
    if valid_ts is None:
        try:
            canonical = json.dumps(
                dict(event),
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            )
        except (TypeError, ValueError):
            canonical = repr(event)
        digest = hashlib.sha256(
            canonical.encode("utf-8", errors="replace")
        ).hexdigest()[:32]
        stable_key = f"legacy:{digest}|{event_name}"
    return active.emit(
        event_name,
        message,
        ts=valid_ts,
        severity=severity,
        task_id=(
            str(event["task_id"]) if event.get("task_id") is not None else None
        ),
        incident_key=kind,
        data=data,
        source="ledger",
        stable_dedupe_key=stable_key,
    )


def emit_alerts_from_ledger(
    state_dir: Path,
    *,
    manager: AlertManager | None = None,
) -> list[AlertDelivery]:
    """Backfill alerts for alert-worthy events already present in the ledger."""
    root = Path(state_dir)
    active = manager or AlertManager(root)
    ledger = Ledger(root / "ledger.jsonl")
    deliveries: list[AlertDelivery] = []
    for event in ledger.read_all():
        if str(event.get("kind") or "") not in _ALERT_EVENT_MAP:
            continue
        delivery = emit_alert_for_ledger_event(root, event, manager=active)
        if delivery is not None:
            deliveries.append(delivery)
    return deliveries


def emit_phase_end_alert(
    state_dir: Path,
    *,
    outcome: str,
    stop_reason: str | None = None,
    boundary_reached: bool = False,
    errors: tuple[str, ...] | list[str] = (),
    cost: Mapping[str, Any] | None = None,
    source: str = "supervisor",
) -> AlertDelivery:
    """Emit the run/phase-end alert with a fresh timestamp."""
    manager = AlertManager(Path(state_dir))
    message = f"run finished outcome={outcome}"
    if stop_reason:
        message += f" stop_reason={stop_reason}"
    return manager.emit(
        "phase_end",
        message,
        severity="info",
        data={
            "outcome": outcome,
            "stop_reason": stop_reason,
            "boundary_reached": bool(boundary_reached),
            "errors": list(errors),
            "cost": dict(cost or {}),
        },
        source=source,
    )


__all__ = [
    "AlertDelivery",
    "AlertManager",
    "emit_alert_for_ledger_event",
    "emit_alerts_from_ledger",
    "emit_phase_end_alert",
]
