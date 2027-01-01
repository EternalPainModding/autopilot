# SPDX-License-Identifier: Apache-2.0
"""Safe commit and push helpers for verified task work.

Plan section: 4 (commit/push policy: commit verified work, no force-push, no
protected branch push without explicit policy) and section 9 (fail closed).
Boundary: stdlib plus ``autopilot.core.models``/``policy``/``errors`` only; no
provider/harness implementations or legacy code.
"""

from __future__ import annotations

import os
import signal
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from autopilot.core.models import Task
from autopilot.core.policy import Policy

# Bound every git invocation so hanging pre-commit hooks or credential prompts
# cannot block the supervisor outside the harness stall detector.
GIT_TIMEOUT_S = 60.0
_ORIGINAL_SUBPROCESS_RUN = subprocess.run


@dataclass(frozen=True)
class CommitResult:
    commit_present: bool
    created: bool = False
    sha: str | None = None
    message: str = ""
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "commit_present": self.commit_present,
            "created": self.created,
            "sha": self.sha,
            "message": self.message,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class PushResult:
    attempted: bool
    pushed: bool = False
    denied_reason: str | None = None
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "attempted": self.attempted,
            "pushed": self.pushed,
            "denied_reason": self.denied_reason,
            "error": self.error,
        }


def _git(
    workspace: Path, *args: str, timeout_s: float | None = None
) -> subprocess.CompletedProcess[str]:
    argv = ["git", *args]
    timeout = GIT_TIMEOUT_S if timeout_s is None else float(timeout_s)
    env = dict(os.environ)
    # Never let git block on an interactive terminal/credential prompt.
    env["GIT_TERMINAL_PROMPT"] = "0"
    if subprocess.run is not _ORIGINAL_SUBPROCESS_RUN:
        # Keep callers/tests that intercept subprocess.run working while still
        # enforcing the timeout contract.
        try:
            return subprocess.run(
                argv,
                cwd=str(workspace),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                errors="replace",
                env=env,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return subprocess.CompletedProcess(
                argv,
                124,
                "",
                f"git {' '.join(args)} timed out after {timeout:g}s",
            )
        except OSError as exc:
            return subprocess.CompletedProcess(argv, 127, "", str(exc))
    try:
        proc = subprocess.Popen(
            argv,
            cwd=str(workspace),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            env=env,
            start_new_session=True,
        )
    except OSError as exc:
        return subprocess.CompletedProcess(argv, 127, "", str(exc))
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                proc.kill()
            except OSError:
                pass
        try:
            stdout, stderr = proc.communicate(timeout=1.0)
        except subprocess.TimeoutExpired:
            for stream in (proc.stdout, proc.stderr):
                try:
                    if stream is not None:
                        stream.close()
                except OSError:
                    pass
            stdout, stderr = "", ""
        message = f"git {' '.join(args)} timed out after {timeout:g}s"
        detail = (stderr or "").strip()
        combined = f"{message}: {detail}" if detail else message
        return subprocess.CompletedProcess(
            argv, 124, stdout or "", combined
        )
    return subprocess.CompletedProcess(
        argv, proc.returncode or 0, stdout or "", stderr or ""
    )


def is_git_workspace(workspace: Path) -> bool:
    try:
        completed = _git(Path(workspace), "rev-parse", "--is-inside-work-tree")
    except OSError:
        return False
    return completed.returncode == 0 and completed.stdout.strip() == "true"


def current_head(workspace: Path) -> str | None:
    if not is_git_workspace(workspace):
        return None
    completed = _git(Path(workspace), "rev-parse", "HEAD")
    if completed.returncode != 0:
        return None
    return completed.stdout.strip() or None


def current_branch(workspace: Path) -> str | None:
    if not is_git_workspace(workspace):
        return None
    completed = _git(Path(workspace), "rev-parse", "--abbrev-ref", "HEAD")
    if completed.returncode != 0:
        return None
    return completed.stdout.strip() or None


def has_uncommitted_changes(workspace: Path) -> bool:
    if not is_git_workspace(workspace):
        return False
    completed = _git(Path(workspace), "status", "--porcelain")
    return completed.returncode == 0 and bool(completed.stdout.strip())


def commit_verified_work(
    task: Task,
    workspace: Path,
    *,
    base_head: str | None = None,
    policy: Policy | None = None,
) -> CommitResult:
    """Commit verified workspace changes when the task requires a commit."""
    workspace = Path(workspace)
    if not task.commit_required:
        return CommitResult(
            commit_present=True,
            reason="commit_not_required",
        )
    if not is_git_workspace(workspace):
        return CommitResult(
            commit_present=False,
            reason="not_a_git_repository",
        )
    head = current_head(workspace)
    if head is not None and head != base_head:
        return CommitResult(
            commit_present=True,
            sha=head,
            reason="harness_commit_detected",
        )
    unmerged = _git(workspace, "ls-files", "-u")
    if unmerged.returncode != 0:
        return CommitResult(
            commit_present=False,
            reason=f"git_conflict_check_failed:{unmerged.stderr.strip()[:200]}",
        )
    if unmerged.stdout.strip():
        return CommitResult(
            commit_present=False,
            reason="merge_conflict",
        )
    if not has_uncommitted_changes(workspace):
        return CommitResult(
            commit_present=False,
            sha=head,
            reason="no_changes_to_commit",
        )
    added = _git(workspace, "add", "-A")
    if added.returncode != 0:
        return CommitResult(
            commit_present=False,
            reason=f"git_add_failed:{added.stderr.strip()[:200]}",
        )
    message = f"autopilot: {task.id} {task.title}".strip()
    committed = _git(workspace, "commit", "-m", message)
    if committed.returncode != 0:
        return CommitResult(
            commit_present=False,
            reason=f"git_commit_failed:{committed.stderr.strip()[:200]}",
        )
    new_head = current_head(workspace)
    return CommitResult(
        commit_present=True,
        created=True,
        sha=new_head,
        message=message,
        reason="committed",
    )


def push_if_allowed(
    task: Task,
    workspace: Path,
    *,
    policy: Policy,
) -> PushResult:
    """Push only under explicit policy; force-push is never attempted."""
    branch = task.branch or current_branch(Path(workspace))
    if isinstance(branch, str):
        branch = branch.strip() or None
    denial = policy.push_denial_reason(branch, force=False)
    if denial is not None:
        return PushResult(attempted=False, denied_reason=denial)
    if not is_git_workspace(workspace):
        return PushResult(attempted=False, denied_reason="not_a_git_repository")
    completed = _git(Path(workspace), "push", "origin", str(branch))
    if completed.returncode != 0:
        return PushResult(
            attempted=True,
            pushed=False,
            error=completed.stderr.strip()[:300],
        )
    return PushResult(attempted=True, pushed=True)
