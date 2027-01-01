# SPDX-License-Identifier: Apache-2.0
"""Failure classification for model fallback decisions.

Plan section: 4 (fallback chains) and section 6 (BYOK provider ecosystem:
quota/credit, rate limits, timeouts, unavailable capability are fallback
eligible; authentication and configuration failures fail fast).
Boundary: stdlib only; no provider/harness/queue/TUI imports and no legacy code.
"""

from __future__ import annotations

from enum import Enum


class FailureClass(str, Enum):
    FALLBACK_ELIGIBLE = "fallback_eligible"
    FAIL_FAST = "fail_fast"
    VERIFICATION = "verification"
    POLICY = "policy"
    COST_CAP = "cost_cap"
    STOP = "stop"


_AUTH_CONFIG_KINDS = frozenset(
    {"auth", "authentication", "config", "configuration", "invalid_config"}
)
_FALLBACK_KINDS = frozenset(
    {"quota", "credit", "rate_limit", "timeout", "unavailable", "capability"}
)

_AUTH_CONFIG_MARKERS = (
    "authentication",
    "unauthorized",
    "invalid api key",
    "missing api key",
    "api key is",
    "credential",
    "configuration error",
    "config error",
    "misconfigured",
    "not configured",
    "invalid model",
    "model not found",
    "unknown model",
    "permission denied",
    "401",
    "403",
)
_FALLBACK_MARKERS = (
    "quota",
    "credit",
    "payment required",
    "insufficient balance",
    "out of credits",
    "rate limit",
    "rate_limit",
    "too many requests",
    "429",
    "timeout",
    "timed out",
    "deadline exceeded",
    "temporarily unavailable",
    "unavailable",
    "overloaded",
    "capacity",
    "capability",
    "unsupported",
    "not supported",
    "no endpoints",
    "402",
    "502",
    "503",
    "504",
    "connection refused",
    "connection reset",
)


def classify_failure(
    message: str | None = None,
    *,
    kind: str | None = None,
) -> FailureClass:
    """Classify a harness/provider failure conservatively."""
    hint = str(kind or "").strip().lower()
    if hint in _AUTH_CONFIG_KINDS:
        return FailureClass.FAIL_FAST
    if hint in _FALLBACK_KINDS:
        return FailureClass.FALLBACK_ELIGIBLE
    text = str(message or "").strip().lower()
    if not text:
        return FailureClass.FAIL_FAST
    if any(marker in text for marker in _AUTH_CONFIG_MARKERS):
        return FailureClass.FAIL_FAST
    if any(marker in text for marker in _FALLBACK_MARKERS):
        return FailureClass.FALLBACK_ELIGIBLE
    return FailureClass.FAIL_FAST


def is_fallback_eligible(
    message: str | None = None, *, kind: str | None = None
) -> bool:
    return classify_failure(message, kind=kind) is FailureClass.FALLBACK_ELIGIBLE
