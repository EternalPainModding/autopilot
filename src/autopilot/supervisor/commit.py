# SPDX-License-Identifier: Apache-2.0
"""Safe commit and push helpers for verified task work.

Plan section: 4 (commit/push policy: commit verified work, no force-push, no
protected branch push without explicit policy) and section 9 (fail closed).
Boundary: stdlib plus ``autopilot.core.models``/``policy``/``errors`` only; no
provider/harness implementations or legacy code.
"""

from __future__ import annotations

import hashlib
import json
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
    workspace: Path,
    *args: str,
    timeout_s: float | None = None,
    literal_pathspecs: bool = False,
) -> subprocess.CompletedProcess[str]:
    argv = ["git", *args]
    timeout = GIT_TIMEOUT_S if timeout_s is None else float(timeout_s)
    env = dict(os.environ)
    # Never let git block on an interactive terminal/credential prompt.
    env["GIT_TERMINAL_PROMPT"] = "0"
    if literal_pathspecs:
        # A produced path may legitimately start with ":"; git interprets it as
        # pathspec magic otherwise.
        env["GIT_LITERAL_PATHSPECS"] = "1"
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
    """True only when ``workspace`` is the root of its own git work tree.

    A plain subdirectory inside another repository is deliberately treated as
    non-git: otherwise branch checkout/commit would silently mutate the parent
    repository.
    """
    target = Path(workspace)
    try:
        completed = _git(target, "rev-parse", "--show-toplevel")
    except OSError:
        return False
    if completed.returncode != 0:
        return False
    top = completed.stdout.strip()
    if not top:
        return False
    try:
        return Path(top).resolve() == target.resolve()
    except OSError:
        return False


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
    if completed.returncode == 0 and completed.stdout.strip():
        return completed.stdout.strip()
    # Unborn branch (no commits yet): resolve the symbolic HEAD name.
    symbolic = _git(Path(workspace), "symbolic-ref", "--short", "HEAD")
    if symbolic.returncode != 0:
        return None
    return symbolic.stdout.strip() or None


def has_uncommitted_changes(workspace: Path) -> bool:
    if not is_git_workspace(workspace):
        return False
    completed = _git(workspace, "status", "--porcelain")
    return completed.returncode == 0 and bool(completed.stdout.strip())


def branch_exists(workspace: Path, branch: str) -> bool:
    completed = _git(
        workspace, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"
    )
    return completed.returncode == 0


@dataclass(frozen=True)
class BranchResult:
    ok: bool
    branch: str | None = None
    created: bool = False
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "branch": self.branch,
            "created": self.created,
            "reason": self.reason,
        }


def ensure_task_branch(
    task: Task,
    workspace: Path,
    *,
    policy: Policy,
) -> BranchResult:
    """Check out or create the task branch; refuse protected baselines.

    If the task names no branch, the current branch is used only when it is
    not protected. ``main``/``master`` are refused unless the operator set
    ``AUTOPILOT_ALLOW_PROTECTED_BRANCH=1`` explicitly.
    """
    workspace = Path(workspace)
    if not is_git_workspace(workspace):
        return BranchResult(ok=False, reason="not_a_git_repository")
    current = current_branch(workspace)
    if current is None:
        return BranchResult(ok=False, reason="branch_detection_failed")
    if current == "HEAD":
        return BranchResult(ok=False, reason="detached_head")
    requested_raw = task.branch.strip() if isinstance(task.branch, str) else ""
    if requested_raw.startswith("refs/heads/"):
        requested_raw = requested_raw[len("refs/heads/") :]
    requested = requested_raw or None
    target = requested or current
    denial = policy.branch_denial_reason(target)
    if denial is not None:
        return BranchResult(
            ok=False, branch=target, reason=f"{denial}:{target}"
        )
    if requested is None or requested == current:
        return BranchResult(ok=True, branch=current)
    created = False
    if branch_exists(workspace, requested):
        checked = _git(workspace, "checkout", requested)
    else:
        checked = _git(workspace, "checkout", "-b", requested)
        created = checked.returncode == 0
    if checked.returncode != 0:
        detail = (checked.stderr or checked.stdout or "").strip()[:200]
        return BranchResult(
            ok=False,
            branch=requested,
            reason=f"branch_checkout_failed:{detail or requested}",
        )
    actual = current_branch(workspace)
    if actual != requested:
        return BranchResult(
            ok=False,
            branch=actual,
            reason=f"branch_mismatch:{actual}!={requested}",
        )
    return BranchResult(ok=True, branch=requested, created=created)


def _tracks_file_modes(workspace: Path) -> bool:
    """Whether this git records the executable bit (core.fileMode)."""
    completed = _git(workspace, "config", "--get", "core.fileMode")
    value = (completed.stdout or "").strip()
    if completed.returncode != 0 or not value:
        # unset: enabled by default on POSIX, disabled on Windows.
        return os.name != "nt"
    return value.lower() not in {"false", "0", "no", "off"}


def _mode_deltas(workspace: Path) -> dict[str, str]:
    """Tracked paths whose working-tree mode differs from the index.

    ``git status``'s porcelain output does not expose modes, and the content
    fingerprint used to hide chmod-only task work. Geometry here comes from
    ``git diff --raw`` so the marker reflects exactly what git will commit.
    """
    completed = _git(workspace, "diff", "--raw", "-z")
    if completed.returncode != 0:
        return {}
    tokens = (completed.stdout or "").split("\0")
    deltas: dict[str, str] = {}
    index = 0
    while index < len(tokens):
        header = tokens[index]
        index += 1
        if not header.startswith(":"):
            continue
        parts = header[1:].split(" ")
        if len(parts) < 5:
            continue
        old_mode, new_mode, _old_sha, _new_sha, status = parts[:5]
        path = tokens[index] if index < len(tokens) else ""
        index += 1
        if status[0] in {"R", "C"} and index < len(tokens):
            index += 1  # -z puts the source path after the destination
        if old_mode != new_mode:
            deltas[path] = f"{old_mode}->{new_mode}"
    return deltas


def _index_mode_deltas(workspace: Path) -> dict[str, str]:
    """Tracked paths whose *index* mode differs from HEAD.

    ``git status`` compares the index with the worktree and hides modes, so a
    mode-only change staged on top of an already-staged rename can leave the
    rename status unchanged while the destination's executable bit moved.
    Comparing the index with HEAD makes that staged mode delta part of the
    fingerprint baseline instead of an invisible no-op.
    """
    completed = _git(workspace, "diff", "--cached", "--raw", "-z", "HEAD")
    if completed.returncode != 0:
        return {}
    tokens = (completed.stdout or "").split("\0")
    deltas: dict[str, str] = {}
    index = 0
    while index < len(tokens):
        header = tokens[index]
        index += 1
        if not header.startswith(":"):
            continue
        parts = header[1:].split(" ")
        if len(parts) < 5:
            continue
        old_mode, new_mode, _old_sha, _new_sha, status = parts[:5]
        path = tokens[index] if index < len(tokens) else ""
        index += 1
        if status[0] in {"R", "C"}:
            # Diff-vs-HEAD renames carry the source in the header and the
            # destination in the following NUL token; key the delta by the
            # path whose mode the index actually owns.
            if index < len(tokens):
                path = tokens[index]
                index += 1
        if old_mode != new_mode:
            deltas[path] = f"{old_mode}->{new_mode}"
    return deltas


def _path_fingerprint(
    workspace: Path,
    path: str,
    status: str,
    track_modes: bool,
) -> str:
    """Describe one git status path, including content, mode, and absence."""
    fingerprint = status
    target = workspace / path
    try:
        if target.is_symlink():
            fingerprint += ":link:" + os.readlink(target)
        elif target.is_file():
            digest = hashlib.sha256()
            with target.open("rb") as handle:
                for chunk in iter(lambda: handle.read(65536), b""):
                    digest.update(chunk)
            fingerprint += ":sha256:" + digest.hexdigest()
        elif target.exists():
            fingerprint += ":exists"
        else:
            fingerprint += ":missing"
        if status == "??" and track_modes:
            # Untracked files carry no index mode, but git records the
            # worktree executable bit when the task adds them.
            stat = target.stat()
            fingerprint += (
                ":mode:"
                + ("100755" if stat.st_mode & 0o100 else "100644")
            )
    except OSError:
        fingerprint += ":unreadable"
    return fingerprint


def _dirty_entries_with_renames(
    workspace: Path,
) -> tuple[dict[str, str], list[tuple[str, str]]]:
    """Return dirty fingerprints plus rename destinations to their sources."""
    workspace = Path(workspace)
    completed = _git(workspace, "status", "--porcelain=v1", "-z", "-uall")
    if completed.returncode != 0:
        return {}, []
    track_modes = _tracks_file_modes(workspace)
    raw = completed.stdout or ""
    tokens = raw.split("\0")
    entries: dict[str, str] = {}
    renames: list[tuple[str, str]] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if not token:
            continue
        if len(token) < 4:
            continue
        status = token[:2]
        path = token[3:]
        # Renames/copies include the original path as the next NUL token.
        source = ""
        if status[0] in {"R", "C"} or status[1] in {"R", "C"}:
            if index < len(tokens):
                source = tokens[index]
                index += 1
        entries[path] = _path_fingerprint(
            workspace, path, status, track_modes
        )
        if status[0] == "R" and source:
            # Keep the deleted source in the snapshot. Its fingerprint uses
            # the index-side rename status only: folding in the destination's
            # worktree status would make the source look task-owned just
            # because the agent edited the renamed file, even before the
            # destination itself is considered.
            entries[source] = _path_fingerprint(
                workspace, source, status[0] + " ", track_modes
            )
            renames.append((path, source))
    if track_modes:
        for path, delta in _mode_deltas(workspace).items():
            if path in entries:
                entries[path] += f":mode:{delta}"
        for path, delta in _index_mode_deltas(workspace).items():
            if path in entries:
                entries[path] += f":imode:{delta}"
    return entries, renames


def _dirty_fingerprints(workspace: Path) -> dict[str, str]:
    """Snapshot dirty/untracked paths with a content fingerprint each.

    Fingerprints include mode deltas when git tracks them so a chmod-only task
    change (including on an already-dirty file) is not mistaken for no work.
    """
    entries, _renames = _dirty_entries_with_renames(Path(workspace))
    return entries


_INDEX_SNAPSHOT_KEY = "\x00index"
_STAGED_SNAPSHOT_KEY = "\x00staged"
_CONTENT_SNAPSHOT_KEY = "\x00contents"


def _worktree_signature(workspace: Path, path: str) -> str:
    """Content and mode identity of a path as it exists in the worktree.

    Commit attribution compares this status-independent signature so a
    pre-existing untracked or dirty file that is only staged during a task
    (for example by a harness running ``git add -A``) is not mistaken for
    task-owned work. Missing paths compare as ``missing``, which lets the
    deletion/ghost logic below still apply.
    """
    target = workspace / path
    try:
        if target.is_symlink():
            return "link:" + os.readlink(target)
        if target.is_file():
            digest = hashlib.sha256()
            with target.open("rb") as handle:
                for chunk in iter(lambda: handle.read(65536), b""):
                    digest.update(chunk)
            mode = "100755" if target.stat().st_mode & 0o100 else "100644"
            return "sha256:" + digest.hexdigest() + ":mode:" + mode
        if target.exists():
            return "exists"
    except OSError:
        return "unreadable"
    return "missing"


def _worktree_signatures(workspace: Path, paths) -> dict[str, str]:
    return {path: _worktree_signature(workspace, path) for path in paths}


def _index_paths(workspace: Path) -> set[str]:
    """Return paths present in git's index (including staged new files)."""
    completed = _git(workspace, "ls-files", "-z")
    if completed.returncode != 0:
        return set()
    return {part for part in completed.stdout.split("\0") if part}


def _index_snapshot_marker(paths: set[str]) -> str:
    """Encode a pre-task index path set as a newline-safe JSON array.

    Paths can contain newlines, so the set must not be rejoined with "\n":
    the parser would split a single path into several and mistake a
    pre-existing staged-then-deleted entry for a task ghost (or vice versa).
    """
    return json.dumps(sorted(paths))


def _parse_index_snapshot_marker(marker: str) -> set[str]:
    """Decode a pre-task index path set (new JSON array or legacy newline form)."""
    try:
        decoded = json.loads(marker)
    except (TypeError, ValueError):
        decoded = None
    if isinstance(decoded, list) and all(isinstance(part, str) for part in decoded):
        return set(decoded)
    # Legacy snapshots joined paths with newlines; kept so in-memory snapshots
    # produced by older code still match the intended pre-existing index.
    return {line for line in marker.split("\n") if line}


def _staged_diff_paths(workspace: Path) -> set[str]:
    """Paths whose index entry differs from HEAD (pre-existing staged work)."""
    completed = _git(
        workspace, "diff", "--name-only", "-z", "--cached", "HEAD", "--"
    )
    if completed.returncode != 0:
        # Unborn HEAD or a failed diff: no pre-existing staged entry to
        # protect, and committing cannot clobber a HEAD blob.
        return set()
    return {part for part in completed.stdout.split("\0") if part}


def pre_task_snapshot(workspace: Path) -> dict[str, str]:
    """Capture dirty/untracked workspace paths before a harness runs.

    Also records the pre-task index path set under a reserved key so a path
    the task staged and deleted can be distinguished from a pre-existing
    index entry that was deleted in the worktree.
    """
    if not is_git_workspace(Path(workspace)):
        return {}
    entries = _dirty_fingerprints(Path(workspace))
    entries[_INDEX_SNAPSHOT_KEY] = _index_snapshot_marker(_index_paths(Path(workspace)))
    entries[_STAGED_SNAPSHOT_KEY] = _index_snapshot_marker(
        _staged_diff_paths(Path(workspace))
    )
    # The porcelain statuses above change when only the index side moves
    # (untracked -> staged, unstaged -> staged). Keep a status-independent
    # worktree signature so attribution can tell that apart from real edits.
    signature_paths = [
        path
        for path in entries
        if path not in (_INDEX_SNAPSHOT_KEY, _CONTENT_SNAPSHOT_KEY)
    ]
    entries[_CONTENT_SNAPSHOT_KEY] = json.dumps(
        _worktree_signatures(Path(workspace), signature_paths),
        sort_keys=True,
    )
    return entries


def _relative_exclude_prefixes(
    workspace: Path,
    exclude_paths: tuple[Path | str, ...],
) -> tuple[str, ...]:
    root = Path(workspace).resolve()
    prefixes: list[str] = []
    for raw in exclude_paths:
        if raw is None:
            continue
        candidate = Path(raw).expanduser()
        try:
            resolved = candidate.resolve()
        except OSError:
            resolved = candidate
        if resolved == root:
            continue
        try:
            rel = resolved.relative_to(root)
        except ValueError:
            continue
        text = rel.as_posix().strip("/")
        if text:
            prefixes.append(text)
    return tuple(prefixes)


def _is_excluded_path(path: str, prefixes: tuple[str, ...]) -> bool:
    normalized = path.replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    parts = [part for part in normalized.split("/") if part]
    if any(part == ".autopilot-state" for part in parts):
        return True
    for prefix in prefixes:
        if normalized == prefix or normalized.startswith(prefix + "/"):
            return True
    return False


def _tracked_in_head(workspace: Path, path: str) -> bool:
    """Whether git still tracks ``path`` in HEAD."""
    completed = _git(workspace, "cat-file", "-e", f"HEAD:{path}")
    return completed.returncode == 0


def task_produced_paths(
    workspace: Path,
    pre_snapshot: dict[str, str] | None,
    *,
    exclude_paths: tuple[Path | str, ...] = (),
) -> list[str]:
    """Return paths changed/created during the task, excluding state dirs.

    A path missing from the worktree is only committable when HEAD still
    tracks it (a deletion). An index-only ghost -- staged in the index but
    absent from the worktree and never in HEAD, such as a new file the task
    staged and then deleted -- cannot be committed and would otherwise make
    the commit pathspec fail, dropping unrelated task changes. Task-
    introduced ghosts are also removed from the index so the worktree/index
    stay consistent; pre-existing index entries are left untouched. Staged
    renames (``git mv``) contribute the deleted source so the commit records
    the rename instead of leaving its deletion staged. A rename is included
    when the task owns its destination (the source is then in HEAD for a real
    rename, so the commit records both halves); an untouched pre-existing
    staged rename stays out of the commit.
    """
    current, renames = _dirty_entries_with_renames(Path(workspace))
    before = dict(pre_snapshot or {})
    index_marker = before.pop(_INDEX_SNAPSHOT_KEY, None)
    content_marker = before.pop(_CONTENT_SNAPSHOT_KEY, None)
    staged_marker = before.pop(_STAGED_SNAPSHOT_KEY, None)
    pre_index = _parse_index_snapshot_marker(index_marker) if index_marker is not None else set()
    pre_staged = (
        _parse_index_snapshot_marker(staged_marker)
        if isinstance(staged_marker, str)
        else set()
    )
    current_index: set[str] | None = None
    content_before: dict[str, str] = {}
    if content_marker is not None:
        try:
            decoded = json.loads(content_marker)
        except (TypeError, ValueError):
            decoded = {}
        if isinstance(decoded, dict):
            content_before = {
                str(path): str(signature)
                for path, signature in decoded.items()
                if isinstance(signature, str)
            }
    prefixes = _relative_exclude_prefixes(workspace, exclude_paths)
    produced: list[str] = []
    for path, fingerprint in sorted(current.items()):
        if _is_excluded_path(path, prefixes):
            continue
        if path not in before or before[path] != fingerprint:
            # A path present before the task with identical worktree content
            # and mode but a different porcelain status was only staged (or
            # unstaged) during the task. That is pre-existing user work, not
            # task output, so leave it out of the commit.
            if (
                path in before
                and path in content_before
                and content_before[path].startswith(("sha256:", "link:"))
                and _worktree_signature(workspace, path) == content_before[path]
            ):
                continue
            target = workspace / path
            if not (target.exists() or target.is_symlink()):
                if not _tracked_in_head(workspace, path):
                    if path not in pre_index:
                        # Introduced by the task (staged and then deleted, or
                        # otherwise indexed without a pre-existing index
                        # entry): drop the stale index entry so the commit
                        # and the index stay consistent.
                        _git(
                            workspace,
                            "reset",
                            "-q",
                            "--",
                            path,
                            literal_pathspecs=True,
                        )
                    # else: pre-existing index entry (the task did not stage
                    # it); leave it untouched even when the worktree copy is
                    # gone.
                    continue
                if path in pre_staged:
                    # The index still holds a pre-existing staged entry and
                    # the worktree copy is missing, so the task did not stage
                    # a removal here. `git commit --only <path>` would commit
                    # the deletion from the worktree and overwrite that index
                    # entry, dropping the staged blob; exclude the path and
                    # let the operator resolve the conflict explicitly.
                    if current_index is None:
                        current_index = _index_paths(workspace)
                    if path in current_index:
                        continue
            produced.append(path)
    # A staged rename is committed when its destination is task-owned so the
    # commit records the rename instead of committing just the destination
    # and leaving the deletion (of the old path and of a pre-existing rename)
    # behind. An index-only source -- a brand-new file the task staged and
    # then renamed -- is not tracked in HEAD and must not become a commit
    # pathspec.
    produced_set = set(produced)
    for destination, source in renames:
        if destination not in produced_set or source in produced_set:
            continue
        if _tracked_in_head(workspace, source):
            produced.append(source)
    return produced


def _protected_or_mismatched(
    workspace: Path,
    task: Task,
    policy: Policy,
    *,
    expected_branch: str | None,
) -> str | None:
    actual = current_branch(workspace)
    if actual is None:
        return "branch_detection_failed"
    if actual == "HEAD":
        return "detached_head"
    expected = expected_branch
    if expected is None and isinstance(task.branch, str) and task.branch.strip():
        expected = task.branch.strip()
        if expected.startswith("refs/heads/"):
            expected = expected[len("refs/heads/") :]
    if expected is not None and actual != expected:
        return f"branch_mismatch:{actual}!={expected}"
    denial = policy.branch_denial_reason(actual)
    if denial is not None:
        return f"{denial}:{actual}"
    return None


def commit_verified_work(
    task: Task,
    workspace: Path,
    *,
    base_head: str | None = None,
    policy: Policy | None = None,
    pre_snapshot: dict[str, str] | None = None,
    state_dir: Path | str | None = None,
    expected_branch: str | None = None,
) -> CommitResult:
    """Commit only task-owned paths on the expected, non-protected branch."""
    workspace = Path(workspace)
    active_policy = policy or Policy()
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
    branch_problem = _protected_or_mismatched(
        workspace, task, active_policy, expected_branch=expected_branch
    )
    if branch_problem is not None:
        return CommitResult(
            commit_present=False,
            reason=branch_problem,
        )
    head = current_head(workspace)
    exclude: list[Path | str] = []
    if state_dir is not None:
        exclude.append(Path(state_dir))
    if active_policy.state_dir is not None:
        exclude.append(Path(active_policy.state_dir))
    if head is not None and head != base_head:
        if base_head is None or pre_snapshot is None:
            # The base is unknown (or no snapshot exists), so a HEAD move
            # cannot be tied to this task; stay conservative and report the
            # harness commit as the task's result.
            return CommitResult(
                commit_present=True,
                sha=head,
                reason="harness_commit_detected",
            )
        # A harness commit is evidence that the agent committed something, but
        # not that it committed every task-owned path: `git commit -am` leaves
        # new untracked files behind.  Commit those files on top instead of
        # reporting success and dropping them.
        if not task_produced_paths(
            workspace, pre_snapshot, exclude_paths=tuple(exclude)
        ):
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
    paths = task_produced_paths(
        workspace, pre_snapshot, exclude_paths=tuple(exclude)
    )
    if not paths:
        return CommitResult(
            commit_present=False,
            sha=head,
            reason="no_task_changes_to_commit",
        )
    # Stage only the selected task-owned paths; never a blind `git add -A`.
    # Missing paths (deletions, and the source half of a staged rename) are
    # deliberately not passed to `git add`: git reports no matching files for
    # a path deleted in the index, and `git commit --only` records the
    # deletion from the pathspec itself. Pathspecs are literal so a task-owned
    # file such as ":colon.txt" is matched by name rather than treated as
    # pathspec magic.
    add_paths = [
        path
        for path in paths
        if (workspace / path).exists() or (workspace / path).is_symlink()
    ]
    if add_paths:
        added = _git(
            workspace,
            "add",
            "--",
            *add_paths,
            literal_pathspecs=True,
        )
        if added.returncode != 0:
            return CommitResult(
                commit_present=False,
                reason=f"git_add_failed:{added.stderr.strip()[:200]}",
            )
    message = f"autopilot: {task.id} {task.title}".strip()
    # Commit only the task paths: plain `git commit` would sweep any
    # pre-existing staged changes into the task commit, while `--only`
    # commits the paths from the worktree and leaves other index entries
    # staged.
    committed = _git(
        workspace,
        "commit",
        "-m",
        message,
        "--only",
        "--",
        *paths,
        literal_pathspecs=True,
    )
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
    expected_branch: str | None = None,
) -> PushResult:
    """Push only under explicit policy on the verified actual branch."""
    workspace = Path(workspace)
    actual = current_branch(workspace) if is_git_workspace(workspace) else None
    branch = task.branch or actual
    if isinstance(branch, str):
        branch = branch.strip() or None
        if branch and branch.startswith("refs/heads/"):
            branch = branch[len("refs/heads/") :]
    if expected_branch is not None and branch != expected_branch:
        return PushResult(attempted=False, denied_reason="branch_mismatch")
    if actual is not None and branch is not None and actual != branch:
        return PushResult(attempted=False, denied_reason="branch_mismatch")
    denial = policy.push_denial_reason(branch, force=False)
    if denial is not None:
        return PushResult(attempted=False, denied_reason=denial)
    if not is_git_workspace(workspace):
        return PushResult(attempted=False, denied_reason="not_a_git_repository")
    completed = _git(workspace, "push", "origin", str(branch))
    if completed.returncode != 0:
        return PushResult(
            attempted=True,
            pushed=False,
            error=completed.stderr.strip()[:300],
        )
    return PushResult(attempted=True, pushed=True)
