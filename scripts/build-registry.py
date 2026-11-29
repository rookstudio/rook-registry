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
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

KIND = "re.module-registry"
SCHEMA = 1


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
