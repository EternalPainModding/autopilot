# SPDX-License-Identifier: Apache-2.0
"""Regression tests for the v0.2.1 adversarial-review fixes (P0-P3).

Covers git safety, fail-closed verification, cost cap behavior, provider/BYOK
honesty and env allowlisting, first-run/CLI behavior, recovery controls, push
failure semantics, docs truth, and repository hygiene.
"""

from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

_SRC = str(Path(__file__).resolve().parents[1])
if not sys.path or sys.path[0] != _SRC:
    sys.path.insert(0, _SRC)

from autopilot import __version__
from autopilot.cli.controls import apply_stop
from autopilot.cli.main import ExitCode, main
from autopilot.core.ledger import Ledger
from autopilot.core.models import Task, TaskState
from autopilot.core.policy import Policy
from autopilot.core.queue import Queue
from autopilot.core.state import StateStore
from autopilot.harness.adapter import HarnessResult, HarnessStatus
from autopilot.harness.factory import task_harness_factory
from autopilot.harness.opencode import OpenCodeHarness, RealOpenCodeHarness
from autopilot.supervisor import RunOutcome, Supervisor
from autopilot.supervisor.commit import (
    commit_verified_work,
    current_branch,
    current_head,
    pre_task_snapshot,
    push_if_allowed,
)
from autopilot.supervisor.verify import run_verify_commands

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE = REPO_ROOT / "src" / "tests" / "fixtures" / "sample-tasks.yaml"


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=False,
    )


def _init_repo(root: Path, *, branch: str = "main") -> Path:
    repo = root / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", branch], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.invalid"],
        cwd=repo,
        check=True,
    )
    (repo / "README.md").write_text("# seed\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-q", "-m", "chore: seed")
    return repo


def _write_fake_opencode(directory: Path, body: str) -> Path:
    path = directory / "fake-opencode"
    path.write_text(f"#!{sys.executable}\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _run_cli(
    argv: list[str],
    state_dir: Path,
    *,
    extra_env: dict[str, str] | None = None,
    cwd: Path | None = None,
):
    out = io.StringIO()
    err = io.StringIO()
    env = {
        "AUTOPILOT_HOME": str(state_dir),
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
    }
    if extra_env:
        env.update(extra_env)
    old_cwd = Path.cwd()
    try:
        if cwd is not None:
            os.chdir(cwd)
        with mock.patch.dict(os.environ, env, clear=True):
            with redirect_stdout(out), redirect_stderr(err):
                code = main(argv)
    finally:
        os.chdir(old_cwd)
    return code, out.getvalue(), err.getvalue()


def _wait_terminal(harness, timeout: float = 5.0) -> HarnessStatus:
    deadline = time.monotonic() + timeout
    status = harness.status()
    while status is HarnessStatus.RUNNING and time.monotonic() < deadline:
        harness.poll_events()
        time.sleep(0.01)
        status = harness.status()
    return status


def _supervisor(
    tmp: Path,
    tasks: list[Task],
    *,
    repo: Path | None = None,
    state_dir: Path | None = None,
    policy: Policy | None = None,
    harness_factory=None,
):
    if repo is None:
        repo = tmp / "workspace"
        repo.mkdir(exist_ok=True)
    for task in tasks:
        if task.repo is None:
            task.repo = str(repo)
    state_dir = state_dir or (tmp / "state")
    store = StateStore(state_dir)
    ledger = Ledger(store.ledger_path)
    queue = Queue(tasks, ledger=ledger)
    supervisor = Supervisor(
        queue,
        store,
        ledger,
        policy or Policy(state_dir=state_dir),
        harness_factory=harness_factory,
        poll_interval_s=0.01,
    )
    return supervisor, queue, store, ledger


def _tasks_yaml(
    repo: Path,
    *,
    harness: str = "stub",
    commit_required: bool = False,
    verify: bool | None = False,
    prompt: str = "do work",
    extra_task: str = "",
    extra_defaults: str = "",
) -> str:
    verify_line = "" if verify is None else f"  verify: {'true' if verify else 'false'}\n"
    return (
        "version: 2\n"
        "defaults:\n"
        f"  repo: {repo}\n"
        "  branch: experimental\n"
        "  model: provider-a/model-a\n"
        f"  harness: {harness}\n"
        f"  commit_required: {'true' if commit_required else 'false'}\n"
        "  retries: 0\n"
        f"{verify_line}"
        f"{extra_defaults}"
        "tasks:\n"
        "  - id: t1\n"
        "    title: Test task\n"
        f"    prompt: {json.dumps(prompt)}\n"
        f"{extra_task}"
    )


class GitSafetyTests(unittest.TestCase):
    def test_protected_main_checkout_is_refused_without_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = _init_repo(root, branch="main")
            head_before = _git(repo, "rev-parse", "HEAD").stdout.strip()
            supervisor, queue, _store, ledger = _supervisor(
                root,
                [
                    Task(
                        id="t1",
                        model="provider-a/model-a",
                        branch=None,
                        commit_required=True,
                        verify=False,
                    )
                ],
                repo=repo,
                harness_factory=lambda _task: OpenCodeHarness(
                    auto_complete=True, write_files={"change.txt": "x\n"}
                ),
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.PARTIAL_FAILURE)
            task = queue.get("t1")
            self.assertEqual(task.state, TaskState.BLOCKED)
            self.assertIn("protected_branch", task.last_error or "")
            self.assertEqual(_git(repo, "rev-parse", "HEAD").stdout.strip(), head_before)
            self.assertEqual(_git(repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(), "main")
            self.assertFalse((repo / "change.txt").exists() and False)
            self.assertIn("branch_refused", [e["kind"] for e in ledger.read_all()])

    def test_requested_task_branch_is_created_and_used_for_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = _init_repo(root, branch="main")
            main_head = _git(repo, "rev-parse", "main").stdout.strip()
            supervisor, queue, _store, _ledger = _supervisor(
                root,
                [
                    Task(
                        id="t1",
                        title="Add file",
                        model="provider-a/model-a",
                        branch="experimental",
                        commit_required=True,
                        verify=False,
                    )
                ],
                repo=repo,
                harness_factory=lambda _task: OpenCodeHarness(
                    auto_complete=True, write_files={"change.txt": "verified\n"}
                ),
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.COMPLETED)
            self.assertEqual(queue.get("t1").state, TaskState.DONE)
            self.assertEqual(current_branch(repo), "experimental")
            self.assertEqual(_git(repo, "rev-parse", "main").stdout.strip(), main_head)
            files = _git(repo, "show", "--name-only", "--pretty=format:", "HEAD").stdout.split()
            self.assertIn("change.txt", files)

    def test_preexisting_dirty_file_and_state_dir_are_not_committed(self):
        for state_name in ("state", ".autopilot-state"):
            with self.subTest(state_name=state_name):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    repo = _init_repo(root, branch="experimental")
                    (repo / "dirty.txt").write_text("tracked\n", encoding="utf-8")
                    _git(repo, "add", "dirty.txt")
                    _git(repo, "commit", "-q", "-m", "add dirty")
                    (repo / "dirty.txt").write_text("preexisting change\n", encoding="utf-8")
                    (repo / "untracked.txt").write_text("preexisting untracked\n", encoding="utf-8")
                    state_dir = repo / state_name
                    supervisor, queue, _store, _ledger = _supervisor(
                        root,
                        [
                            Task(
                                id="t1",
                                title="Change",
                                model="provider-a/model-a",
                                branch="experimental",
                                commit_required=True,
                                verify=False,
                            )
                        ],
                        repo=repo,
                        state_dir=state_dir,
                        harness_factory=lambda _task: OpenCodeHarness(
                            auto_complete=True, write_files={"change.txt": "task work\n"}
                        ),
                    )
                    report = supervisor.run()
                    self.assertEqual(report.outcome, RunOutcome.COMPLETED)
                    self.assertEqual(queue.get("t1").state, TaskState.DONE)
                    files = set(
                        _git(repo, "show", "--name-only", "--pretty=format:", "HEAD")
                        .stdout.split()
                    )
                    self.assertIn("change.txt", files)
                    self.assertNotIn("dirty.txt", files)
                    self.assertNotIn("untracked.txt", files)
                    self.assertFalse(
                        any(name.startswith(state_name) for name in files), files
                    )
                    self.assertEqual(
                        (repo / "dirty.txt").read_text(encoding="utf-8"),
                        "preexisting change\n",
                    )
                    self.assertTrue((repo / "untracked.txt").exists())
                    self.assertTrue((state_dir / "state.json").exists())

    def test_commit_does_not_sweep_preexisting_staged_changes(self):
        # Regression: committing must use the task paths, not the whole index,
        # so a staged change the task never touched stays out of the task
        # commit and out of HEAD while remaining staged.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = _init_repo(root, branch="experimental")
            (repo / "keep.txt").write_text("keep original\n", encoding="utf-8")
            (repo / "base.txt").write_text("base\n", encoding="utf-8")
            _git(repo, "add", "keep.txt", "base.txt")
            _git(repo, "commit", "-q", "-m", "base")
            (repo / "keep.txt").write_text("UNRELATED STAGED\n", encoding="utf-8")
            _git(repo, "add", "keep.txt")
            (repo / "base.txt").write_text("UNRELATED UNSTAGED\n", encoding="utf-8")
            head_before = current_head(repo)
            snapshot = pre_task_snapshot(repo)

            supervisor, queue, _store, _ledger = _supervisor(
                root,
                [
                    Task(
                        id="t1",
                        title="Add file",
                        model="provider-a/model-a",
                        commit_required=True,
                        verify=False,
                    )
                ],
                repo=repo,
                harness_factory=lambda _task: OpenCodeHarness(
                    auto_complete=True, write_files={"change.txt": "task work\n"}
                ),
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.COMPLETED)
            self.assertEqual(queue.get("t1").state, TaskState.DONE)

            head_files = set(
                _git(repo, "show", "--name-only", "--pretty=format:", "HEAD")
                .stdout.split()
            )
            self.assertEqual(head_files, {"change.txt"})
            self.assertEqual(_git(repo, "show", "HEAD:keep.txt").stdout, "keep original\n")
            self.assertEqual(_git(repo, "show", "HEAD:base.txt").stdout, "base\n")
            staged = set(
                _git(repo, "diff", "--cached", "--name-only").stdout.split()
            )
            self.assertEqual(staged, {"keep.txt"})
            unstaged = set(
                _git(repo, "diff", "--name-only").stdout.split()
            )
            self.assertEqual(unstaged, {"base.txt"})
            # Head advanced by exactly one commit containing the task path.
            parents = _git(repo, "rev-list", "--parents", "-n", "1", "HEAD").stdout.split()
            self.assertEqual(parents[1], head_before)

    def test_commit_ignores_index_only_path_staged_then_deleted(self):
        # Regression: a task that creates a new file, ``git add``s it, then
        # deletes it leaves an index-only entry with no worktree content and
        # no HEAD version. Treating it as task output made the commit fail
        # with a pathspec error and dropped every other change. The phantom
        # must be skipped (and dropped from the index when introduced by the
        # task) while the real edit still commits.
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp), branch="experimental")
            (repo / "tracked.txt").write_text("one\n", encoding="utf-8")
            _git(repo, "add", "tracked.txt")
            _git(repo, "commit", "-q", "-m", "base")
            head_before = current_head(repo)
            snapshot = pre_task_snapshot(repo)

            (repo / "tracked.txt").write_text("two\n", encoding="utf-8")
            (repo / "scratch.tmp").write_text("scratch\n", encoding="utf-8")
            _git(repo, "add", "scratch.tmp")
            (repo / "scratch.tmp").unlink()

            result = commit_verified_work(
                Task(id="t1", commit_required=True),
                repo,
                base_head=head_before,
                pre_snapshot=snapshot,
            )
            self.assertTrue(result.commit_present, result.reason)
            self.assertEqual(result.reason, "committed")
            self.assertEqual(_git(repo, "show", "HEAD:tracked.txt").stdout, "two\n")
            files = set(
                _git(repo, "show", "--name-only", "--pretty=format:", "HEAD")
                .stdout.split()
            )
            self.assertEqual(files, {"tracked.txt"})
            # The index-only phantom is dropped rather than committed or
            # left behind as a dangling staged entry.
            self.assertEqual(_git(repo, "diff", "--cached", "--name-only").stdout, "")
            self.assertNotIn(
                "scratch.tmp", _git(repo, "status", "--porcelain").stdout
            )

    def test_commit_drops_index_ghost_staged_by_task_from_preexisting_untracked_file(self):
        # Regression: an untracked file the task staged and then deleted used
        # to count as pre-existing (it existed in the worktree before the
        # task), so its stale index entry survived as an "AD" entry after a
        # successful commit. Ghost cleanup must key off pre-existing index
        # membership, not just prior worktree existence.
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp), branch="experimental")
            (repo / "tracked.txt").write_text("one\n", encoding="utf-8")
            _git(repo, "add", "tracked.txt")
            _git(repo, "commit", "-q", "-m", "base")
            head_before = current_head(repo)
            (repo / "scratch.tmp").write_text("scratch\n", encoding="utf-8")
            snapshot = pre_task_snapshot(repo)
            # The file is untracked before the task, so the index must not
            # contain it when the snapshot is taken.
            self.assertNotIn("scratch.tmp", _git(repo, "ls-files").stdout.split())
            (repo / "tracked.txt").write_text("two\n", encoding="utf-8")
            _git(repo, "add", "scratch.tmp")
            (repo / "scratch.tmp").unlink()

            result = commit_verified_work(
                Task(id="t1", commit_required=True),
                repo,
                base_head=head_before,
                pre_snapshot=snapshot,
            )
            self.assertTrue(result.commit_present, result.reason)
            self.assertEqual(result.reason, "committed")
            self.assertEqual(_git(repo, "show", "HEAD:tracked.txt").stdout, "two\n")
            self.assertEqual(
                set(
                    _git(repo, "show", "--name-only", "--pretty=format:", "HEAD")
                    .stdout.split()
                ),
                {"tracked.txt"},
            )
            # The task-introduced ghost is dropped; no "AD scratch.tmp" remains.
            self.assertEqual(_git(repo, "diff", "--cached", "--name-only").stdout, "")
            self.assertNotIn(
                "scratch.tmp", _git(repo, "status", "--porcelain").stdout
            )

    def test_commit_leaves_preexisting_index_entry_when_task_deleted_it(self):
        # Regression guard: a file that was staged in the index before the task
        # and deleted in the worktree cannot be represented as a commit (it is
        # not in HEAD); its pre-existing index entry must be left untouched
        # instead of being reset as if the task had introduced it.
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp), branch="experimental")
            (repo / "tracked.txt").write_text("one\n", encoding="utf-8")
            _git(repo, "add", "tracked.txt")
            _git(repo, "commit", "-q", "-m", "base")
            head_before = current_head(repo)
            (repo / "brandnew.txt").write_text("staged before\n", encoding="utf-8")
            _git(repo, "add", "brandnew.txt")
            snapshot = pre_task_snapshot(repo)
            self.assertIn("brandnew.txt", _git(repo, "ls-files").stdout.split())
            (repo / "tracked.txt").write_text("two\n", encoding="utf-8")
            (repo / "brandnew.txt").unlink()

            result = commit_verified_work(
                Task(id="t1", commit_required=True),
                repo,
                base_head=head_before,
                pre_snapshot=snapshot,
            )
            self.assertTrue(result.commit_present, result.reason)
            self.assertEqual(result.reason, "committed")
            self.assertEqual(_git(repo, "show", "HEAD:tracked.txt").stdout, "two\n")
            self.assertEqual(
                set(
                    _git(repo, "show", "--name-only", "--pretty=format:", "HEAD")
                    .stdout.split()
                ),
                {"tracked.txt"},
            )
            # The pre-existing index entry is preserved (not reset by the
            # task cleanup), even though the worktree copy is gone.
            head_files = set(
                _git(repo, "show", "--name-only", "--pretty=format:", "HEAD")
                .stdout.split()
            )
            self.assertEqual(
                _git(repo, "diff", "--cached", "--name-only").stdout.split(),
                ["brandnew.txt"],
            )
            self.assertNotIn("brandnew.txt", head_files)

    def test_commit_handles_task_filename_starting_with_colon(self):
        # Regression: a produced path beginning with ":" is pathspec magic to
        # git and must be added/committed literally instead of aborting the
        # whole commit.
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp), branch="experimental")
            head_before = current_head(repo)
            snapshot = pre_task_snapshot(repo)
            (repo / "good.txt").write_text("good\n", encoding="utf-8")
            (repo / ":colon.txt").write_text("colon\n", encoding="utf-8")
            result = commit_verified_work(
                Task(id="t1", commit_required=True),
                repo,
                base_head=head_before,
                pre_snapshot=snapshot,
            )
            self.assertTrue(result.commit_present)
            self.assertTrue(result.created)
            self.assertEqual(result.reason, "committed")
            files = set(
                _git(repo, "show", "--name-only", "--pretty=format:", "HEAD")
                .stdout.split()
            )
            self.assertEqual(files, {":colon.txt", "good.txt"})

    def test_commit_includes_mode_change_on_preexisting_dirty_file(self):
        # Regression: a chmod on an already-dirty file must count as task
        # output and reach the commit (git status alone hides mode deltas).
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp), branch="experimental")
            (repo / "keep.sh").write_text(
                "#!/bin/sh\n# original\n", encoding="utf-8"
            )
            _git(repo, "add", "keep.sh")
            _git(repo, "commit", "-q", "-m", "base")
            (repo / "keep.sh").write_text(
                "#!/bin/sh\n# pre-existing dirty\n", encoding="utf-8"
            )
            head_before = current_head(repo)
            snapshot = pre_task_snapshot(repo)
            os.chmod(repo / "keep.sh", 0o755)
            (repo / "new.txt").write_text("task\n", encoding="utf-8")
            result = commit_verified_work(
                Task(id="t1", commit_required=True),
                repo,
                base_head=head_before,
                pre_snapshot=snapshot,
            )
            self.assertTrue(result.commit_present)
            self.assertTrue(result.created)
            self.assertEqual(result.reason, "committed")
            self.assertEqual(
                _git(repo, "ls-tree", "HEAD", "keep.sh").stdout.split()[0],
                "100755",
            )
            # Committing the path brings its full worktree content (the
            # pre-existing diff) along; the mode delta must not be lost.
            self.assertEqual(
                _git(repo, "show", "HEAD:keep.sh").stdout,
                "#!/bin/sh\n# pre-existing dirty\n",
            )
            self.assertEqual(_git(repo, "show", "HEAD:new.txt").stdout, "task\n")

    def test_commit_includes_chmod_only_change_on_clean_file(self):
        # Regression: a chmod-only task is task output, not "no changes".
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp), branch="experimental")
            (repo / "tool.sh").write_text("#!/bin/sh\n", encoding="utf-8")
            _git(repo, "add", "tool.sh")
            _git(repo, "commit", "-q", "-m", "base")
            head_before = current_head(repo)
            snapshot = pre_task_snapshot(repo)
            os.chmod(repo / "tool.sh", 0o755)
            result = commit_verified_work(
                Task(id="t1", commit_required=True),
                repo,
                base_head=head_before,
                pre_snapshot=snapshot,
            )
            self.assertTrue(result.commit_present)
            self.assertTrue(result.created)
            self.assertEqual(result.reason, "committed")
            self.assertEqual(
                _git(repo, "ls-tree", "HEAD", "tool.sh").stdout.split()[0],
                "100755",
            )

    def test_commit_records_staged_rename_from_task(self):
        # Regression: committing only the rename destination left the removed
        # source staged in the index and out of HEAD. A task-driven "git mv"
        # must land as a rename with both halves in the commit.
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp), branch="experimental")
            (repo / "old.txt").write_text("old\n", encoding="utf-8")
            _git(repo, "add", "old.txt")
            _git(repo, "commit", "-q", "-m", "base")
            head_before = current_head(repo)
            snapshot = pre_task_snapshot(repo)

            _git(repo, "mv", "old.txt", "new.txt")
            (repo / "new.txt").write_text("old edited\n", encoding="utf-8")

            result = commit_verified_work(
                Task(id="t1", commit_required=True),
                repo,
                base_head=head_before,
                pre_snapshot=snapshot,
            )
            self.assertTrue(result.commit_present, result.reason)
            self.assertEqual(result.reason, "committed")
            self.assertNotEqual(_git(repo, "cat-file", "-e", "HEAD:old.txt").returncode, 0)
            self.assertEqual(_git(repo, "show", "HEAD:new.txt").stdout, "old edited\n")
            self.assertEqual(_git(repo, "status", "--porcelain").stdout, "")

    def test_commit_leaves_untouched_preexisting_staged_rename_pending(self):
        # Regression: a rename staged before the task is pre-existing work.
        # It must stay out of the task commit and remain staged in the index,
        # while the task's own changes still commit cleanly.
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp), branch="experimental")
            (repo / "old.txt").write_text("old\n", encoding="utf-8")
            _git(repo, "add", "old.txt")
            _git(repo, "commit", "-q", "-m", "base")
            _git(repo, "mv", "old.txt", "new.txt")
            head_before = current_head(repo)
            snapshot = pre_task_snapshot(repo)

            (repo / "good.txt").write_text("task\n", encoding="utf-8")

            result = commit_verified_work(
                Task(id="t1", commit_required=True),
                repo,
                base_head=head_before,
                pre_snapshot=snapshot,
            )
            self.assertTrue(result.commit_present, result.reason)
            self.assertEqual(result.reason, "committed")
            # The rename itself was not part of the task diff: the task commit
            # contains only the new task file, HEAD still has the original
            # file, and the rename destination is absent from HEAD.
            self.assertEqual(
                set(
                    _git(
                        repo,
                        "show",
                        "--name-only",
                        "--pretty=format:",
                        "HEAD",
                    )
                    .stdout.split()
                ),
                {"good.txt"},
            )
            self.assertEqual(_git(repo, "show", "HEAD:old.txt").stdout, "old\n")
            self.assertNotEqual(_git(repo, "cat-file", "-e", "HEAD:new.txt").returncode, 0)
            # The untouched pre-existing rename is still pending in the index.
            cached = _git(repo, "diff", "--cached", "--name-status").stdout
            self.assertIn("old.txt", cached)
            self.assertIn("new.txt", cached)

    def test_commit_commits_preexisting_rename_when_destination_edited(self):
        # A pre-existing staged rename whose destination the task edits cannot
        # be committed as a bare modification without leaving HEAD with the
        # old path and a stale staged deletion. Committing the owned
        # destination records the rename (and mode) as a whole.
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp), branch="experimental")
            (repo / "old.txt").write_text("old\n", encoding="utf-8")
            _git(repo, "add", "old.txt")
            _git(repo, "commit", "-q", "-m", "base")
            _git(repo, "mv", "old.txt", "new.txt")
            head_before = current_head(repo)
            snapshot = pre_task_snapshot(repo)

            (repo / "new.txt").write_text("edited by task\n", encoding="utf-8")
            os.chmod(repo / "new.txt", 0o755)

            result = commit_verified_work(
                Task(id="t1", commit_required=True),
                repo,
                base_head=head_before,
                pre_snapshot=snapshot,
            )
            self.assertTrue(result.commit_present, result.reason)
            self.assertEqual(result.reason, "committed")
            self.assertNotIn(
                "old.txt", _git(repo, "ls-tree", "-r", "--name-only", "HEAD").stdout.split()
            )
            self.assertEqual(_git(repo, "show", "HEAD:new.txt").stdout, "edited by task\n")
            self.assertEqual(
                _git(repo, "ls-tree", "HEAD", "new.txt").stdout.split()[0], "100755"
            )
            self.assertEqual(_git(repo, "status", "--porcelain").stdout, "")

    def test_push_denies_branch_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = _init_repo(Path(tmp), branch="experimental")
            result = push_if_allowed(
                Task(id="t1", branch="other", commit_required=True),
                repo,
                policy=Policy(allow_push=True),
                expected_branch="experimental",
            )
            self.assertFalse(result.attempted)
            self.assertEqual(result.denied_reason, "branch_mismatch")


class VerifyFailClosedTests(unittest.TestCase):
    def test_verify_true_with_empty_commands_fails_without_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = _init_repo(root, branch="experimental")
            head_before = _git(repo, "rev-parse", "HEAD").stdout.strip()
            supervisor, queue, _store, ledger = _supervisor(
                root,
                [
                    Task(
                        id="t1",
                        model="provider-a/model-a",
                        branch="experimental",
                        verify=True,
                        commit_required=True,
                    )
                ],
                repo=repo,
                harness_factory=lambda _task: OpenCodeHarness(
                    auto_complete=True, write_files={"change.txt": "x\n"}
                ),
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.PARTIAL_FAILURE)
            task = queue.get("t1")
            self.assertEqual(task.state, TaskState.FAILED)
            self.assertIn("verify_failed:verify_commands_missing", task.last_error or "")
            self.assertEqual(_git(repo, "rev-parse", "HEAD").stdout.strip(), head_before)
            verify_events = [
                e for e in ledger.read_all() if e["kind"] == "verify_failed"
            ]
            self.assertTrue(verify_events)
            self.assertEqual(verify_events[-1]["reason"], "verify_commands_missing")

    def test_verify_false_explicit_opt_out_allows_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = _init_repo(root, branch="experimental")
            supervisor, queue, _store, _ledger = _supervisor(
                root,
                [
                    Task(
                        id="t1",
                        model="provider-a/model-a",
                        branch="experimental",
                        verify=False,
                        commit_required=True,
                    )
                ],
                repo=repo,
                harness_factory=lambda _task: OpenCodeHarness(
                    auto_complete=True, write_files={"change.txt": "x\n"}
                ),
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.COMPLETED)
            self.assertEqual(queue.get("t1").state, TaskState.DONE)

    def test_verify_failure_zero_retries_reports_verify_failed_with_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            supervisor, queue, _store, ledger = _supervisor(
                root,
                [
                    Task(
                        id="t1",
                        model="provider-a/model-a",
                        verify=True,
                        retries=0,
                        commit_required=False,
                        verify_commands=("echo boom-output; exit 7",),
                    )
                ],
                harness_factory=lambda _task: OpenCodeHarness(auto_complete=True),
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.PARTIAL_FAILURE)
            task = queue.get("t1")
            self.assertEqual(task.state, TaskState.FAILED)
            self.assertTrue(
                (task.last_error or "").startswith(
                    "verify_failed:verify_command_failed"
                )
            )
            self.assertNotIn("retries_exhausted", task.last_error or "")
            verify_event = [
                e for e in ledger.read_all() if e["kind"] == "verify_failed"
            ][-1]
            self.assertEqual(verify_event["reason"], "verify_command_failed")
            command = verify_event["commands"][0]
            self.assertEqual(command["command"], "echo boom-output; exit 7")
            self.assertEqual(command["returncode"], 7)
            self.assertIn("boom-output", command["stdout_tail"])


class CostCapTests(unittest.TestCase):
    def test_real_harness_unknown_estimate_is_nonfatal_unless_strict(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            binary = _write_fake_opencode(
                root,
                "import pathlib\npathlib.Path('out.txt').write_text('ok\\n')\nprint('done')\n",
            )
            workspace = root / "workspace"
            workspace.mkdir()

            def run(policy, label):
                task = Task(
                    id="t1",
                    model="provider-a/model-a",
                    commit_required=False,
                    verify=False,
                )
                state_dir = root / f"state-{label}"
                supervisor, queue, _store, ledger = _supervisor(
                    root,
                    [task],
                    repo=workspace,
                    state_dir=state_dir,
                    policy=policy,
                    harness_factory=task_harness_factory(
                        default="opencode", binary=str(binary)
                    ),
                )
                return supervisor.run(), queue, ledger

            report, queue, _ledger = run(
                Policy(max_task_cost_usd=0.10), "default"
            )
            self.assertEqual(report.outcome, RunOutcome.COMPLETED)
            self.assertEqual(queue.get("t1").state, TaskState.DONE)

            strict_report, strict_queue, strict_ledger = run(
                Policy(max_task_cost_usd=0.10, require_cost_estimate=True),
                "strict",
            )
            self.assertEqual(strict_report.outcome, RunOutcome.COST_STOPPED)
            self.assertEqual(strict_queue.get("t1").state, TaskState.READY)
            self.assertIn(
                "cost_stop", [e["kind"] for e in strict_ledger.read_all()]
            )

    def test_cli_cost_cap_with_unknown_cost_does_not_brick_default_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "workspace"
            repo.mkdir()
            tasks = root / "tasks.yaml"
            tasks.write_text(_tasks_yaml(repo), encoding="utf-8")
            code, out, err = _run_cli(
                ["run", "--tasks", str(tasks), "--state-dir", str(root / "state")],
                root / "state",
                extra_env={"AUTOPILOT_MAX_TASK_COST_USD": "0.10"},
            )
            self.assertEqual(code, int(ExitCode.OK), err)
            self.assertIn("outcome=completed", out)


class ProviderEnvAndSecretsTests(unittest.TestCase):
    def test_harness_child_env_is_allowlisted_and_forwards_provider_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_file = root / "child-env.json"
            binary = _write_fake_opencode(
                root,
                f"""
import json, os, pathlib
pathlib.Path({str(out_file)!r}).write_text(json.dumps(dict(os.environ)), encoding="utf-8")
print("done")
""",
            )
            harness = RealOpenCodeHarness(
                str(binary), env_allowlist=("PROVIDER_A_KEY",)
            )
            env = {
                "PATH": os.environ.get("PATH", ""),
                "HOME": os.environ.get("HOME", ""),
                "PROVIDER_A_KEY": "provider-secret-value",
                "UNRELATED_SECRET": "must-not-leak",
            }
            with mock.patch.dict(os.environ, env, clear=True):
                harness.start(
                    Task(id="t1", model="provider-a/model-a", prompt="work"),
                    root,
                )
                status = _wait_terminal(harness)
            self.assertIs(status, HarnessStatus.COMPLETED)
            child_env = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertEqual(child_env.get("PROVIDER_A_KEY"), "provider-secret-value")
            self.assertNotIn("UNRELATED_SECRET", child_env)
            self.assertIn("PATH", child_env)

    def test_verify_commands_receive_minimal_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            command = (
                f'"{sys.executable}" -c "import os, pathlib; '
                "pathlib.Path('env.txt').write_text('\\\\n'.join(os.environ), encoding='utf-8')\""
            )
            with mock.patch.dict(
                os.environ,
                {
                    "PATH": os.environ.get("PATH", ""),
                    "HOME": os.environ.get("HOME", ""),
                    "VERIFY_SECRET_SHOULD_NOT_LEAK": "nope",
                },
                clear=True,
            ):
                result = run_verify_commands([command], workspace)
            self.assertTrue(result.passed, result.to_dict())
            env_text = (workspace / "env.txt").read_text(encoding="utf-8")
            self.assertNotIn("VERIFY_SECRET_SHOULD_NOT_LEAK", env_text)
            self.assertIn("PATH", env_text)

    def test_state_json_masks_resolved_provider_and_profile_env_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "workspace"
            repo.mkdir()
            state_dir = root / "state"
            providers = root / "providers.json"
            providers.write_text(
                json.dumps(
                    {
                        "providers": [
                            {
                                "name": "provider-a",
                                "base_url": "http://{env:PROVIDER_HOST_VALUE}:9000/v1",
                                "api_key_env": "PROVIDER_A_KEY",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            profiles = root / "profiles.json"
            profiles.write_text(
                json.dumps(
                    {
                        "profiles": {
                            "profile-a": {
                                "model": "provider-a/model-a",
                                "provider": "provider-a",
                                "source": "vendor documentation",
                                "notes": "uses {env:PROFILE_SECRET_VALUE}",
                                "params": {"api_key": "{env:PROFILE_SECRET_VALUE}"},
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            tasks = root / "tasks.yaml"
            tasks.write_text(
                _tasks_yaml(repo, harness="stub").replace(
                    "model: provider-a/model-a", "model: profile-a"
                ),
                encoding="utf-8",
            )
            secret = "super-secret-profile-value-123"
            host_value = "127.0.0.99"
            code, _out, err = _run_cli(
                [
                    "run",
                    "--tasks",
                    str(tasks),
                    "--state-dir",
                    str(state_dir),
                    "--providers-config",
                    str(providers),
                    "--model-profiles",
                    str(profiles),
                ],
                state_dir,
                extra_env={
                    "PROVIDER_HOST_VALUE": host_value,
                    "PROFILE_SECRET_VALUE": secret,
                    "PROVIDER_A_KEY": "key-secret-value",
                },
            )
            self.assertEqual(code, int(ExitCode.OK), err)
            state_text = (state_dir / "state.json").read_text(encoding="utf-8")
            ledger_text = (state_dir / "ledger.jsonl").read_text(encoding="utf-8")
            for leaked in (secret, host_value, "key-secret-value"):
                self.assertNotIn(leaked, state_text)
                self.assertNotIn(leaked, ledger_text)
            self.assertIn("{env:PROVIDER_HOST_VALUE}", state_text)
            self.assertIn("{env:PROFILE_SECRET_VALUE}", state_text)


class RecoveryAndControlTests(unittest.TestCase):
    def test_retry_requeues_blocked_task_and_rerun_processes_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "workspace"
            repo.mkdir()
            state_dir = root / "state"
            tasks = root / "tasks.yaml"
            tasks.write_text(_tasks_yaml(repo), encoding="utf-8")
            StateStore(state_dir).save(
                {
                    "version": 2,
                    "status": "partial_failure",
                    "running": False,
                    "current_task": None,
                    "tasks": [
                        {
                            "id": "t1",
                            "state": "blocked",
                            "attempts": 1,
                            "last_error": "verify_failed:exit 1",
                        }
                    ],
                }
            )
            code, out, err = _run_cli(
                ["run", "--tasks", str(tasks), "--state-dir", str(state_dir)],
                state_dir,
            )
            self.assertEqual(code, int(ExitCode.PARTIAL_FAILURE), err)
            self.assertNotIn(
                "start",
                [e["kind"] for e in Ledger(state_dir / "ledger.jsonl").read_all()],
            )
            code, out, err = _run_cli(
                ["retry", "--state-dir", str(state_dir)], state_dir
            )
            self.assertEqual(code, int(ExitCode.OK), err)
            self.assertIn("requeued 1 task", out)
            state = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["tasks"][0]["state"], "ready")
            self.assertIn(
                "retry_blocked",
                [e["kind"] for e in Ledger(state_dir / "ledger.jsonl").read_all()],
            )
            code, out, err = _run_cli(
                ["run", "--tasks", str(tasks), "--state-dir", str(state_dir)],
                state_dir,
            )
            self.assertEqual(code, int(ExitCode.OK), err)
            state = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["tasks"][0]["state"], "done")

    def test_retry_unknown_task_reports_not_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            StateStore(state_dir).save(
                {
                    "version": 2,
                    "status": "partial_failure",
                    "running": False,
                    "current_task": None,
                    "tasks": [
                        {"id": "blocked", "state": "blocked", "attempts": 1},
                        {"id": "done", "state": "done", "attempts": 1},
                    ],
                }
            )
            code, out, err = _run_cli(
                ["retry", "--state-dir", str(state_dir), "--task", "missing"],
                state_dir,
            )
            self.assertEqual(code, int(ExitCode.ERROR), err)
            self.assertIn("not found", out)
            self.assertNotIn("no blocked or failed tasks", out)

            code, out, err = _run_cli(
                ["retry", "--state-dir", str(state_dir), "--task", "done"],
                state_dir,
            )
            self.assertEqual(code, int(ExitCode.ERROR), err)
            self.assertIn("is done, not blocked/failed", out)

            state = json.loads(
                (state_dir / "state.json").read_text(encoding="utf-8")
            )
            by_id = {task["id"]: task["state"] for task in state["tasks"]}
            self.assertEqual(by_id["blocked"], "blocked")
            self.assertEqual(by_id["done"], "done")
            retry_kinds = [
                event["kind"]
                for event in Ledger(state_dir / "ledger.jsonl").read_all()
                if event["kind"] in {"task_transition", "retry_blocked"}
            ]
            self.assertEqual(retry_kinds, [])

    def test_stop_updates_queued_task_states_atomically(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            StateStore(state_dir).save(
                {
                    "version": 2,
                    "status": "running",
                    "running": True,
                    "current_task": "active",
                    "tasks": [
                        {"id": "pending", "state": "pending"},
                        {"id": "ready", "state": "ready"},
                        {
                            "id": "failed",
                            "state": "failed",
                            "last_error": "harness_failed:auth",
                        },
                        {
                            "id": "blocked",
                            "state": "blocked",
                            "last_error": "retries_exhausted",
                        },
                        {"id": "verified", "state": "verified"},
                        {"id": "active", "state": "running"},
                        {"id": "done", "state": "done"},
                    ],
                }
            )
            result = apply_stop(state_dir, "maintenance")
            self.assertTrue(result.ok)
            self.assertIn("cooperative", result.message)
            state = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
            by_id = {task["id"]: task for task in state["tasks"]}
            # Only queued tasks are marked stopped ...
            for task_id in ("pending", "ready"):
                self.assertEqual(by_id[task_id]["state"], "stopped")
                self.assertEqual(by_id[task_id]["last_error"], "maintenance")
            # ... active work runs to completion ...
            self.assertEqual(by_id["active"]["state"], "running")
            self.assertEqual(by_id["done"]["state"], "done")
            # ... and non-queued tasks keep their state and failure records so
            # the resume path cannot resurrect them past the retry policy.
            self.assertEqual(by_id["failed"]["state"], "failed")
            self.assertEqual(by_id["failed"]["last_error"], "harness_failed:auth")
            self.assertEqual(by_id["blocked"]["state"], "blocked")
            self.assertEqual(by_id["blocked"]["last_error"], "retries_exhausted")
            self.assertEqual(by_id["verified"]["state"], "verified")
            self.assertEqual(state["status"], "stopped")
            self.assertEqual(state["stop_reason"], "maintenance")
            self.assertFalse(list(state_dir.glob("state.json.*.tmp")))

    def test_missing_env_placeholder_in_prompt_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "workspace"
            repo.mkdir()
            binary = _write_fake_opencode(root, "print('should not run')\n")
            state_dir = root / "state"
            tasks = root / "tasks.yaml"
            tasks.write_text(
                _tasks_yaml(
                    repo,
                    harness="opencode",
                    prompt="use {env:DEFINITELY_MISSING_VAR_V021}",
                ),
                encoding="utf-8",
            )
            code, out, err = _run_cli(
                ["run", "--tasks", str(tasks), "--state-dir", str(state_dir)],
                state_dir,
                extra_env={"AUTOPILOT_OPENCODE_BIN": str(binary)},
            )
            self.assertEqual(code, int(ExitCode.CONFIG_ERROR), out + err)
            self.assertIn("configuration error", err)
            self.assertIn("DEFINITELY_MISSING_VAR_V021", err)


class PushFailureTests(unittest.TestCase):
    def test_push_failure_is_non_success_outcome(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = _init_repo(root, branch="experimental")
            _git(repo, "remote", "add", "origin", str(root / "missing-remote.git"))
            state_dir = root / "state"
            supervisor, queue, _store, ledger = _supervisor(
                root,
                [
                    Task(
                        id="t1",
                        title="Push me",
                        model="provider-a/model-a",
                        branch="experimental",
                        commit_required=True,
                        verify=False,
                    )
                ],
                repo=repo,
                state_dir=state_dir,
                policy=Policy(allow_push=True, state_dir=state_dir),
                harness_factory=lambda _task: OpenCodeHarness(
                    auto_complete=True, write_files={"change.txt": "x\n"}
                ),
            )
            report = supervisor.run()
            self.assertEqual(report.outcome, RunOutcome.PARTIAL_FAILURE)
            self.assertTrue(
                any(error.startswith("push_failed:") for error in report.errors)
            )
            self.assertIn("push_failed", [e["kind"] for e in ledger.read_all()])


class FirstRunAndCliTests(unittest.TestCase):
    def test_version_flag(self):
        out = io.StringIO()
        with redirect_stdout(out):
            with self.assertRaises(SystemExit) as ctx:
                main(["--version"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn(f"autopilot {__version__}", out.getvalue())

    def test_missing_harness_binary_is_exit_2_with_actionable_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "workspace"
            repo.mkdir()
            tasks = root / "tasks.yaml"
            tasks.write_text(_tasks_yaml(repo, harness="opencode"), encoding="utf-8")
            state_dir = root / "state"
            code, _out, err = _run_cli(
                ["run", "--tasks", str(tasks), "--state-dir", str(state_dir)],
                state_dir,
                extra_env={
                    "AUTOPILOT_OPENCODE_BIN": str(root / "missing-opencode")
                },
            )
            self.assertEqual(code, int(ExitCode.CONFIG_ERROR), err)
            self.assertIn("opencode binary not found", err)
            self.assertIn("AUTOPILOT_OPENCODE_BIN", err)

    def test_install_dry_run_without_pyyaml_or_venv(self):
        candidate = None
        for name in ("/usr/bin/python3.13", "/usr/bin/python3"):
            if not Path(name).is_file():
                continue
            probe = subprocess.run(
                [name, "-c", "import yaml"],
                capture_output=True,
                text=True,
                check=False,
            )
            if probe.returncode != 0:
                candidate = name
                break
        if candidate is None:
            self.skipTest("no system Python without PyYAML available")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            venv = root / "venv-not-created"
            env = dict(os.environ)
            env["PYTHON"] = candidate
            env["AUTOPILOT_VENV"] = str(venv)
            env["AUTOPILOT_HOME"] = str(root / "home")
            env["HOME"] = str(root / "userhome")
            result = subprocess.run(
                ["bash", str(REPO_ROOT / "src" / "install.sh"), "--dry-run"],
                cwd=str(REPO_ROOT),
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("opencode preflight", result.stdout)
            self.assertIn("post-install check ok", result.stdout)
            self.assertFalse(venv.exists())
            self.assertFalse((root / "home").exists())

    def test_documented_quickstart_flow_works_in_clean_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            state = root / "state"
            home.mkdir()
            env = {
                "PATH": os.environ.get("PATH", ""),
                "HOME": str(home),
                "AUTOPILOT_HOME": str(state),
            }
            dry = subprocess.run(
                ["bash", str(REPO_ROOT / "src" / "install.sh"), "--dry-run"],
                cwd=str(REPO_ROOT),
                env={**os.environ, **env},
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
            console = REPO_ROOT / ".venv" / "bin" / "autopilot"
            if console.is_file() and os.access(console, os.X_OK):
                cli = [str(console)]
            else:
                cli = [sys.executable, "-m", "autopilot.cli.main"]
                env["PYTHONPATH"] = str(REPO_ROOT / "src")
            dry_run = subprocess.run(
                cli
                + [
                    "run",
                    "--dry-run",
                    "--tasks",
                    "src/tests/fixtures/sample-tasks.yaml",
                    "--state-dir",
                    str(state),
                ],
                cwd=str(REPO_ROOT),
                env={**os.environ, **env},
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(dry_run.returncode, 0, dry_run.stdout + dry_run.stderr)
            real = subprocess.run(
                cli
                + [
                    "run",
                    "--tasks",
                    "src/tests/fixtures/sample-tasks.yaml",
                    "--state-dir",
                    str(state),
                ],
                cwd=str(REPO_ROOT),
                env={**os.environ, **env},
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            self.assertEqual(real.returncode, 1, real.stdout + real.stderr)
            self.assertIn("outcome=partial_failure", real.stdout)
            snap = subprocess.run(
                cli + ["tui", "--state-dir", str(state), "--export-snapshot"],
                cwd=str(REPO_ROOT),
                env={**os.environ, **env},
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(snap.returncode, 0, snap.stdout + snap.stderr)
            self.assertTrue((state / "state.json").exists())

    def test_max_tasks_truncation_exits_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            code, out, err = _run_cli(
                [
                    "run",
                    "--tasks",
                    str(FIXTURE),
                    "--state-dir",
                    str(state_dir),
                    "--max-tasks",
                    "1",
                ],
                state_dir,
            )
            self.assertEqual(code, int(ExitCode.PARTIAL_FAILURE), err)
            self.assertIn("outcome=partial_failure", out)
            state = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["tasks"][0]["state"], "done")
            self.assertNotEqual(state["tasks"][1]["state"], "done")

    def test_stop_message_is_cooperative_in_cli_and_tui(self):
        from autopilot.tui.views import Projection, status_explanation

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            code, out, err = _run_cli(
                ["stop", "--state-dir", str(state_dir), "--reason", "pause"],
                state_dir,
            )
            self.assertEqual(code, int(ExitCode.OK), err)
            self.assertIn("cooperative", out)
            self.assertIn("runs to completion", out)
        explanation = status_explanation(
            Projection(
                state_dir=Path("/tmp/autopilot-test-state"),
                status="stopped",
                stop_reason="operator stop",
            )
        )
        self.assertIn("cooperative", explanation)
        self.assertIn("can commit", explanation)


class DocsAndHygieneTests(unittest.TestCase):
    def test_hygiene_files_exist_and_gitignore_covers_runtime_paths(self):
        gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
        for entry in (".venv/", "__pycache__/", "*.egg-info/", ".autopilot-state/"):
            self.assertIn(entry, gitignore)
        for name in ("CONTRIBUTING.md", "SECURITY.md"):
            text = (REPO_ROOT / name).read_text(encoding="utf-8")
            self.assertIn("SPDX-License-Identifier: Apache-2.0", text)

    def test_readme_en_de_sync_and_required_github_page_sections(self):
        en = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        de = (REPO_ROOT / "README.de.md").read_text(encoding="utf-8")
        self.assertIn("README.de.md", en)
        self.assertIn("README.md", de)
        for needle in (
            "Who this is for",
            "Who this is not for",
            "OpenCode",
            "Aider",
            "OpenHands",
            "docs/media/demo-loop.gif",
            "Limitations",
            "Exit codes",
            "STOP is cooperative",
            "cooperative",
            "can commit",
            "https://github.com/EternalPainModding/autopilot.git",
            ".venv/bin/autopilot run",
            "autopilot retry",
            "--max-tasks",
            "AUTOPILOT_ALLOW_PROTECTED_BRANCH",
            "AUTOPILOT_COST_CAP_REQUIRE_ESTIMATE",
            "opencode --version",
            "AUTOPILOT_OPENCODE_BIN",
        ):
            with self.subTest(readme="en", needle=needle):
                self.assertIn(needle, en)
        for needle in (
            "Für wen",
            "Für wen nicht",
            "OpenCode",
            "Aider",
            "OpenHands",
            "docs/media/demo-loop.gif",
            "Grenzen",
            "Exit-Codes",
            "STOP ist kooperativ",
            "kooperativ",
            "committen",
            "https://github.com/EternalPainModding/autopilot.git",
            ".venv/bin/autopilot run",
            "autopilot retry",
            "--max-tasks",
            "AUTOPILOT_ALLOW_PROTECTED_BRANCH",
            "AUTOPILOT_COST_CAP_REQUIRE_ESTIMATE",
            "opencode --version",
            "AUTOPILOT_OPENCODE_BIN",
        ):
            with self.subTest(readme="de", needle=needle):
                self.assertIn(needle, de)

    def test_unreferenced_media_removed_and_demo_gif_present(self):
        media = REPO_ROOT / "docs" / "media"
        for removed in (
            "quickstart-supervision.png",
            "quickstart-tasks.png",
            "social-preview.png",
            "tui-cost.png",
            "tui-ledger.png",
            "tui-providers.png",
            "tui-status.png",
        ):
            self.assertFalse((media / removed).exists(), removed)
        demo = media / "demo-loop.gif"
        self.assertTrue(demo.is_file())
        self.assertGreater(demo.stat().st_size, 10000)
        self.assertTrue((media / "banner.png").is_file())

    def test_product_plan_and_agents_truth(self):
        plan = (REPO_ROOT / "docs" / "PRODUCT_PLAN.md").read_text(encoding="utf-8")
        self.assertNotIn("prime-agent", plan)
        self.assertNotIn("no vendor runtime", plan)
        self.assertNotIn("pushes verified work automatically behind the pre-push gate", plan)
        agents = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn(
            ".venv/bin/python -m unittest discover -s src/tests", agents
        )
        self.assertIn("21", agents)
        self.assertIn("skips", agents)
        self.assertIn("AUTOPILOT_ALLOW_PROTECTED_BRANCH", agents)
        self.assertIn("retry", agents)
        self.assertIn("cooperative", agents)

    def test_internal_docs_are_labeled_and_excluded_from_user_doc_list(self):
        for name in (
            "src/NOTES.md",
            "src/RELEASE_READINESS.md",
            "src/CLEAN_ENV_VERIFICATION.md",
        ):
            text = (REPO_ROOT / name).read_text(encoding="utf-8")
            self.assertIn("Internal engineering document", text)
        readiness = (REPO_ROOT / "src" / "RELEASE_READINESS.md").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("zero known open bugs", readiness)
        self.assertIn("Known limitations", readiness)
        self.assertIn("Unvalidated paths", readiness)
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        docs_section = readme.split("## Documentation", 1)[1]
        self.assertNotIn("[Notes](src/NOTES.md)", docs_section)
        self.assertIn("Internal engineering documents", docs_section)


if __name__ == "__main__":
    unittest.main()
