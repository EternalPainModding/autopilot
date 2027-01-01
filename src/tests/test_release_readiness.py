# SPDX-License-Identifier: Apache-2.0
"""Release-readiness tests: docs, changelog, lockfile, gate, provenance.

Plan section: 11 (same gates locally/CI, guard tests), 13 (license &
provenance), 15 (Definition of Done), and WS-5/WS-9/WS-11 (lockfile, docs,
release-readiness verdict and private v0.2 tag).
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = str(Path(__file__).resolve().parents[1])
if not sys.path or sys.path[0] != _SRC:
    sys.path.insert(0, _SRC)

from autopilot import __version__
from autopilot.cli.check import STEP_NAMES
from autopilot.cli.lockfile import (
    LockfileError,
    canonical_name,
    load_direct_dependencies,
    parse_lock_text,
    verify_lockfile,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
BANNED = [
    re.compile(r"/home/"),
    re.compile(r"/Users/"),
    re.compile(r"~/.local"),
    re.compile(r"\bhermes\b", re.IGNORECASE),
    re.compile(r"\bnvidia\b", re.IGNORECASE),
    re.compile(r"anomaly\s+studio", re.IGNORECASE),  # legacy brand guard
    re.compile(r"\bopenrouter\b", re.IGNORECASE),
    re.compile(r"\bsk-[A-Za-z0-9]{8,}"),
]


class ProductDocsTests(unittest.TestCase):
    def test_product_docs_exist_and_have_spdx_headers(self):
        paths = [
            REPO_ROOT / "README.md",
            REPO_ROOT / "docs" / "PRODUCT_QUICKSTART.md",
            REPO_ROOT / "docs" / "PRODUCT_OPERATIONS.md",
            REPO_ROOT / "docs" / "PRODUCT_PLAN.md",
            REPO_ROOT / "docs" / "PRODUCT_ROADMAP.md",
            REPO_ROOT / "src" / "CHANGELOG.md",
            REPO_ROOT / "src" / "RELEASE_READINESS.md",
            REPO_ROOT / "src" / "CLEAN_ENV_VERIFICATION.md",
            REPO_ROOT / "src" / "THIRD_PARTY_NOTICES.md",
            REPO_ROOT / "src" / "NOTES.md",
            REPO_ROOT / "src" / "requirements.lock",
        ]
        for path in paths:
            with self.subTest(path=str(path)):
                self.assertTrue(path.is_file(), f"missing {path}")
                text = path.read_text(encoding="utf-8")
                self.assertIn("SPDX-License-Identifier: Apache-2.0", text)

    def test_product_docs_cover_required_operating_surfaces(self):
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        for needle in (
            "src/install.sh",
            "autopilot tui",
            "AUTOPILOT_HOME",
            "docs/PRODUCT_PLAN.md",
            "docs/PRODUCT_ROADMAP.md",
            "docs/PRODUCT_OPERATIONS.md",
            "docs/PRODUCT_QUICKSTART.md",
            "src/NOTES.md",
            "src/CHANGELOG.md",
            "docs/media/",
        ):
            self.assertIn(needle, readme)
        quickstart = (
            REPO_ROOT / "docs" / "PRODUCT_QUICKSTART.md"
        ).read_text(encoding="utf-8")
        for needle in (
            "tasks.yaml",
            "verify_commands",
            "stop_after",
            "tui",
            "autopilot run",
            "src/install.sh",
            "AUTOPILOT_PROVIDERS_CONFIG",
            "AUTOPILOT_MODEL_PROFILES",
            "<your-repo>",
            "env-only",
            "bin/autopilot-check",
            "systemd",
        ):
            self.assertIn(needle, quickstart)
        operations = (
            REPO_ROOT / "docs" / "PRODUCT_OPERATIONS.md"
        ).read_text(encoding="utf-8")
        for needle in (
            "--check",
            "--fix",
            "--loop",
            "systemd",
            "cron",
            "Recovery runbook",
            "Alerting",
            "Backup, upgrade, and uninstall",
            "autopilot-watchdog.sh",
            "autopilot run",
            "autopilot tui",
            "AUTOPILOT_HOME",
            "bin/autopilot-check",
        ):
            self.assertIn(needle, operations)

    def test_product_docs_and_new_surface_have_no_banned_patterns(self):
        paths = [
            REPO_ROOT / "README.md",
            REPO_ROOT / "docs" / "PRODUCT_QUICKSTART.md",
            REPO_ROOT / "docs" / "PRODUCT_OPERATIONS.md",
            REPO_ROOT / "docs" / "PRODUCT_PLAN.md",
            REPO_ROOT / "docs" / "PRODUCT_ROADMAP.md",
            REPO_ROOT / "src" / "CHANGELOG.md",
            REPO_ROOT / "src" / "RELEASE_READINESS.md",
            REPO_ROOT / "src" / "CLEAN_ENV_VERIFICATION.md",
            REPO_ROOT / "src" / "THIRD_PARTY_NOTICES.md",
            REPO_ROOT / "src" / "NOTES.md",
            REPO_ROOT / "src" / "requirements.lock",
            REPO_ROOT / "src" / "autopilot" / "cli" / "lockfile.py",
        ]
        for path in paths:
            text = path.read_text(encoding="utf-8")
            for pattern in BANNED:
                with self.subTest(path=str(path), pattern=pattern.pattern):
                    self.assertIsNone(pattern.search(text))


class ReleaseMetadataTests(unittest.TestCase):
    def test_version_and_changelog_finalized_for_v02(self):
        self.assertEqual(__version__, "0.2.0")
        pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('version = "0.2.0"', pyproject)
        self.assertIn('readme = "README.md"', pyproject)
        changelog = (REPO_ROOT / "src" / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn("## [0.2.0]", changelog)
        self.assertIn("v0.2", changelog)
        self.assertNotIn("NOT cut", changelog)

    def test_release_readiness_checks_every_dod_item_and_release_status(self):
        text = (REPO_ROOT / "src" / "RELEASE_READINESS.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("v0.2", text)
        self.assertIn("private repository", text)
        self.assertNotIn("NOT cut", text)
        self.assertGreaterEqual(text.count("- [x]"), 10)
        self.assertIn("- [ ]", text)  # independent second-user validation open
        for topic in (
            "WS-5",
            "WS-7",
            "WS-9",
            "WS-11",
            "WS-12",
            "WS-14",
            "Clean-environment",
            "Definition of Done",
            "supervision-config",
        ):
            self.assertIn(topic, text)
        # Every DoD item has an explicit Evidence pointer.
        dod = text.split("## Definition of Done (plan section 15)", 1)[1]
        dod = dod.split("## Fresh-machine runbook", 1)[0]
        self.assertEqual(dod.count("- [x]"), 11)
        self.assertEqual(dod.count("- [ ]"), 1)
        self.assertGreaterEqual(dod.count("Evidence:"), 12)
        self.assertIn("ONLY human-required open DoD item", dod)
        # The one human-required item has an exact fresh-machine runbook.
        runbook = text.split("## Fresh-machine runbook (second user", 1)[1]
        for needle in (
            "src/install.sh",
            "bin/autopilot-check",
            "PROVIDER_A_KEY",
            "providers.json",
            "model_profiles.json",
            "tasks.yaml",
            "autopilot run",
            "autopilot health",
            "autopilot tui",
            "autopilot-watchdog.sh --check",
            "commit hash",
        ):
            self.assertIn(needle, runbook)

    def test_gate_includes_lockfile_step_and_install_uses_lock(self):
        self.assertIn("lockfile", STEP_NAMES)
        install = (REPO_ROOT / "src" / "install.sh").read_text(encoding="utf-8")
        self.assertIn("--require-hashes", install)
        self.assertIn("requirements.lock", install)
        workflow = (
            REPO_ROOT / ".github" / "workflows" / "ci.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("--require-hashes", workflow)
        self.assertIn("src/requirements.lock", workflow)
        self.assertIn("branches: [main]", workflow)
        self.assertNotIn("experimental", workflow)


class LockfileParserTests(unittest.TestCase):
    def test_parse_multi_hash_and_continuation(self):
        text = (
            "# comment\n"
            "foo==1.2.3 \\\n"
            "    --hash=sha256:" + "a" * 64 + " \\\n"
            "    --hash=sha256:" + "b" * 64 + "\n"
            "bar-baz==2.0\n"
            "    --hash=sha256:" + "c" * 64 + "\n"
        )
        entries = parse_lock_text(text)
        self.assertEqual(entries["foo"].version, "1.2.3")
        self.assertEqual(len(entries["foo"].hashes), 2)
        self.assertEqual(entries["bar-baz"].version, "2.0")
        self.assertEqual(canonical_name("Bar_Baz"), "bar-baz")

    def test_parse_rejects_unpinned_unhashed_and_duplicate(self):
        with self.assertRaises(LockfileError):
            parse_lock_text("foo>=1.0 --hash=sha256:" + "a" * 64 + "\n")
        with self.assertRaises(LockfileError):
            parse_lock_text("foo==1.0\n")
        with self.assertRaises(LockfileError):
            parse_lock_text(
                "foo==1.0 --hash=sha256:" + "a" * 64 + "\n"
                "foo==1.0 --hash=sha256:" + "b" * 64 + "\n"
            )

    def _fixture(self, root: Path, *, lock: str, deps: list[str]) -> None:
        (root / "src").mkdir(parents=True, exist_ok=True)
        (root / "src" / "requirements.lock").write_text(lock, encoding="utf-8")
        deps_toml = ", ".join(json.dumps(item) for item in deps)
        (root / "pyproject.toml").write_text(
            "[project]\n"
            'name = "demo"\n'
            'version = "0.1.0"\n'
            f"dependencies = [{deps_toml}]\n",
            encoding="utf-8",
        )

    def test_verify_lockfile_checks_pins_install_and_closure(self):
        lock = (
            "alpha==1.0.0 --hash=sha256:" + "a" * 64 + "\n"
            "beta==2.0.0 --hash=sha256:" + "b" * 64 + "\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root, lock=lock, deps=["alpha==1.0.0"])
            result = verify_lockfile(
                root,
                installed_versions={"alpha": "1.0.0", "beta": "2.0.0"},
                installed_requires={
                    "alpha": ["beta>=2", "pytest; extra == 'test'"],
                    "beta": [],
                },
            )
            self.assertTrue(result.ok, result.errors)
            self.assertEqual(result.packages, 2)

            bad_install = verify_lockfile(
                root,
                installed_versions={"alpha": "1.0.0", "beta": "1.9.0"},
                installed_requires={"alpha": ["beta"], "beta": []},
            )
            self.assertFalse(bad_install.ok)
            self.assertTrue(any("mismatch" in e for e in bad_install.errors))

            missing_transitive = verify_lockfile(
                root,
                installed_versions={"alpha": "1.0.0", "beta": "2.0.0"},
                installed_requires={"alpha": ["gamma>=1"], "beta": []},
            )
            self.assertFalse(missing_transitive.ok)
            self.assertTrue(any("gamma" in e for e in missing_transitive.errors))

    def test_verify_lockfile_rejects_unpinned_direct_dependency(self):
        lock = "alpha==1.0.0 --hash=sha256:" + "a" * 64 + "\n"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._fixture(root, lock=lock, deps=["alpha>=1.0"])
            result = verify_lockfile(
                root,
                installed_versions={"alpha": "1.0.0"},
                installed_requires={"alpha": []},
            )
            self.assertFalse(result.ok)
            self.assertTrue(any("unpinned direct" in e for e in result.errors))

    def test_repository_lock_matches_pyproject_and_has_hashes(self):
        entries = parse_lock_text(
            (REPO_ROOT / "src" / "requirements.lock").read_text(encoding="utf-8")
        )
        direct = load_direct_dependencies(REPO_ROOT / "pyproject.toml")
        self.assertEqual(
            dict(direct), {"pyyaml": "6.0.4", "textual": "8.2.8"}
        )
        for name, version in direct:
            self.assertEqual(entries[name].version, version)
        for name, entry in entries.items():
            with self.subTest(package=name):
                self.assertTrue(entry.hashes)
                for digest in entry.hashes:
                    self.assertRegex(digest, r"^[0-9a-f]{64}$")
        result = verify_lockfile(
            REPO_ROOT,
            installed_versions={name: entry.version for name, entry in entries.items()},
            installed_requires={name: [] for name in entries},
        )
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(result.packages, 10)


if __name__ == "__main__":
    unittest.main()
