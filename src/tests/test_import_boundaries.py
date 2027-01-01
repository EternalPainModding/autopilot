# SPDX-License-Identifier: Apache-2.0
"""Import-boundary and clean-room contract tests.

Plan section: 5 (Module boundaries: inward-only dependencies), section 3
(clean-room provenance), and section 11 (guard tests).
"""

from __future__ import annotations

import ast
import re
import sys
import unittest
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_ROOT = SRC_ROOT / "autopilot"
STDLIB = set(sys.stdlib_module_names) | {"__future__"}

ALLOWED_CORE_INTERFACES = (
    "autopilot.core.models",
    "autopilot.core.errors",
    "autopilot.core.env",
)
ALLOWED_TUI_CORE = (
    "autopilot.core.state",
    "autopilot.core.ledger",
)


def _module_name(path: Path) -> str:
    rel = path.relative_to(SRC_ROOT).with_suffix("")
    parts = list(rel.parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _imports(path: Path, module: str) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[str] = []
    package_parts = module.split(".")
    if path.name != "__init__.py":
        package_parts = package_parts[:-1]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package_parts[: len(package_parts) - (node.level - 1)]
                target = ".".join(base + ([node.module] if node.module else []))
            else:
                target = node.module or ""
            if target:
                found.append(target)
                for alias in node.names:
                    if alias.name != "*":
                        found.append(f"{target}.{alias.name}")
    return found


def _matches(target: str, prefix: str) -> bool:
    return target == prefix or target.startswith(prefix + ".")


def _allowed(layer: str, target: str) -> bool:
    top = target.split(".")[0]
    if top in STDLIB:
        return True
    if layer == "root":
        return False
    if layer == "core":
        return _matches(target, "autopilot.core")
    if layer == "providers":
        return _matches(target, "autopilot.providers") or any(
            _matches(target, item) for item in ALLOWED_CORE_INTERFACES
        )
    if layer == "harness":
        return _matches(target, "autopilot.harness") or any(
            _matches(target, item) for item in ALLOWED_CORE_INTERFACES
        )
    if layer == "supervision":
        return _matches(target, "autopilot.supervision") or _matches(
            target, "autopilot.core"
        )
    if layer == "tui":
        return (
            _matches(target, "textual")
            or _matches(target, "autopilot.tui")
            or any(_matches(target, item) for item in ALLOWED_TUI_CORE)
        )
    if layer == "supervisor":
        return (
            _matches(target, "autopilot.supervisor")
            or _matches(target, "autopilot.core")
            or _matches(target, "autopilot.providers")
            or _matches(target, "autopilot.harness")
            or _matches(target, "autopilot.supervision")
        )
    if layer == "cli":
        return (
            target == "autopilot"
            or target.startswith("autopilot.__version__")
            or _matches(target, "yaml")
            or _matches(target, "autopilot.cli")
            or _matches(target, "autopilot.core")
            or _matches(target, "autopilot.tui")
            or _matches(target, "autopilot.providers")
            or _matches(target, "autopilot.harness")
            or _matches(target, "autopilot.supervisor")
            or _matches(target, "autopilot.supervision")
        )
    return False


def _iter_modules():
    for path in sorted(PACKAGE_ROOT.rglob("*.py")):
        rel = path.relative_to(PACKAGE_ROOT)
        layer = rel.parts[0] if len(rel.parts) > 1 else "root"
        yield path, _module_name(path), layer


class ImportBoundaryTests(unittest.TestCase):
    def test_every_module_has_docstring_with_section_and_boundary(self):
        for path, module, _layer in _iter_modules():
            with self.subTest(module=module):
                tree = ast.parse(path.read_text(encoding="utf-8"))
                doc = ast.get_docstring(tree) or ""
                self.assertTrue(doc.strip(), f"{module} missing module docstring")
                self.assertIn("Plan section", doc)
                self.assertIn("Boundary", doc)

    def test_layer_import_rules(self):
        for path, module, layer in _iter_modules():
            for target in _imports(path, module):
                with self.subTest(module=module, target=target):
                    self.assertTrue(
                        _allowed(layer, target),
                        f"{module} ({layer}) imports disallowed module {target}",
                    )

    def test_core_does_not_import_provider_harness_or_tui(self):
        forbidden = ("autopilot.providers", "autopilot.harness", "autopilot.tui", "textual")
        for path, module, layer in _iter_modules():
            if layer != "core":
                continue
            for target in _imports(path, module):
                for prefix in forbidden:
                    with self.subTest(module=module, target=target):
                        self.assertFalse(_matches(target, prefix))

    def test_tui_reads_state_ledger_only(self):
        forbidden = (
            "autopilot.core.queue",
            "autopilot.core.policy",
            "autopilot.core.models",
            "autopilot.providers",
            "autopilot.harness",
            "autopilot.supervision",
            "autopilot.cli",
        )
        for path, module, layer in _iter_modules():
            if layer != "tui":
                continue
            for target in _imports(path, module):
                for prefix in forbidden:
                    with self.subTest(module=module, target=target):
                        self.assertFalse(_matches(target, prefix))

    def test_no_legacy_top_level_imports(self):
        legacy = {"queue", "bin", "plasmoid", "browser_check", "app", "cli", "prompts"}
        for path, module, _layer in _iter_modules():
            for target in _imports(path, module):
                with self.subTest(module=module, target=target):
                    self.assertNotIn(target.split(".")[0], legacy)

    def test_only_pinned_third_party_imports(self):
        allowed_third_party = {"yaml", "textual"}
        for path, module, _layer in _iter_modules():
            for target in _imports(path, module):
                top = target.split(".")[0]
                if top in STDLIB or top == "autopilot":
                    continue
                with self.subTest(module=module, target=target):
                    self.assertIn(top, allowed_third_party)

    def test_no_personal_paths_or_vendor_placeholders(self):
        patterns = [
            re.compile(r"/home/"),
            re.compile(r"/Users/"),
            re.compile(r"~/.local"),
            re.compile(r"\bhermes\b", re.IGNORECASE),
            re.compile(r"\bnvidia\b", re.IGNORECASE),
            re.compile(r"anomaly\s+studio", re.IGNORECASE),  # legacy brand guard
            re.compile(r"\bopenrouter\b", re.IGNORECASE),
            re.compile(r"sk-[A-Za-z0-9]{8,}"),
        ]
        for path in sorted(PACKAGE_ROOT.rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            for pattern in patterns:
                with self.subTest(path=str(path), pattern=pattern.pattern):
                    self.assertIsNone(pattern.search(text))


if __name__ == "__main__":
    unittest.main()
