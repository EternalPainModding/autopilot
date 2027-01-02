# SPDX-License-Identifier: Apache-2.0
"""R23 bughunt: commit attribution must not absorb pre-existing user work.

Plan section: 4 (commit/push policy: commit only task-owned paths) and 11
(tests). The runner snapshots the workspace before the harness runs, then
commits with ``git commit --only`` over task-owned paths. A pre-existing
untracked or dirty file that is only *staged* during the task (for example
because a harness runs ``git add -A``) used to look task-produced because the
snapshot fingerprint included the porcelain status, so it could be committed
into the task commit alongside real task work.
"""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from autopilot.core.models import Task
from autopilot.supervisor.commit import commit_verified_work, pre_task_snapshot


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout


def _workspace(tmp: str) -> Path:
    repo = Path(tmp) / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    (repo / "app.py").write_text("print('app')\n", encoding="utf-8")
    (repo / "tracked.txt").write_text("v1\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    _git(repo, "checkout", "-q", "-b", "feat/task")
    return repo


def _commit(repo: Path, pre_snapshot: dict, task: Task) -> tuple[object, list[str], str]:
    from autopilot.supervisor.commit import commit_verified_work as commit

    result = commit(
        task,
        repo,
        base_head=_git(repo, "rev-parse", "HEAD").strip(),
        pre_snapshot=pre_snapshot,
        state_dir=Path(tempfile.gettempdir()),
    )
    tree = [
        part
        for part in _git(repo, "ls-tree", "-r", "--name-only", "-z", "HEAD").split("\0")
        if part
    ]
    return result, tree, _git(repo, "status", "--porcelain")


class CommitOwnershipR23Tests(unittest.TestCase):
    def test_pre_existing_untracked_staged_during_task_not_committed(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = _workspace(tmp)
            (repo / "user_scratch.txt").write_text(
                "user pre-existing work\n", encoding="utf-8"
            )
            snapshot = pre_task_snapshot(repo)
            # Harness stages everything (git add -A) and adds its own edit.
            (repo / "app.py").write_text("print('app')\n# agent change\n", encoding="utf-8")
            _git(repo, "add", "-A")
            result, tree, status = _commit(
                repo,
                snapshot,
                Task(
                    id="t1",
                    title="do work",
                    repo=".",
                    prompt="x",
                    commit_required=True,
                    verify=False,
                    branch="feat/task",
                ),
            )
            self.assertTrue(result.created)
            self.assertIn("app.py", tree)
            self.assertNotIn("user_scratch.txt", tree)
            # The user's staged work is left staged, not committed.
            self.assertIn("A  user_scratch.txt", status)
            self.assertIn(
                "user_scratch.txt",
                _git(repo, "diff", "--cached", "--name-only").split(),
            )

    def test_pre_existing_tracked_edit_staged_during_task_not_committed(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = _workspace(tmp)
            (repo / "tracked.txt").write_text(
                "user pre-existing tracked edit\n", encoding="utf-8"
            )
            snapshot = pre_task_snapshot(repo)
            (repo / "app.py").write_text("print('app')\n# agent change\n", encoding="utf-8")
            _git(repo, "add", "-A")
            result, tree, _ = _commit(
                repo,
                snapshot,
                Task(
                    id="t1",
                    title="do work",
                    repo=".",
                    prompt="x",
                    commit_required=True,
                    verify=False,
                    branch="feat/task",
                ),
            )
            self.assertTrue(result.created)
            self.assertIn("app.py", tree)
            self.assertEqual(_git(repo, "show", "HEAD:tracked.txt").strip(), "v1")
            self.assertIn("M  tracked.txt", _git(repo, "status", "--porcelain"))

    def test_task_created_staged_file_is_committed(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = _workspace(tmp)
            snapshot = pre_task_snapshot(repo)
            (repo / "agent_new.py").write_text("# agent\n", encoding="utf-8")
            _git(repo, "add", "-A")
            result, tree, _ = _commit(
                repo,
                snapshot,
                Task(
                    id="t1",
                    title="do work",
                    repo=".",
                    prompt="x",
                    commit_required=True,
                    verify=False,
                    branch="feat/task",
                ),
            )
            self.assertTrue(result.created)
            self.assertIn("agent_new.py", tree)

    def test_pre_existing_untracked_modified_by_task_is_committed(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = _workspace(tmp)
            (repo / "user_scratch.txt").write_text(
                "user pre-existing work\n", encoding="utf-8"
            )
            snapshot = pre_task_snapshot(repo)
            (repo / "user_scratch.txt").write_text(
                "user pre-existing work\nagent appended\n", encoding="utf-8"
            )
            _git(repo, "add", "-A")
            result, tree, _ = _commit(
                repo,
                snapshot,
                Task(
                    id="t1",
                    title="do work",
                    repo=".",
                    prompt="x",
                    commit_required=True,
                    verify=False,
                    branch="feat/task",
                ),
            )
            self.assertTrue(result.created)
            self.assertIn("user_scratch.txt", tree)

    def test_staging_only_pre_existing_file_creates_no_task_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = _workspace(tmp)
            (repo / "user_scratch.txt").write_text(
                "user pre-existing work\n", encoding="utf-8"
            )
            snapshot = pre_task_snapshot(repo)
            _git(repo, "add", "-A")
            result, tree, status = _commit(
                repo,
                snapshot,
                Task(
                    id="t1",
                    title="do work",
                    repo=".",
                    prompt="x",
                    commit_required=True,
                    verify=False,
                    branch="feat/task",
                ),
            )
            self.assertFalse(result.created)
            self.assertEqual(result.reason, "no_task_changes_to_commit")
            self.assertNotIn("user_scratch.txt", tree)
            self.assertIn("A  user_scratch.txt", status)

    def test_simultaneous_newline_ghosts(self):
        # Two index entries with newlines must be told apart: the pre-existing
        # staged-then-deleted entry survives (it is not the task's ghost) while
        # the path the task staged and deleted is reset from the index. The
        # index marker holds several paths, at least one with a newline, so a
        # newline-joined marker would split both ghosts into fragments and
        # reset the pre-existing one.
        with tempfile.TemporaryDirectory() as tmp:
            repo = _workspace(tmp)
            pre_ghost = "line\nname.txt"
            task_ghost = "task\nother.txt"
            real = "task\nreal.py"
            (repo / pre_ghost).write_text("pre-existing staged ghost\n", encoding="utf-8")
            _git(repo, "add", "-A")
            snapshot = pre_task_snapshot(repo)
            # The task deletes the pre-existing staged file's worktree copy but
            # leaves its index entry, stages/deletes its own ghost (an index
            # entry that was not in the pre-task index), and creates a real
            # file. The pre-existing ghost is untouched by the task besides
            # that absolute deletion, so it must stay in the index and not be
            # treated as the task's ghost. The index marker holds several
            # paths, at least one with a newline, so a newline-joined marker
            # would split both ghosts into fragments and reset the
            # pre-existing one.
            (repo / pre_ghost).unlink()
            # The task stages and deletes its own ghost (an index entry that was
            # not in the pre-task index) and creates a real file, leaving the
            # pre-existing ghost's index entry alone.
            (repo / task_ghost).write_text("task ghost\n", encoding="utf-8")
            _git(repo, "add", task_ghost)
            (repo / task_ghost).unlink()
            (repo / real).write_text("# agent\n", encoding="utf-8")
            _git(repo, "add", real)
            result, tree, _ = _commit(
                repo,
                snapshot,
                Task(
                    id="t1",
                    title="do work",
                    repo=".",
                    prompt="x",
                    commit_required=True,
                    verify=False,
                    branch="feat/task",
                ),
            )
            self.assertTrue(result.created, result.reason)
            self.assertIn(real, tree)
            self.assertNotIn(pre_ghost, tree)
            self.assertNotIn(task_ghost, tree)
            # The pre-existing ghost stays in the index and the staged diff;
            # the task-introduced ghost is reset.
            index_paths = _git(repo, "ls-files", "-z").split("\0")
            self.assertIn(pre_ghost, index_paths)
            self.assertNotIn(task_ghost, index_paths)
            self.assertIn(
                pre_ghost,
                _git(repo, "diff", "--cached", "--name-only", "-z").split("\0"),
            )

    def test_newline_in_pre_existing_index_path_is_not_reset(self):
        # A pre-existing staged-then-deleted index entry whose name contains a
        # newline must stay in the index (it is not committable and is not the
        # task's ghost). The old index marker joined paths with newlines and
        # split it back, so the path looked task-introduced and was reset.
        with tempfile.TemporaryDirectory() as tmp:
            repo = _workspace(tmp)
            ghost = "line\nname.txt"
            (repo / ghost).write_text("pre-existing staged ghost\n", encoding="utf-8")
            _git(repo, "add", "-A")
            snapshot = pre_task_snapshot(repo)
            # The task deletes the pre-existing staged file from the worktree,
            # then stages its own normal new file (subset staging so the ghost
            # stays in the index).
            (repo / ghost).unlink()
            (repo / "agent_new.py").write_text("# agent\n", encoding="utf-8")
            _git(repo, "add", "agent_new.py")
            result, tree, _ = _commit(
                repo,
                snapshot,
                Task(
                    id="t1",
                    title="do work",
                    repo=".",
                    prompt="x",
                    commit_required=True,
                    verify=False,
                    branch="feat/task",
                ),
            )
            self.assertTrue(result.created)
            self.assertIn("agent_new.py", tree)
            # The pre-existing index ghost is preserved, not reset by the task.
            self.assertIn(ghost, _git(repo, "ls-files", "-z").split("\0"))
            self.assertIn(ghost, _git(repo, "diff", "--cached", "--name-only", "-z").split("\0"))
            # The commit contains only the task file, not the ghost's ghost
            # status or the deleted pre-existing path.
            self.assertNotIn(ghost, tree)


if __name__ == "__main__":
    unittest.main()