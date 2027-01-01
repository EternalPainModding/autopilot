# SPDX-License-Identifier: Apache-2.0
"""Verify the hashed dependency lock against pyproject and the installed set.

Plan section: 11 (Testing & CI: the release gate verifies supply-chain
pinning) and WS-5 (supply-chain pinning: lockfile, checksums, reproducible
fresh install, gate scan for unpinned direct dependencies).
Boundary: stdlib only (tomllib, importlib.metadata, pathlib, re); never
imports provider/harness/TUI modules, legacy code, or third-party packages.
"""

from __future__ import annotations

import argparse
import importlib.metadata as metadata
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

_CANONICAL_SPLIT = re.compile(r"[-_.]+")
_REQ_LINE = re.compile(
    r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)==(?P<version>[A-Za-z0-9][A-Za-z0-9._+-]*)$"
)
_HASH_TOKEN = re.compile(r"^--hash=sha256:(?P<digest>[0-9a-f]{64})$")
_DIRECT_DEP = re.compile(
    r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)"
    r"(?:\[(?P<extras>[^\]]+)\])?"
    r"==(?P<version>[A-Za-z0-9][A-Za-z0-9._+-]*)$"
)
_REQ_NAME = re.compile(r"^\s*(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)")
_EXTRA_MARKER = re.compile(r";.*\bextra\s*==")


class LockfileError(ValueError):
    """Raised when the lockfile text cannot be parsed."""


@dataclass(frozen=True)
class LockEntry:
    name: str
    version: str
    hashes: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class LockCheckResult:
    ok: bool
    packages: int
    errors: tuple[str, ...] = field(default_factory=tuple)


def canonical_name(name: str) -> str:
    """Normalize a distribution name per PEP 503."""
    return _CANONICAL_SPLIT.sub("-", name.strip()).lower()


def parse_lock_text(text: str) -> dict[str, LockEntry]:
    """Parse pip-compile style ``name==version --hash=sha256:...`` entries."""
    entries: dict[str, LockEntry] = {}
    logical_lines: list[str] = []
    buffer = ""
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line:
            if buffer:
                logical_lines.append(buffer)
                buffer = ""
            continue
        stripped = line.strip()
        if (
            not buffer
            and raw[:1].isspace()
            and stripped.startswith("--hash=")
            and logical_lines
        ):
            logical_lines[-1] = f"{logical_lines[-1]} {stripped}"
            continue
        if line.endswith("\\"):
            buffer += line[:-1].strip() + " "
            continue
        buffer += stripped
        logical_lines.append(buffer)
        buffer = ""
    if buffer.strip():
        logical_lines.append(buffer)
    for logical in logical_lines:
        tokens = logical.split()
        if not tokens:
            continue
        match = _REQ_LINE.match(tokens[0])
        if not match:
            raise LockfileError(f"unpinned or malformed lock entry: {' '.join(tokens)}")
        name = canonical_name(match.group("name"))
        version = match.group("version")
        hashes: list[str] = []
        for token in tokens[1:]:
            hash_match = _HASH_TOKEN.match(token)
            if not hash_match:
                raise LockfileError(
                    f"lock entry {name}=={version} has unsupported token: {token}"
                )
            hashes.append(hash_match.group("digest"))
        if not hashes:
            raise LockfileError(f"lock entry {name}=={version} has no --hash")
        if name in entries:
            raise LockfileError(f"duplicate lock entry: {name}")
        entries[name] = LockEntry(
            name=name,
            version=version,
            hashes=tuple(dict.fromkeys(hashes)),
        )
    if not entries:
        raise LockfileError("lockfile contains no pinned packages")
    return entries


def load_direct_dependencies(pyproject: Path) -> list[tuple[str, str]]:
    """Read exact pinned direct dependencies from ``[project].dependencies``."""
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise LockfileError(f"cannot read pyproject.toml: {pyproject}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise LockfileError(f"invalid pyproject.toml: {exc}") from exc
    project = data.get("project")
    if not isinstance(project, Mapping):
        raise LockfileError("pyproject.toml has no [project] table")
    raw_deps = project.get("dependencies")
    if not isinstance(raw_deps, list):
        raise LockfileError("pyproject.toml has no [project].dependencies list")
    direct: list[tuple[str, str]] = []
    for raw in raw_deps:
        if not isinstance(raw, str):
            raise LockfileError(f"invalid dependency entry: {raw!r}")
        match = _DIRECT_DEP.match(raw.strip())
        if not match:
            raise LockfileError(
                f"unpinned direct dependency in pyproject.toml: {raw!r} "
                "(use name==version)"
            )
        direct.append((canonical_name(match.group("name")), match.group("version")))
    return direct


def _load_installed_versions(names: Sequence[str]) -> dict[str, str | None]:
    versions: dict[str, str | None] = {}
    for name in names:
        try:
            versions[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            versions[name] = None
    return versions


def _load_installed_requires(names: Sequence[str]) -> dict[str, list[str]]:
    requires: dict[str, list[str]] = {}
    for name in names:
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            requires[name] = []
            continue
        requires[name] = list(dist.requires or [])
    return requires


def verify_lockfile(
    root: Path | str,
    *,
    installed_versions: Mapping[str, str | None] | None = None,
    installed_requires: Mapping[str, Sequence[str]] | None = None,
    lock_path: Path | str | None = None,
    pyproject_path: Path | str | None = None,
) -> LockCheckResult:
    """Check lock hashes, direct pins, installed versions, and closure."""
    root_path = Path(root)
    lock_file = (
        Path(lock_path)
        if lock_path is not None
        else root_path / "src" / "requirements.lock"
    )
    pyproject = (
        Path(pyproject_path)
        if pyproject_path is not None
        else root_path / "pyproject.toml"
    )
    errors: list[str] = []
    entries: dict[str, LockEntry] = {}
    try:
        entries = parse_lock_text(lock_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        errors.append(f"cannot read lockfile: {lock_file}")
    except LockfileError as exc:
        errors.append(str(exc))

    direct: list[tuple[str, str]] = []
    try:
        direct = load_direct_dependencies(pyproject)
    except LockfileError as exc:
        errors.append(str(exc))

    for name, version in direct:
        entry = entries.get(name)
        if entry is None:
            errors.append(
                f"direct dependency {name}=={version} missing from lockfile"
            )
        elif entry.version != version:
            errors.append(
                f"direct dependency {name}: pyproject pins {version}, "
                f"lockfile pins {entry.version}"
            )

    if entries:
        if installed_versions is None:
            versions = _load_installed_versions(list(entries))
        else:
            versions = {
                canonical_name(key): value
                for key, value in installed_versions.items()
            }
        for name, entry in entries.items():
            actual = versions.get(name)
            if actual is None:
                errors.append(
                    f"locked package not installed: {name}=={entry.version}"
                )
            elif actual != entry.version:
                errors.append(
                    f"installed version mismatch for {name}: "
                    f"installed {actual}, lock {entry.version}"
                )

        if installed_requires is None:
            requires = _load_installed_requires(list(entries))
        else:
            requires = {
                canonical_name(key): list(value)
                for key, value in installed_requires.items()
            }
        for name in entries:
            for raw_req in requires.get(name, ()):
                text = str(raw_req)
                if _EXTRA_MARKER.search(text):
                    continue
                match = _REQ_NAME.match(text)
                if not match:
                    continue
                dep = canonical_name(match.group("name"))
                if dep not in entries:
                    errors.append(
                        f"transitive dependency {dep} of {name} is missing from lockfile"
                    )

    return LockCheckResult(ok=not errors, packages=len(entries), errors=tuple(errors))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="autopilot-lockfile",
        description="Verify src/requirements.lock against pyproject and installed packages.",
    )
    parser.add_argument("--root", default=None, help="repository root (default: cwd)")
    parser.add_argument("--lock", default=None, help="override lockfile path")
    parser.add_argument(
        "--pyproject", default=None, help="override pyproject.toml path"
    )
    args = parser.parse_args(argv)
    root = Path(args.root) if args.root else Path.cwd()
    result = verify_lockfile(
        root,
        lock_path=args.lock,
        pyproject_path=args.pyproject,
    )
    if result.ok:
        print(
            f"lockfile ok: {result.packages} packages pinned with hashes "
            f"and matching install"
        )
        return 0
    for error in result.errors:
        print(f"lockfile error: {error}", file=sys.stderr)
    print("lockfile FAILED")
    return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
