# SPDX-License-Identifier: Apache-2.0
"""Policy engine for cost caps, STOP, verification, and push safety.

Plan section: 4 (cost guard, commit/push policy, STOP semantics) and
section 9 (Security & Safety: fail closed, no force-push).
Boundary: stdlib and sibling core modules only; no provider/harness imports.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from .errors import CostCapExceeded, PolicyError
from .state import StateStore

PROTECTED_BRANCHES = frozenset({"main", "master"})
_STALL_POLICY_NAMES = frozenset(
    {
        "wait",
        "continue",
        "checkpoint",
        "checkpoint_request",
        "request_checkpoint",
        "stop_process_group",
        "stop_group",
        "stop_process",
        "stop",
        "kill",
        "end_run",
        "end",
        "abort",
    }
)


def _parse_positive_int(raw: str | None, name: str) -> int:
    if raw is None or not raw.strip():
        return 1
    try:
        value = int(raw.strip())
    except (ValueError, OverflowError) as exc:
        raise PolicyError(f"invalid {name}: {raw!r}") from exc
    if value < 1:
        raise PolicyError(f"{name} must be >= 1")
    return value


def _env_bool(raw: str | None, default: bool, name: str) -> bool:
    if raw is None or not str(raw).strip():
        return default
    text = str(raw).strip().lower()
    if text in {"0", "false", "no", "off"}:
        return False
    if text in {"1", "true", "yes", "on"}:
        return True
    # Fail closed like the module's other parsers: a typo (e.g. "ture") must
    # surface as a config error instead of silently dropping an explicit
    # operator opt-in.
    raise PolicyError(
        f"invalid {name}: {raw!r} (use 0/1, true/false, yes/no, or on/off)"
    )


def _parse_cap(raw: str | None) -> float | None:
    if raw is None or not raw.strip():
        return None
    try:
        value = float(raw)
    except (ValueError, OverflowError) as exc:
        raise PolicyError(f"invalid AUTOPILOT_MAX_TASK_COST_USD: {raw!r}") from exc
    if not math.isfinite(value):
        raise PolicyError("cost cap must be finite")
    if value < 0:
        raise PolicyError("cost cap must be non-negative")
    return value


@dataclass
class Policy:
    """Explicit, inspectable runtime policy (environment-driven defaults)."""

    max_task_cost_usd: float | None = None
    require_verification: bool = True
    allow_push: bool = False
    allow_protected_push: bool = False
    allow_protected_branch: bool = False
    allow_force_push: bool = False  # always refused in shipped behavior
    require_cost_estimate: bool = False
    protected_branches: frozenset[str] = field(default_factory=lambda: PROTECTED_BRANCHES)
    stall_policy: str = "stop_process_group"
    stall_windows: int = 1
    state_dir: Path | None = None

    @classmethod
    def from_env(
        cls, env: Mapping[str, str] | None = None, *, state_dir: Path | None = None
    ) -> "Policy":
        source = os.environ if env is None else env
        if state_dir is None:
            raw_home = source.get("AUTOPILOT_HOME", "").strip()
            state_dir = Path(raw_home) if raw_home else None
        stall_policy = (
            str(source.get("AUTOPILOT_STALL_POLICY", "stop_process_group")).strip()
            or "stop_process_group"
        )
        if stall_policy.lower() not in _STALL_POLICY_NAMES:
            raise PolicyError(f"invalid AUTOPILOT_STALL_POLICY: {stall_policy!r}")
        return cls(
            max_task_cost_usd=_parse_cap(source.get("AUTOPILOT_MAX_TASK_COST_USD")),
            require_verification=_env_bool(
                source.get("AUTOPILOT_REQUIRE_VERIFY"), True, "AUTOPILOT_REQUIRE_VERIFY"
            ),
            allow_push=_env_bool(
                source.get("AUTOPILOT_ALLOW_PUSH"), False, "AUTOPILOT_ALLOW_PUSH"
            ),
            allow_protected_push=_env_bool(
                source.get("AUTOPILOT_ALLOW_PROTECTED_PUSH"),
                False,
                "AUTOPILOT_ALLOW_PROTECTED_PUSH",
            ),
            allow_protected_branch=_env_bool(
                source.get("AUTOPILOT_ALLOW_PROTECTED_BRANCH"),
                False,
                "AUTOPILOT_ALLOW_PROTECTED_BRANCH",
            ),
            require_cost_estimate=_env_bool(
                source.get("AUTOPILOT_COST_CAP_REQUIRE_ESTIMATE"),
                False,
                "AUTOPILOT_COST_CAP_REQUIRE_ESTIMATE",
            ),
            stall_policy=stall_policy,
            stall_windows=_parse_positive_int(
                source.get("AUTOPILOT_STALL_WINDOWS"), "AUTOPILOT_STALL_WINDOWS"
            ),
            state_dir=state_dir,
        )

    def stop_requested(self) -> bool:
        if self.state_dir is None:
            return False
        return StateStore(self.state_dir).stop_requested()

    def check_cost(
        self,
        task_id: str,
        estimate_usd: float | None,
        spent_usd: float = 0.0,
    ) -> None:
        """Enforce the hard per-task cap before and during paid work."""
        cap = self.max_task_cost_usd
        if cap is None:
            return
        if isinstance(cap, bool):
            raise PolicyError("invalid cost cap")
        try:
            cap_value = float(cap)
        except (TypeError, ValueError, OverflowError) as exc:
            raise PolicyError("invalid cost cap") from exc
        if not math.isfinite(cap_value) or cap_value < 0:
            raise PolicyError("invalid cost cap")
        if estimate_usd is None:
            # Unknown pre-claim estimates are non-fatal by default: a real
            # harness often cannot estimate cost before running, and blocking
            # every task would make the cap unusable. Operators who want the
            # conservative fail-closed behavior can opt in explicitly with
            # AUTOPILOT_COST_CAP_REQUIRE_ESTIMATE=1.
            if self.require_cost_estimate:
                raise CostCapExceeded(
                    "cost estimate unknown while a hard task cap is configured "
                    "(AUTOPILOT_COST_CAP_REQUIRE_ESTIMATE=1)",
                    task_id=task_id,
                )
            # An unknown estimate does not excuse ledger-derived spend: a
            # task that already exceeded the cap must not be claimed for
            # another paid attempt (e.g. via a targeted retry after a
            # cost-blocked run). Validate the spent amount like the estimated
            # branch and treat the unknown estimate as zero.
            if isinstance(spent_usd, bool):
                raise PolicyError("cost amounts must be numbers")
            try:
                spent = float(spent_usd)
            except (TypeError, ValueError, OverflowError) as exc:
                raise PolicyError("cost amounts must be numbers") from exc
            if not math.isfinite(spent):
                raise PolicyError("cost amounts must be finite")
            if spent < 0:
                raise PolicyError("cost amounts must be non-negative")
            if spent > cap_value:
                raise CostCapExceeded(
                    f"task {task_id}: spent {spent:.4f} exceeds cap {cap_value:.4f} "
                    "(pre-claim estimate unknown)",
                    task_id=task_id,
                )
            return
        if isinstance(estimate_usd, bool) or isinstance(spent_usd, bool):
            raise PolicyError("cost amounts must be numbers")
        try:
            estimate = float(estimate_usd)
            spent = float(spent_usd)
        except (TypeError, ValueError, OverflowError) as exc:
            raise PolicyError("cost amounts must be numbers") from exc
        if not math.isfinite(estimate) or not math.isfinite(spent):
            raise PolicyError("cost amounts must be finite")
        if estimate < 0 or spent < 0:
            raise PolicyError("cost amounts must be non-negative")
        if spent + estimate > cap_value:
            raise CostCapExceeded(
                f"task {task_id}: spent {spent:.4f} + estimate {estimate:.4f} "
                f"exceeds cap {cap_value:.4f}",
                task_id=task_id,
            )

    def verification_allows_commit(self, passed: bool, required: bool | None = None) -> bool:
        needs = self.require_verification if required is None else required
        return bool(passed) if needs else True

    @staticmethod
    def _normalize_branch(branch: str | None) -> str | None:
        if branch is None:
            return None
        text = str(branch).strip()
        if not text:
            return None
        if text.startswith("refs/heads/"):
            text = text[len("refs/heads/") :]
        return text

    def push_allowed(self, branch: str | None, *, force: bool = False) -> bool:
        """Push requires explicit opt-in, never force, never protected by default."""
        if force or self.allow_force_push:
            # Shipped policy refuses force-push regardless of configuration.
            return False
        if not self.allow_push:
            return False
        normalized = self._normalize_branch(branch)
        if normalized is None or normalized.startswith("-"):
            return False
        if normalized in self.protected_branches and not self.allow_protected_push:
            return False
        return True

    def push_denial_reason(self, branch: str | None, *, force: bool = False) -> str | None:
        if force or self.allow_force_push:
            return "force_push_forbidden"
        if not self.allow_push:
            return "push_not_enabled"
        normalized = self._normalize_branch(branch)
        if normalized is None:
            return "missing_branch"
        if normalized.startswith("-"):
            return "invalid_branch"
        if normalized in self.protected_branches and not self.allow_protected_push:
            return "protected_branch"
        return None

    def branch_denial_reason(self, branch: str | None) -> str | None:
        """Work branches must be explicit and never protected by default."""
        normalized = self._normalize_branch(branch)
        if normalized is None:
            return "missing_branch"
        if normalized.startswith("-"):
            return "invalid_branch"
        if normalized in self.protected_branches and not self.allow_protected_branch:
            return "protected_branch"
        return None

    def branch_allowed(self, branch: str | None) -> bool:
        return self.branch_denial_reason(branch) is None

    def restart_stalled_allowed(
        self,
        state: Mapping[str, object] | None,
        *,
        stop_requested: bool = False,
        stalled: bool = False,
    ) -> tuple[bool, str]:
        """Fail-closed gate for operator restart of a stalled task group.

        STOP and an active cost brake always win; a restart only requeues the
        stalled task for the normal supervisor path (verification, commit and
        push policy still apply on the next attempt).
        """
        state = state or {}
        status = str(state.get("status") or "")
        stop_reason = str(state.get("stop_reason") or "")
        if stop_requested or status == "stopped":
            return False, "stop_active"
        if status == "cost_stopped" or stop_reason.startswith("cost"):
            return False, "cost_brake_active"
        if not stalled:
            return False, "no_stalled_task"
        return True, ""

    @staticmethod
    def boundary_reached(task_id: str, stop_after: str | None) -> bool:
        return stop_after is not None and task_id == stop_after
