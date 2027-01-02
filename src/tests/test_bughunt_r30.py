# SPDX-License-Identifier: Apache-2.0
"""R30 bughunt: redaction completeness, cost/usage parsing, alert backfill,
rebuild retry state, commit attribution, and registry null inheritance.

Plan section: 7 (alerting dedupe) and 11 (tests). Fixes verified against
reproductions before landing:
- multi-line PEM blocks leaked through per-line redaction and cost could be
  reset by a later text line; deep usage JSON crashed polling; npm/Telegram/
  Slack/PGP patterns were missing; porcelain quoted exotic paths.
- ledger alert backfill replayed old incidents because window pruning used an
  absolute difference against the replayed event timestamp and there was no
  permanent alerted-key record.
- rebuild kept last_error after an operator retry when the reason was not the
  literal "retry", so a ready task reported as stalled.
- commit --only consumed a pre-existing staged index entry when the worktree
  copy was deleted, silently dropping the staged blob.
- task-level null in a registry YAML silently replaced defaults (fail-open on
  verify, retries disabled, commits disabled).
"""

from __future__ import annotations

import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from autopilot.core.ledger import Ledger
from autopilot.core.models import Task
from autopilot.core.registry import parse_registry_mapping
from autopilot.core.state import rebuild_state_from_ledger, stall_status
from autopilot.harness.adapter import HarnessStatus
from autopilot.harness.opencode import RealOpenCodeHarness
from autopilot.harness.redact import redact_text
from autopilot.providers.registry import ProviderRegistry
from autopilot.supervision.alerts import emit_alerts_from_ledger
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


class _FakeResult:
    """Captured result values, so the temp dir can be cleaned up early."""

    __slots__ = ("completed", "cost_usd", "summary")

    def __init__(
        self, *, completed: bool, cost_usd: float | None, summary: str
    ) -> None:
        self.completed = completed
        self.cost_usd = cost_usd
        self.summary = summary


def _run_fake(source: str, timeout: float = 5.0) -> _FakeResult:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        workspace = root / "workspace"
        workspace.mkdir()
        binary = root / "fake-opencode"
        binary.write_text(
            "#!/usr/bin/env python3\n" + source, encoding="utf-8"
        )
        binary.chmod(0o755)
        harness = RealOpenCodeHarness(binary=str(binary))
        harness.start(Task(id="t1"), workspace)
        deadline = time.monotonic() + timeout
        while harness.status() is HarnessStatus.RUNNING and time.monotonic() < deadline:
            harness.poll_events()
            time.sleep(0.01)
        harness.poll_events()
        final = harness.result()
        return _FakeResult(
            completed=final.completed,
            cost_usd=harness.cost(),
            summary=final.summary,
        )


class HarnessRedactionR30Tests(unittest.TestCase):
    def test_bughunt_r30_multiline_private_key_not_leaked(self):
        result = _run_fake(
            "print('-----BEGIN RSA PRIVATE KEY-----')\n"
            "print('SECRETBODYLINE1')\n"
            "print('SECRETBODYLINE2')\n"
            "print('-----END RSA PRIVATE KEY-----')\n"
            "print('done')\n"
        )
        summary = result.summary
        self.assertNotIn("SECRETBODYLINE1", summary)
        self.assertNotIn("SECRETBODYLINE2", summary)
        self.assertNotIn("BEGIN RSA PRIVATE KEY", summary)

    def test_bughunt_r30_redaction_covers_npm_telegram_slack_and_pgp(self):
        cases = {
            "sk_live_51H8abcDEF01234567890": "51H8abcDEF01234567890",
            "_authToken=abc123def456ghi": "abc123def456ghi",
            "123456789:AAHfakefakefakefakefakefake": (
                "AAHfakefakefakefakefakefake"
            ),
            "https://hooks.slack.com/services/T00000000/B00000000/"
            "XXXXXXXXXXXXXXXXXXXXXXXX": "XXXXXXXXXXXXXXXXXXXXXXXX",
            "-----BEGIN PGP PRIVATE KEY BLOCK-----\nsecret\n"
            "-----END PGP PRIVATE KEY BLOCK-----": "secret",
        }
        for text, secret in cases.items():
            with self.subTest(text=text[:32]):
                self.assertNotIn(secret, redact_text(text))

    def test_bughunt_r30_cost_never_reset_by_later_text(self):
        result = _run_fake(
            "import json\n"
            'print(json.dumps({"cost_usd": 5.0, "total_tokens": 100}))\n'
            "print('agent finished: cost: 0')\n"
        )
        self.assertAlmostEqual(result.cost_usd, 5.0)

    def test_bughunt_r30_deep_usage_json_does_not_crash_polling(self):
        # 1500-deep nesting overflowed the recursion limit in the usage
        # walker while the run still completed; polling must contain it.
        result = _run_fake(
            "print('[' * 1500 + '0' + ']' * 1500)\nprint('done')\n"
        )
        self.assertTrue(result.completed)

    def test_bughunt_r30_changed_files_preserve_special_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            _git(repo, "init", "-q")
            _git(repo, "config", "user.email", "a@b.c")
            _git(repo, "config", "user.name", "t")
            (repo / "old.txt").write_text("x", encoding="utf-8")
            _git(repo, "add", "-A")
            _git(repo, "commit", "-qm", "init")
            (repo / "caf\u00e9.txt").write_text("u", encoding="utf-8")
            (repo / 'quote"back\\slash.txt').write_text("q", encoding="utf-8")
            (repo / "space name.txt").write_text("s", encoding="utf-8")
            _git(repo, "add", "-A")
            _git(repo, "mv", "old.txt", "new name.txt")
            harness = RealOpenCodeHarness(binary="false")
            changed = harness._git_changed_files(repo)
            self.assertIn("new name.txt", changed)
            self.assertIn("caf\u00e9.txt", changed)
            self.assertIn('quote"back\\slash.txt', changed)
            self.assertIn("space name.txt", changed)
            self.assertNotIn("old.txt", changed)


class AlertsBackfillR30Tests(unittest.TestCase):
    def test_bughunt_r30_backfill_does_not_redeliver_old_incidents(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            ledger = Ledger(state_dir / "ledger.jsonl")
            base = datetime(2026, 1, 1, tzinfo=timezone.utc)
            for index in range(5):
                ledger.append(
                    "cost_stop",
                    task_id=f"t{index}",
                    amount_usd=1.0,
                    ts=(base + timedelta(minutes=5 * index)).isoformat(),
                )
            first = emit_alerts_from_ledger(state_dir)
            self.assertEqual(len(first), 5)
            ledger.append(
                "cost_stop",
                task_id="t5",
                amount_usd=2.0,
                ts=(base + timedelta(minutes=30)).isoformat(),
            )
            second = emit_alerts_from_ledger(state_dir)
            delivered = [item for item in second if item.delivered]
            self.assertEqual(len(delivered), 1)
            self.assertEqual(
                delivered[0].ts, (base + timedelta(minutes=30)).isoformat()
            )
            self.assertEqual(second[0].deduped, True)


class RebuildRetryR30Tests(unittest.TestCase):
    def _events(self, *, retry: bool) -> list[dict]:
        events = [
            {"kind": "start", "task_id": "t1", "attempt": 1},
            {
                "kind": "task_transition",
                "task_id": "t1",
                "old": "running",
                "new": "failed",
                "reason": "stall: deadlock detector",
            },
        ]
        if retry:
            events.extend(
                [
                    {
                        "kind": "task_transition",
                        "task_id": "t1",
                        "old": "failed",
                        "new": "ready",
                        "reason": "operator retry",
                    },
                    {
                        "kind": "retry_blocked",
                        "task_id": "t1",
                        "old_state": "failed",
                        "new_state": "ready",
                        "reason": "operator retry",
                    },
                ]
            )
        return events

    def test_bughunt_r30_rebuild_clears_last_error_after_operator_retry(self):
        state = rebuild_state_from_ledger(self._events(retry=True))
        entry = next(
            item for item in state["tasks"] if item["id"] == "t1"
        )
        self.assertEqual(entry["state"], "ready")
        self.assertIsNone(entry["last_error"])
        self.assertFalse(stall_status(state)["detected"])

    def test_bughunt_r30_rebuild_keeps_last_error_for_unresolved_failure(self):
        state = rebuild_state_from_ledger(self._events(retry=False))
        entry = next(
            item for item in state["tasks"] if item["id"] == "t1"
        )
        self.assertEqual(entry["state"], "failed")
        self.assertEqual(entry["last_error"], "stall: deadlock detector")
        self.assertTrue(stall_status(state)["detected"])


class RegistryNullInheritanceR30Tests(unittest.TestCase):
    def test_bughunt_r30_task_null_values_inherit_defaults(self):
        registry = parse_registry_mapping(
            {
                "version": 2,
                "defaults": {
                    "retries": 3,
                    "commit_required": True,
                    "verify": False,
                    "stall_policy": "checkpoint",
                    "lease_seconds": 600,
                },
                "tasks": [
                    {
                        "id": "t1",
                        "prompt": "do it",
                        "retries": None,
                        "commit_required": None,
                        "verify": None,
                        "stall_policy": None,
                        "lease_seconds": None,
                    }
                ],
            }
        )
        task = registry.get("t1")
        self.assertEqual(task.retries, 3)
        self.assertTrue(task.commit_required)
        self.assertFalse(task.verify)
        self.assertEqual(task.stall_policy, "checkpoint")
        self.assertEqual(task.lease_seconds, 600.0)

    def test_bughunt_r30_explicit_zero_and_false_still_win(self):
        registry = parse_registry_mapping(
            {
                "version": 2,
                "defaults": {
                    "retries": 3,
                    "commit_required": True,
                    "verify": False,
                },
                "tasks": [
                    {
                        "id": "t1",
                        "prompt": "do it",
                        "retries": 0,
                        "commit_required": False,
                        "verify": True,
                    }
                ],
            }
        )
        task = registry.get("t1")
        self.assertEqual(task.retries, 0)
        self.assertFalse(task.commit_required)
        self.assertTrue(task.verify)


class CommitAttributionR30Tests(unittest.TestCase):
    def _repo(self, tmp: str) -> Path:
        repo = Path(tmp) / "repo"
        repo.mkdir()
        _git(repo, "init", "-q")
        _git(repo, "config", "user.email", "test@example.invalid")
        _git(repo, "config", "user.name", "Test")
        (repo / "base.txt").write_text("base\n", encoding="utf-8")
        (repo / "f.txt").write_text("f ORIGINAL\n", encoding="utf-8")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "base")
        _git(repo, "checkout", "-q", "-b", "feat/r30")
        return repo

    def _commit(self, repo: Path, snapshot: dict, task: Task):
        result = commit_verified_work(
            task,
            repo,
            base_head=_git(repo, "rev-parse", "HEAD").strip(),
            pre_snapshot=snapshot,
            state_dir=Path(tempfile.gettempdir()),
        )
        tree = _git(repo, "ls-tree", "-r", "--name-only", "HEAD").split()
        return result, tree

    def test_bughunt_r30_commit_preserves_pre_existing_staged_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp)
            (repo / "f.txt").write_text(
                "USER PREEXISTING STAGED MOD\n", encoding="utf-8"
            )
            _git(repo, "add", "f.txt")
            snapshot = pre_task_snapshot(repo)
            # Task edits g.txt and deletes f.txt in the worktree only; the
            # pre-existing staged entry for f.txt must not be consumed.
            (repo / "g.txt").write_text("agent change\n", encoding="utf-8")
            _git(repo, "add", "g.txt")
            (repo / "f.txt").unlink()
            result, tree = self._commit(
                repo,
                snapshot,
                Task(
                    id="t1",
                    title="do work",
                    repo=".",
                    prompt="x",
                    commit_required=True,
                    verify=False,
                    branch="feat/r30",
                ),
            )
            self.assertTrue(result.created, result.reason)
            self.assertIn("g.txt", tree)
            # The deletion is not committed and the staged blob survives in
            # the index instead of being overwritten by the deletion.
            self.assertIn("f.txt", tree)
            self.assertEqual(
                _git(repo, "show", ":f.txt").strip(),
                "USER PREEXISTING STAGED MOD",
            )

    def test_bughunt_r30_commit_still_commits_clean_deletion(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp)
            (repo / "clean.txt").write_text("clean\n", encoding="utf-8")
            _git(repo, "add", "clean.txt")
            _git(repo, "commit", "-qm", "clean add")
            snapshot = pre_task_snapshot(repo)
            (repo / "clean.txt").unlink()
            (repo / "g.txt").write_text("agent change\n", encoding="utf-8")
            _git(repo, "add", "g.txt")
            result, tree = self._commit(
                repo,
                snapshot,
                Task(
                    id="t1",
                    title="do work",
                    repo=".",
                    prompt="x",
                    commit_required=True,
                    verify=False,
                    branch="feat/r30",
                ),
            )
            self.assertTrue(result.created, result.reason)
            self.assertNotIn("clean.txt", tree)
            self.assertIn("g.txt", tree)

    def test_bughunt_r30_commit_stages_intentional_deletion(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._repo(tmp)
            (repo / "f.txt").write_text(
                "USER PREEXISTING STAGED MOD\n", encoding="utf-8"
            )
            _git(repo, "add", "f.txt")
            snapshot = pre_task_snapshot(repo)
            # The task itself stages the removal, so it owns the deletion and
            # the commit must record it instead of excluding the path.
            (repo / "f.txt").unlink()
            (repo / "g.txt").write_text("agent change\n", encoding="utf-8")
            _git(repo, "add", "-A")
            result, tree = self._commit(
                repo,
                snapshot,
                Task(
                    id="t1",
                    title="do work",
                    repo=".",
                    prompt="x",
                    commit_required=True,
                    verify=False,
                    branch="feat/r30",
                ),
            )
            self.assertTrue(result.created, result.reason)
            self.assertNotIn("f.txt", tree)
            self.assertIn("g.txt", tree)


class ProviderMaskingR30Tests(unittest.TestCase):
    def test_bughunt_r30_env_resolved_provider_name_not_persisted(self):
        registry = ProviderRegistry.from_config(
            {
                "providers": [
                    {
                        "name": "{env:PROV}",
                        "base_url": "https://example.test",
                        "api_key_env": "K",
                    }
                ]
            },
            env={"PROV": "TOPSECRET_PROV", "K": "k"},
        )
        public = registry.all()[0].to_public_dict()
        self.assertEqual(public["name"], "{env:PROV}")
        self.assertEqual(registry.names(), ["TOPSECRET_PROV"])
        # The resolved provider is still reachable internally.
        self.assertIsNotNone(registry.get("TOPSECRET_PROV"))

    def test_bughunt_r30_mapping_form_key_placeholders_not_persisted(self):
        registry = ProviderRegistry.from_config(
            {
                "providers": {
                    "{env:PROVIDER}": {
                        "base_url": "{env:BASE}",
                        "compatibility_notes": "{env:NOTES}",
                        "api_key_env": "K",
                        "capabilities": ["{env:CAP}"],
                    }
                }
            },
            env={
                "PROVIDER": "dyn-prov",
                "BASE": "https://api.test/v1",
                "NOTES": "SECRET_NOTE",
                "CAP": "smoke",
                "K": "k",
            },
        )
        public = registry.all()[0].to_public_dict()
        self.assertEqual(public["name"], "{env:PROVIDER}")
        self.assertEqual(public["base_url"], "{env:BASE}")
        self.assertEqual(public["compatibility_notes"], "{env:NOTES}")
        # The resolved provider is reachable internally.
        self.assertEqual(registry.names(), ["dyn-prov"])
        self.assertEqual(registry.get("dyn-prov").base_url, "https://api.test/v1")