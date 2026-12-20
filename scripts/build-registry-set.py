#!/usr/bin/env python3
"""Build every per-publisher registry and the signed root index.

The index is deliberately small: each `registries/<id>/source.json` describes one independently
publishable registry, and `registries/<id>/registry.json` carries the module offers. A game can
therefore move to its own repository by changing one `url` here; the launcher never learns a game
list.

Canonical index text must match `src/Re.Modules/ModuleRegistryIndex.cs`.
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

INDEX_KIND = "re.module-registry-index"
INDEX_SCHEMA = 2

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_TAG = re.compile(r"^[a-z][a-z0-9.-]{0,31}$")
_SHA256 = re.compile(r"^[0-9A-Fa-f]{64}$")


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


def validate_entry(entry: dict) -> None:
    if not isinstance(entry, dict) or set(entry) != {
        "id", "displayName", "url", "publisher", "tier", "sha256", "tags", "homepage"
    }:
        raise SystemExit("index entry must carry exactly the registry routing fields")
    if not isinstance(entry["id"], str) or not _SAFE_ID.fullmatch(entry["id"]):
        raise SystemExit(f"registry id {entry['id']!r} is not a safe id")
    _text(entry["displayName"], f"registry '{entry['id']}' displayName", 120, required=True)
    _text(entry["url"], f"registry '{entry['id']}' url", 2048, required=True)
    if not (entry["url"].startswith(("https://", "http://", "file://")) or "://" not in entry["url"]):
        raise SystemExit(f"registry '{entry['id']}' url must be http(s), file or relative")
    _text(entry["publisher"], f"registry '{entry['id']}' publisher", 120, required=True)
    if entry["tier"] not in ("official", "community"):
        raise SystemExit(f"registry '{entry['id']}' tier must be official or community")
    if not isinstance(entry["sha256"], str) or not _SHA256.fullmatch(entry["sha256"]):
        raise SystemExit(
            f"registry '{entry['id']}' sha256 must be 64 hexadecimal characters in index schema 2")
    if not isinstance(entry["tags"], list) or len(entry["tags"]) > 16 or any(
        not isinstance(tag, str) or not _TAG.fullmatch(tag) for tag in entry["tags"]
    ):
        raise SystemExit(f"registry '{entry['id']}' tags must be at most 16 lower-case tags")
    _text(entry["homepage"], f"registry '{entry['id']}' homepage", 2048)


def csharp_timestamp(value: datetime) -> str:
    value = value.astimezone(timezone.utc)
    return value.strftime("%Y-%m-%dT%H:%M:%S") + f".{value.microsecond:06d}0+00:00"


def canonical_index(document: dict) -> bytes:
    lines = [
        document["kind"],
        str(document["schemaVersion"]),
        document["name"],
        csharp_timestamp(datetime.fromisoformat(document["issuedAt"].replace("Z", "+00:00"))),
        csharp_timestamp(datetime.fromisoformat(document["expiresAt"].replace("Z", "+00:00"))),
    ]
    registries = sorted(document["registries"], key=lambda entry: entry["id"])
    for entry in registries:
        values = [
            entry["id"],
            entry["displayName"],
            entry["url"],
            entry["publisher"],
            entry["tier"],
            (entry.get("sha256") or "").lower(),
            ",".join(sorted(entry.get("tags") or [])),
            entry.get("homepage") or "",
        ]
        for value in values:
            if "\t" in value or "\n" in value or "\r" in value:
                raise SystemExit(f"registry {entry['id']} contains a tab or newline")
        lines.append("\t".join(values))
    return ("\n".join(lines) + "\n").encode("utf-8")


def sign(document: dict, key: str | None) -> None:
    if not key:
        document["signature"] = None
        return
    result = subprocess.run(
        ["openssl", "dgst", "-sha256", "-sign", key],
        input=canonical_index(document),
        check=False,
        capture_output=True,
    )
    if result.returncode != 0:
        sys.stderr.write(result.stderr.decode("utf-8", "replace"))
        raise SystemExit("openssl signing failed")
    document["signature"] = base64.b64encode(result.stdout).decode("ascii")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=".")
    parser.add_argument("--out", default="index.json")
    parser.add_argument("--name", default="Rook official registries")
    parser.add_argument("--issued-at", default=None)
    parser.add_argument("--expires-days", type=int, default=90)
    parser.add_argument("--key", default=None, help="ECDSA P-256 private key PEM")
    parser.add_argument(
        "--package-base-url",
        default=None,
        help="Rewrite every child's relative package URLs to <base>/<archive>",
    )
    parser.add_argument("--skip-build", action="store_true",
                        help="Use existing registry.json files instead of rebuilding them")
    args = parser.parse_args()

    root = Path(args.root).resolve()
    key = str(Path(args.key).resolve()) if args.key else None
    issued = (
        datetime.fromisoformat(args.issued_at.replace("Z", "+00:00"))
        if args.issued_at
        else datetime.now(timezone.utc)
    ).replace(microsecond=0)
    expires = issued + timedelta(days=args.expires_days)
    entries = []

    source_files = sorted((root / "registries").glob("*/source.json"))
    loaded_sources = []
    for source_path in source_files:
        if not source_path.parent.is_dir():
            continue
        try:
            source = json.loads(source_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as error:
            raise SystemExit(f"{source_path}: invalid source.json: {error}")
        if not isinstance(source, dict):
            raise SystemExit(f"{source_path}: source.json must be an object")
        registry_id = source.get("id")
        directory_name = source_path.parent.name
        if not isinstance(registry_id, str) or not _SAFE_ID.fullmatch(registry_id):
            raise SystemExit(f"{source_path}: source id is missing or not a safe id")
        if registry_id != directory_name:
            raise SystemExit(
                f"{source_path}: source id {registry_id!r} does not match directory {directory_name!r}"
            )
        developer_only = source.get("developerOnly", False)
        channel = source.get("channel")
        if not isinstance(developer_only, bool):
            raise SystemExit(f"{source_path}: developerOnly must be a boolean")
        if channel is not None and channel != "developer":
            raise SystemExit(f"{source_path}: channel may only be 'developer'")
        if bool(developer_only) != (channel == "developer"):
            raise SystemExit(
                f"{source_path}: developerOnly true and channel developer must be paired"
            )
        enabled = source.get("enabled", True)
        if not isinstance(enabled, bool):
            raise SystemExit(f"{source_path}: enabled must be a boolean")
        loaded_sources.append((source_path, source, registry_id, enabled, developer_only, channel))

    # The explicit developer-feed tooling builds a throwaway root containing only the enabled
    # `dev` source. Apart from that standalone developer feed, normal roots never include a
    # developer/disabled source and must reject a developer source that claims enabled true.
    standalone_developer_feed = (
        len(loaded_sources) == 1
        and loaded_sources[0][2] == "dev"
        and loaded_sources[0][4] is True
        and loaded_sources[0][5] == "developer"
        and loaded_sources[0][3] is True
    )

    for source_path, source, registry_id, enabled, developer_only, channel in loaded_sources:
        developer_source = developer_only is True or channel == "developer"
        is_dev_source = developer_source or registry_id == "dev" or source_path.parent.name == "dev"
        if is_dev_source:
            if not standalone_developer_feed:
                if developer_source and enabled is not False:
                    raise SystemExit(
                        f"{source_path}: developerOnly true and channel developer must be paired "
                        "with enabled false"
                    )
                continue
        elif not enabled:
            continue
        registry_dir = source_path.parent
        registry_path = registry_dir / "registry.json"
        if source.get("external"):
            url = source.get("url")
            if not url:
                raise SystemExit(f"{source_path}: external registry needs a url")
            if not source.get("sha256"):
                raise SystemExit(f"{source_path}: external registry needs a pinned sha256 in index schema 2")
            entry = {
                "id": registry_id,
                "displayName": source["displayName"],
                "url": url,
                "publisher": source["publisher"],
                "tier": source.get("tier", "official"),
                "sha256": source.get("sha256"),
                "tags": source.get("tags") or [],
                "homepage": source.get("homepage"),
            }
            validate_entry(entry)
            entries.append(entry)
            continue
        if not args.skip_build:
            command = [
                sys.executable,
                str(root / "scripts" / "build-registry.py"),
                "--dir", str(registry_dir),
                "--name", source.get("registryName") or f"{source['displayName']} module registry",
                "--issued-at", issued.isoformat(),
                "--expires-days", str(args.expires_days),
            ]
            if key:
                command.extend(["--key", key])
            if args.package_base_url:
                command.extend(["--package-base-url", args.package_base_url])
            result = subprocess.run(command, cwd=root, check=False)
            if result.returncode != 0:
                raise SystemExit(f"failed to build registry {registry_id}")

        if not registry_path.is_file():
            raise SystemExit(f"{source_path}: registry.json is missing")
        digest = hashlib.sha256(registry_path.read_bytes()).hexdigest()
        url = source.get("url") or registry_path.relative_to(root).as_posix()
        entry = {
            "id": registry_id,
            "displayName": source["displayName"],
            "url": url,
            "publisher": source["publisher"],
            "tier": source.get("tier", "official"),
            "sha256": digest,
            "tags": source.get("tags") or [],
            "homepage": source.get("homepage"),
        }
        validate_entry(entry)
        entries.append(entry)

    if not entries:
        raise SystemExit("no enabled registries found")

    entries.sort(key=lambda entry: entry["id"])
    document = {
        "schemaVersion": INDEX_SCHEMA,
        "kind": INDEX_KIND,
        "name": args.name,
        "issuedAt": csharp_timestamp(issued),
        "expiresAt": csharp_timestamp(expires),
        "registries": entries,
        "signatureAlgorithm": "ecdsa-p256-sha256",
    }
    sign(document, key)
    out = root / args.out
    out.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n")
    print(f"wrote {out} ({len(entries)} registries, {'signed' if key else 'unsigned'})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
