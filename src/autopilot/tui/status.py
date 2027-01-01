# SPDX-License-Identifier: Apache-2.0
"""Transient status/mode line with auto-fade for the TUI operator view.

Plan section: 4 (canonical four-region layout: status/mode line for transient
feedback) and section 5 (TUI stays a projection).
Boundary: stdlib only; no core, provider, harness, or legacy imports.
"""

from __future__ import annotations

import time
from typing import Callable


class StatusLine:
    """One-line operator feedback that returns to the idle text after a TTL."""

    def __init__(
        self,
        default: str = "ready",
        *,
        ttl_s: float = 2.5,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.default = default
        self.ttl_s = float(ttl_s)
        self._clock = clock or time.monotonic
        self._message = default
        self._expires_at: float | None = None

    def set(self, message: str, *, ttl_s: float | None = None) -> None:
        text = str(message or "").strip() or self.default
        ttl = self.ttl_s if ttl_s is None else float(ttl_s)
        self._message = text
        if ttl <= 0:
            self._expires_at = None
        else:
            self._expires_at = self._clock() + ttl

    def clear(self) -> None:
        self._message = self.default
        self._expires_at = None

    def current(self, now: float | None = None) -> str:
        if self._expires_at is not None:
            moment = self._clock() if now is None else float(now)
            if moment >= self._expires_at:
                self.clear()
        return self._message

    @property
    def active(self) -> bool:
        return self._expires_at is not None

    def remaining(self, now: float | None = None) -> float:
        if self._expires_at is None:
            return 0.0
        moment = self._clock() if now is None else float(now)
        return max(0.0, self._expires_at - moment)
