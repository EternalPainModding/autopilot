# SPDX-License-Identifier: Apache-2.0
"""Redaction helpers for harness output before it leaves the adapter.

Plan section: 6 (secrets are environment-only and redacted everywhere) and
section 5 (harness adapter boundary).
Boundary: stdlib only; no core/provider/queue/TUI imports and no legacy code.
"""

from __future__ import annotations

import re

REDACTED = "[REDACTED]"

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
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
    # Stripe secret keys (sk_live_/sk_test_) are distinct from the legacy
    # sk- form above and must not slip through as ordinary text.
    (re.compile(r"\bsk_(?:live|test)_[A-Za-z0-9]{16,}\b"), REDACTED),
    # Telegram bot tokens: "<bot id>:<35-char secret>".
    (re.compile(r"\b\d{6,}:[A-Za-z0-9_-]{25,}\b"), REDACTED),
    # Incoming Slack webhook URLs.
    (
        re.compile(
            r"https://hooks\.slack\.com/services/[A-Za-z0-9/_-]{20,}"
        ),
        REDACTED,
    ),
    # npm registry tokens often live under _authToken / _authtoken.
    (
        re.compile(
            r"(?i)[\"']?_?authtoken[\"']?\s*[:=]\s*(?:\"[^\"]*\"|'[^']*'|\S+)"
        ),
        REDACTED,
    ),
    # PGP private key blocks (multi-line; also catches callers that pass
    # already-joined text, unlike the single-line PEM pattern below).
    (
        re.compile(
            r"-----BEGIN PGP PRIVATE KEY BLOCK-----[\s\S]*?"
            r"-----END PGP PRIVATE KEY BLOCK-----"
        ),
        REDACTED,
    ),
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


def redact_text(text: object, *, limit: int = 1000) -> str:
    """Scrub common secret shapes from free-form agent output and bound size."""
    value = str(text or "")
    for pattern, replacement in _PATTERNS:
        value = pattern.sub(replacement, value)
    if limit > 0 and len(value) > limit:
        value = value[-limit:]
    return value
