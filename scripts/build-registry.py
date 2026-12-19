#!/usr/bin/env python3
"""Build the signed Rook module registry from modules/*.json.

The canonical text matches rook/src/Re.Modules/ModuleRegistry.cs exactly. Package archives are
hashed here; a relative package URL resolves inside this repository, while an absolute URL must
already carry its sha256 in the source entry.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

KIND = "re.module-registry"
SCHEMA = 3

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_TAG = re.compile(r"^[a-z][a-z0-9.-]{0,31}$")
_TRIGGER = re.compile(r"^[a-z][a-z0-9-]*(?::[a-z][a-z0-9-]*)+$")
_TRIGGERS = (
    "app-installed:discord",
    "app-installed:epic",
    "app-installed:steam",
)
_MAX_TRIGGERS = 8
_MAX_TRIGGER_LENGTH = 64
_SHA256 = re.compile(r"^[0-9A-Fa-f]{64}$")
_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?:\+[0-9A-Za-z.-]+)?$")
_ENTRY_KEYS = {
    "id", "version", "kind", "displayName", "summary", "package", "optional",
    "default", "group", "minHostApi", "dependencies", "tags", "homepage",
    "source", "license", "platforms", "triggers",
}
_PLATFORMS = ("linux", "windows", "macos", "freebsd", "android", "ios")


def _text(value, label: str, maximum: int, *, required: bool = False) -> None:
    if value is None:
        if required:
            raise SystemExit(f"{label} is required")
        return
    if not isinstance(value, str) or len(value) > maximum or any(
        character in "\t\r\n" or ord(character) < 0x20 or ord(character) == 0x7F
        for character in value
    ):
        raise SystemExit(f"{label} is not safe text of at most {maximum} characters")
    if required and not value.strip():
        raise SystemExit(f"{label} must not be empty")


def _range(value: str, label: str) -> None:
    text = value.strip()
    if not text or text == "*":
        return
    for token in text.replace(",", " ").split():
        operator = ""
        for prefix in (">=", "<=", "==", ">", "<", "=", "^", "~"):
            if token.startswith(prefix):
                operator = prefix
                break
        version = token[len(operator):]
        if not _VERSION.fullmatch(version):
            raise SystemExit(f"{label} contains an invalid version range token '{token}'")


def validate_entry(entry: dict, path: Path) -> None:
    if not isinstance(entry, dict):
        raise SystemExit(f"{path}: module entry must be an object")
    unknown = set(entry) - _ENTRY_KEYS
    if unknown:
        raise SystemExit(f"{path}: unknown module field(s): {', '.join(sorted(unknown))}")
    if not isinstance(entry.get("id"), str) or not _SAFE_ID.fullmatch(entry["id"]):
        raise SystemExit(f"{path}: id is not a safe module id")
    if not isinstance(entry.get("version"), str) or not _VERSION.fullmatch(entry["version"]):
        raise SystemExit(f"{path}: version is not a semantic version")
    if entry.get("kind") not in ("game", "extension", "assets"):
        raise SystemExit(f"{path}: kind must be game, extension or assets")
    _text(entry.get("displayName"), f"{path}: displayName", 120, required=True)
    _text(entry.get("summary"), f"{path}: summary", 512, required=True)
    for key, maximum in (("group", 64), ("license", 64)):
        if key in entry:
            _text(entry[key], f"{path}: {key}", maximum)
    for key in ("homepage", "source"):
        if key in entry:
            _text(entry[key], f"{path}: {key}", 2048)
    package = entry.get("package")
    if not isinstance(package, dict) or set(package) - {"url", "sha256"}:
        raise SystemExit(f"{path}: package must carry only url and sha256")
    _text(package.get("url"), f"{path}: package.url", 2048, required=True)
    if not isinstance(package.get("sha256"), str) or not _SHA256.fullmatch(package["sha256"]):
        raise SystemExit(f"{path}: package.sha256 must be 64 hexadecimal characters")
    minimum = entry.get("minHostApi", 1)
    if isinstance(minimum, bool) or not isinstance(minimum, int) or minimum < 1 or minimum > 5:
        raise SystemExit(f"{path}: minHostApi must be an integer between 1 and 5")
    for key in ("optional", "default"):
        if key in entry and not isinstance(entry[key], bool):
            raise SystemExit(f"{path}: {key} must be a boolean")
    tags = entry.get("tags")
    if tags is not None:
        if not isinstance(tags, list) or len(tags) > 16 or any(
            not isinstance(tag, str) or not _TAG.fullmatch(tag) for tag in tags
        ):
            raise SystemExit(f"{path}: tags must be at most 16 lower-case tags")
    platforms = entry.get("platforms")
    if platforms is not None:
        if not isinstance(platforms, list) or len(platforms) > len(_PLATFORMS) or any(
            not isinstance(platform, str) or platform not in _PLATFORMS
            for platform in platforms
        ):
            raise SystemExit(
                f"{path}: platforms must be a list of {', '.join(_PLATFORMS)}"
            )
        if len(set(platforms)) != len(platforms):
            raise SystemExit(f"{path}: platforms must not contain duplicates")
    triggers = entry.get("triggers")
    if triggers is not None:
        if not isinstance(triggers, list) or len(triggers) > _MAX_TRIGGERS:
            raise SystemExit(
                f"{path}: triggers must be a list of at most {_MAX_TRIGGERS} lower-case tokens"
            )
        seen_triggers: set[str] = set()
        for trigger in triggers:
            if (
                not isinstance(trigger, str)
                or len(trigger) > _MAX_TRIGGER_LENGTH
                or not _TRIGGER.fullmatch(trigger)
            ):
                raise SystemExit(
                    f"{path}: trigger {trigger!r} must match {_TRIGGER.pattern} "
                    f"and be at most {_MAX_TRIGGER_LENGTH} characters"
                )
            if trigger not in _TRIGGERS:
                raise SystemExit(
                    f"{path}: trigger '{trigger}' is not in the closed vocabulary "
                    f"({', '.join(_TRIGGERS)})"
                )
            if trigger in seen_triggers:
                raise SystemExit(f"{path}: trigger '{trigger}' is repeated")
            seen_triggers.add(trigger)
        if triggers != sorted(triggers):
            raise SystemExit(f"{path}: triggers must be sorted in canonical ordinal order")
    dependencies = entry.get("dependencies")
    if dependencies is not None:
        if not isinstance(dependencies, list):
            raise SystemExit(f"{path}: dependencies must be an array")
        for dependency in dependencies:
            if not isinstance(dependency, dict) or set(dependency) != {"id", "range"}:
                raise SystemExit(f"{path}: each dependency must carry exactly id and range")
            if not isinstance(dependency["id"], str) or not _SAFE_ID.fullmatch(dependency["id"]):
                raise SystemExit(f"{path}: dependency id is not a safe module id")
            if not isinstance(dependency["range"], str):
                raise SystemExit(f"{path}: dependency range must be a string")
            _range(dependency["range"], f"{path}: dependency '{dependency['id']}'")


def csharp_timestamp(value: datetime) -> str:
    value = value.astimezone(timezone.utc)
    return value.strftime("%Y-%m-%dT%H:%M:%S") + f".{value.microsecond:06d}0+00:00"


def canonical(document: dict) -> bytes:
    lines = [
        document["kind"],
        str(document["schemaVersion"]),
        document["name"],
        csharp_timestamp(datetime.fromisoformat(document["issuedAt"].replace("Z", "+00:00"))),
        csharp_timestamp(datetime.fromisoformat(document["expiresAt"].replace("Z", "+00:00"))),
    ]
    modules = sorted(
        document["modules"],
        key=lambda entry: (entry["id"], entry["version"]),
    )
    for entry in modules:
        package = entry["package"]
        dependencies = ",".join(
            f"{dependency['id']}={dependency['range']}"
            for dependency in sorted(
                entry.get("dependencies") or [],
                key=lambda dependency: (dependency["id"], dependency["range"]),
            )
        )
        tags = ",".join(sorted(entry.get("tags") or []))
        platforms = ",".join(sorted(entry.get("platforms") or []))
        triggers = ",".join(sorted(entry.get("triggers") or []))
        values = [
            entry["id"],
            entry["version"],
            entry["kind"],
            entry["displayName"],
            entry["summary"],
            package["url"],
            package["sha256"].lower(),
            "true" if entry.get("optional", False) else "false",
            "true" if entry.get("default", False) else "false",
            entry.get("group") or "",
            str(entry.get("minHostApi", 1)),
            dependencies,
            tags,
            entry.get("homepage") or "",
            entry.get("source") or "",
            entry.get("license") or "",
            platforms,
            triggers,
        ]
        for value in values:
            if "\t" in value or "\n" in value or "\r" in value:
                raise SystemExit(f"entry {entry['id']} contains a tab or newline")
        lines.append("\t".join(values))
    return ("\n".join(lines) + "\n").encode("utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", default=".",
                        help="Registry directory containing modules/, packages/ and registry.json")
    parser.add_argument("--modules", default="modules")
    parser.add_argument("--packages", default="packages")
    parser.add_argument("--out", default="registry.json")
    parser.add_argument("--name", default="Rook official modules")
    parser.add_argument("--issued-at", default=None)
    parser.add_argument("--expires-days", type=int, default=90)
    parser.add_argument("--key", default=None, help="ECDSA P-256 private key PEM")
    parser.add_argument(
        "--package-base-url",
        default=None,
        help="Rewrite relative package URLs to <base>/<archive> so the document can be hosted "
             "apart from immutable package assets",
    )
    args = parser.parse_args()
    package_base = args.package_base_url.rstrip("/") + "/" if args.package_base_url else ""

    root = Path(args.dir).resolve()
    modules_dir = (root / args.modules).resolve()
    packages_dir = (root / args.packages).resolve()
    issued = (
        datetime.fromisoformat(args.issued_at.replace("Z", "+00:00"))
        if args.issued_at
        else datetime.now(timezone.utc)
    ).replace(microsecond=0)
    expires = issued + timedelta(days=args.expires_days)

    entries = []
    for path in sorted(modules_dir.glob("*.json")):
        entry = json.loads(path.read_text())
        package = entry.setdefault("package", {})
        url = package.get("url", "")
        if not url:
            raise SystemExit(f"{path}: package.url is required")
        if url.startswith(("http://", "https://", "file://")):
            if not package.get("sha256"):
                raise SystemExit(f"{path}: absolute package URLs must declare sha256")
        else:
            archive = (root / url).resolve()
            if not archive.is_relative_to(root):
                raise SystemExit(f"{path}: package path escapes the registry directory: {url}")
            if not archive.is_file():
                raise SystemExit(f"{path}: package archive is missing: {url}")
            package["sha256"] = hashlib.sha256(archive.read_bytes()).hexdigest()
            if package_base:
                package["url"] = package_base + archive.name
        if not package.get("sha256"):
            raise SystemExit(f"{path}: package.sha256 could not be determined")
        validate_entry(entry, path)
        entries.append(entry)

    entries.sort(key=lambda entry: (entry["id"], entry["version"]))
    document = {
        "schemaVersion": SCHEMA,
        "kind": KIND,
        "name": args.name,
        "issuedAt": csharp_timestamp(issued),
        "expiresAt": csharp_timestamp(expires),
        "modules": entries,
        "signatureAlgorithm": "ecdsa-p256-sha256",
    }

    if args.key:
        canonical_bytes = canonical(document)
        result = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", args.key],
            input=canonical_bytes,
            check=False,
            capture_output=True,
        )
        if result.returncode != 0:
            sys.stderr.write(result.stderr.decode("utf-8", "replace"))
            raise SystemExit("openssl signing failed")
        document["signature"] = base64.b64encode(result.stdout).decode("ascii")
    else:
        document["signature"] = None

    out = root / args.out
    out.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n")
    print(f"wrote {out} ({len(entries)} modules, {'signed' if args.key else 'unsigned'})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
