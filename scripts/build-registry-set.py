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
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

INDEX_KIND = "re.module-registry-index"
INDEX_SCHEMA = 1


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

    for source_path in sorted((root / "registries").glob("*/source.json")):
        source = json.loads(source_path.read_text())
        if not source.get("enabled", True):
            continue
        registry_id = source["id"]
        registry_dir = source_path.parent
        registry_path = registry_dir / "registry.json"
        if source.get("external"):
            url = source.get("url")
            if not url:
                raise SystemExit(f"{source_path}: external registry needs a url")
            entries.append({
                "id": registry_id,
                "displayName": source["displayName"],
                "url": url,
                "publisher": source["publisher"],
                "tier": source.get("tier", "official"),
                "sha256": source.get("sha256"),
                "tags": source.get("tags") or [],
                "homepage": source.get("homepage"),
            })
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
        entries.append({
            "id": registry_id,
            "displayName": source["displayName"],
            "url": url,
            "publisher": source["publisher"],
            "tier": source.get("tier", "official"),
            "sha256": digest,
            "tags": source.get("tags") or [],
            "homepage": source.get("homepage"),
        })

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
