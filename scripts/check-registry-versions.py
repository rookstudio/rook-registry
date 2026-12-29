#!/usr/bin/env python3
"""Refuse registry version regressions and mutable package releases.

The registry is a monotonic publishing surface: a module may gain a newer version, and an
unchanged version may be republished only when its package bytes are unchanged. Removing a module
is allowed because a withdrawal is a deliberate publisher action; an existing id going backwards or
changing bytes under the same version is not.

Usage:
    scripts/check-registry-versions.py --previous DIR --current DIR

Each DIR contains ``registries/*/registry.json`` or a reviewed external ``reviewed.json``. The current tree is the one the
release just built; the previous tree is extracted from the live registry branch before the
release. The script prints one line per accepted transition and exits non-zero on the first
regression.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from itertools import zip_longest
from pathlib import Path

_VERSION = re.compile(
    r"^(?P<major>[0-9]+)\.(?P<minor>[0-9]+)\.(?P<patch>[0-9]+)"
    r"(?:-(?P<pre>[0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$"
)


class VersionError(ValueError):
    pass


def parse_version(text: str) -> tuple[tuple[int, int, int], tuple[str, ...] | None]:
    match = _VERSION.fullmatch(text)
    if match is None:
        raise VersionError(f"not a semantic version: {text!r}")
    core = tuple(int(match.group(name)) for name in ("major", "minor", "patch"))
    pre = match.group("pre")
    return core, tuple(pre.split(".")) if pre is not None else None


def compare_pre(left: tuple[str, ...] | None, right: tuple[str, ...] | None) -> int:
    if left is None and right is None:
        return 0
    if left is None:
        return 1
    if right is None:
        return -1
    for first, second in zip_longest(left, right):
        if first is None:
            return -1
        if second is None:
            return 1
        first_numeric = first.isdigit()
        second_numeric = second.isdigit()
        if first_numeric and second_numeric:
            if int(first) != int(second):
                return -1 if int(first) < int(second) else 1
        elif first_numeric:
            return -1
        elif second_numeric:
            return 1
        elif first != second:
            return -1 if first < second else 1
    return 0


def compare_versions(left: str, right: str) -> int:
    left_core, left_pre = parse_version(left)
    right_core, right_pre = parse_version(right)
    if left_core != right_core:
        return -1 if left_core < right_core else 1
    return compare_pre(left_pre, right_pre)


def load_entries(root: Path) -> dict[str, tuple[str, str, str]]:
    result: dict[str, tuple[str, str, str]] = {}
    registries = root / "registries"
    if not registries.is_dir():
        return result
    for path in sorted([*registries.glob("*/registry.json"), *registries.glob("*/reviewed.json")]):
        source_path = path.with_name("source.json")
        if source_path.is_file():
            source = json.loads(source_path.read_text(encoding="utf-8"))
            if source.get("enabled") is False or source.get("developerOnly") is True:
                continue
            if (source.get("external") is True) != (path.name == "reviewed.json"):
                continue
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
            raise SystemExit(f"check-registry-versions: {path}: {error}") from error
        modules = document.get("modules")
        if not isinstance(modules, list):
            raise SystemExit(f"check-registry-versions: {path}: modules is not an array")
        for entry in modules:
            if not isinstance(entry, dict):
                raise SystemExit(f"check-registry-versions: {path}: module entry is not an object")
            module_id = entry.get("id")
            version = entry.get("version")
            package = entry.get("package")
            if not isinstance(module_id, str) or not module_id:
                raise SystemExit(f"check-registry-versions: {path}: module id is missing")
            if not isinstance(version, str):
                raise SystemExit(f"check-registry-versions: {path}: {module_id}: version is missing")
            if not isinstance(package, dict):
                raise SystemExit(f"check-registry-versions: {path}: {module_id}: package is missing")
            digest = package.get("sha256")
            if not isinstance(digest, str):
                raise SystemExit(
                    f"check-registry-versions: {path}: {module_id}: package sha256 is missing"
                )
            if module_id in result:
                raise SystemExit(
                    f"check-registry-versions: {path}: duplicate module id {module_id!r}"
                )
            result[module_id] = (version, digest.lower(), path.parent.name)
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--previous", required=True, type=Path)
    parser.add_argument("--current", required=True, type=Path)
    args = parser.parse_args()

    previous = load_entries(args.previous)
    current = load_entries(args.current)
    errors: list[str] = []
    added = 0
    unchanged = 0
    upgraded = 0
    removed = sorted(set(previous) - set(current))

    for module_id, (version, digest, registry) in sorted(current.items()):
        old = previous.get(module_id)
        if old is None:
            added += 1
            continue
        old_version, old_digest, _ = old
        try:
            order = compare_versions(old_version, version)
        except VersionError as error:
            errors.append(f"{module_id}: {error}")
            continue
        if order > 0:
            errors.append(
                f"{module_id}: would downgrade {old_version} -> {version} in registry {registry}"
            )
        elif order == 0 and digest != old_digest:
            errors.append(
                f"{module_id}: version {version} changes package digest "
                f"{old_digest} -> {digest}; bump the version instead"
            )
        elif order == 0:
            unchanged += 1
        else:
            upgraded += 1

    for module_id in removed:
        print(
            f"check-registry-versions: warning: {module_id} is no longer published",
            file=sys.stderr,
        )

    if errors:
        for message in errors:
            print(f"check-registry-versions: error: {message}", file=sys.stderr)
        return 1

    print(
        "check-registry-versions: OK "
        f"({added} added, {upgraded} upgraded, {unchanged} unchanged, {len(removed)} removed)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
