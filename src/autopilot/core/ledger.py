# SPDX-License-Identifier: Apache-2.0
"""Append-only JSONL ledger and local cost projection.

Plan section: 4 (cost guard) and section 5 (ledger.jsonl is the event record;
state is derived; no plaintext secrets).
Boundary: stdlib and sibling core modules only; no provider/harness imports.
"""

from __future__ import annotations

import json
import math
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

REDACTED = "[REDACTED]"

# Keys whose values must never reach the ledger in plaintext.
_SENSITIVE_KEY = re.compile(
    r"(secret|token|password|passwd|authorization|credential|bearer)",
    re.IGNORECASE,
)
_EXACT_SENSITIVE = frozenset(
    {
        "api_key",
        "apikey",
        "x_api_key",
        "x-api-key",
        "xapikey",
        "key",
        "access_key",
        "access-key",
        "private_key",
        "private-key",
        "privatekey",
        "secret_key",
        "secret-key",
        "accesskey",
        "secretkey",
        "auth",
    }
)
# Numeric usage counters are evidence, not secrets, even though their names
# contain "token".
_NON_SECRET_KEYS = frozenset(
    {
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "prompt_tokens",
        "completion_tokens",
        "token_count",
    }
)

# Free-form secret shapes scrubbed from text fields.  Patterns are paired with
# their replacement so URL credentials can keep their scheme while dropping
# the userinfo.
_TEXT_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b"), REDACTED),
    (re.compile(r"\b(?:pk|rk)_(?:live|test)_[A-Za-z0-9]{8,}\b"), REDACTED),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{8,}\b"), REDACTED),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{16,}\b"), REDACTED),
    (re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"), REDACTED),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"), REDACTED),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"), REDACTED),
    (re.compile(r"\bnvapi-[A-Za-z0-9_-]{16,}\b"), REDACTED),
    (re.compile(r"\bhf_[A-Za-z0-9]{16,}\b"), REDACTED),
    (re.compile(r"\bglpat-[A-Za-z0-9_-]{10,}\b"), REDACTED),
    (
        re.compile(
            r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"
        ),
        REDACTED,
    ),
    (
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"
        ),
        REDACTED,
    ),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}"), REDACTED),
    (re.compile(r"(?i)\bBasic\s+[A-Za-z0-9+/=]{12,}"), REDACTED),
    (
        re.compile(r"(?i)([a-z][a-z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@"),
        r"\1" + REDACTED + "@",
    ),
    (
        re.compile(
            r"(?i)\b(?:[A-Za-z][A-Za-z0-9_]*)?"
            r"(?:api[_-]?key|token|secret|password|"
            r"passwd|access[_-]?key|private[_-]?key|credential)\s*[:=]\s*\S+"
        ),
        REDACTED,
    ),
)


def _is_sensitive_key(key: Any) -> bool:
    lowered = str(key).lower()
    if lowered in _NON_SECRET_KEYS:
        return False
    if lowered.endswith("_env") or lowered.endswith("-env"):
        return False
    if lowered in _EXACT_SENSITIVE:
        return True
    compact = re.sub(r"[^a-z0-9]", "", lowered)
    if compact in _EXACT_SENSITIVE:
        return True
    return bool(_SENSITIVE_KEY.search(lowered))


def redact_text(text: Any, *, limit: int = 500) -> str:
    """Scrub common secret shapes from free-form output and bound its size."""
    value = str(text or "")
    for pattern, replacement in _TEXT_SECRET_PATTERNS:
        value = pattern.sub(replacement, value)
    if limit > 0 and len(value) > limit:
        value = value[-limit:]
    return value


def redact(value: Any) -> Any:
    """Recursively redact secret-looking fields from an event payload."""
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            if _is_sensitive_key(key):
                cleaned[key] = REDACTED
            else:
                cleaned[key] = redact(item)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    return value


def scrub(value: Any, *, limit: int = 500) -> Any:
    """Redact secret-looking keys and free-form secret shapes recursively."""
    cleaned = redact(value)
    if isinstance(cleaned, str):
        return redact_text(cleaned, limit=limit)
    if isinstance(cleaned, dict):
        return {key: scrub(item, limit=limit) for key, item in cleaned.items()}
    if isinstance(cleaned, list):
        return [scrub(item, limit=limit) for item in cleaned]
    if isinstance(cleaned, tuple):
        return tuple(scrub(item, limit=limit) for item in cleaned)
    return cleaned


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Ledger:
    """Append-only JSONL event log at ``<state_dir>/ledger.jsonl``."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def append(self, kind: str, *, task_id: str | None = None, **fields: Any) -> dict[str, Any]:
        """Append one redacted event and return the written payload."""
        event: dict[str, Any] = {
            "ts": _utc_now(),
            "kind": kind,
        }
        if task_id is not None:
            event["task_id"] = task_id
        event.update(fields)
        event = scrub(event, limit=0)
        try:
            payload = json.dumps(event, sort_keys=True, separators=(",", ":"))
        except (TypeError, ValueError):
            payload = json.dumps(
                event,
                sort_keys=True,
                separators=(",", ":"),
                default=lambda item: redact_text(repr(item), limit=200),
            )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(payload + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        return event

    def read_all(self) -> list[dict[str, Any]]:
        """Read valid events; malformed or partial lines are skipped safely."""
        if not self.path.exists():
            return []
        events: list[dict[str, Any]] = []
        try:
            lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
            except (ValueError, RecursionError):
                # JSONDecodeError is a ValueError; huge integers and deeply
                # nested payloads must also be skipped instead of crashing.
                continue
            if isinstance(parsed, dict):
                events.append(parsed)
        return events

    def read_tail(
        self, *, max_bytes: int = 1 << 20, max_events: int = 2000
    ) -> list[dict[str, Any]]:
        """Read at most the last ``max_bytes``/``max_events`` valid events.

        Used by the health endpoint so per-request CPU/IO stays bounded even
        when the ledger grows large. Malformed/partial lines are skipped.
        """
        if max_bytes <= 0 or max_events <= 0 or not self.path.exists():
            return []
        try:
            size = self.path.stat().st_size
            with self.path.open("rb") as handle:
                offset = max(0, size - max_bytes)
                handle.seek(offset)
                raw = handle.read()
                at_line_start = True
                if offset > 0:
                    # A boundary-aligned offset keeps every intact line in
                    # the window; only a mid-file offset means the first
                    # line is partial and must be dropped.
                    handle.seek(offset - 1)
                    at_line_start = handle.read(1) == b"\n"
        except OSError:
            return []
        if offset > 0 and not at_line_start:
            # Drop the first partial line when we started mid-file.
            newline = raw.find(b"\n")
            raw = raw[newline + 1 :] if newline >= 0 else b""
        events: list[dict[str, Any]] = []
        for line in raw.decode("utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(parsed, dict):
                events.append(parsed)
        return events[-max_events:]

    def tail(self, count: int = 50) -> list[dict[str, Any]]:
        events = self.read_all()
        if count <= 0:
            return []
        return events[-count:]


def _coerce_amount(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        amount = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(amount):
        return None
    return amount


def cost_summary(events: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Separate reported, estimated, blocked, and unknown cost evidence."""
    reported = 0.0
    estimated = 0.0
    unknown = 0
    blocked = 0
    for event in events:
        if not isinstance(event, dict):
            continue
        kind = event.get("kind")
        if kind == "cost_blocked":
            blocked += 1
            continue
        if kind != "cost":
            continue
        amount = _coerce_amount(event.get("amount_usd"))
        evidence = event.get("cost_kind") or "unknown"
        if amount is None or evidence == "unknown":
            unknown += 1
        elif evidence == "reported":
            reported += amount
        else:
            estimated += amount
    return {
        "reported_usd": round(reported, 6),
        "estimated_usd": round(estimated, 6),
        "unknown_count": unknown,
        "blocked_count": blocked,
    }
