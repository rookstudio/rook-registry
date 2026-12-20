#!/usr/bin/env python3
"""Validate the generated release tree before any GitHub release or branch mutation.

Checks the schema-3 child registries, the schema-2 root index, route/id matching against the
active-source predicate, child digests and, when a registry public key is supplied, the
cryptographic signatures of the root index and every local child registry.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_INDEX_KIND = "re.module-registry-index"
_INDEX_SCHEMA = 2
_REGISTRY_KIND = "re.module-registry"
_REGISTRY_SCHEMA = 3
_ALGORITHM = "ecdsa-p256-sha256"


def fail(message: str) -> None:
    print(f"validate-release-tree: {message}", file=sys.stderr)
    raise SystemExit(1)


def canonical_path(value: str) -> Path:
    return Path(value).resolve()


def csharp_timestamp(value: str) -> str:
    moment = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S") + f".{moment.microsecond:06d}0+00:00"


def canonical_registry(document: dict) -> bytes:
    lines = [
        document["kind"],
        str(document["schemaVersion"]),
        document["name"],
        csharp_timestamp(document["issuedAt"]),
        csharp_timestamp(document["expiresAt"]),
    ]
    for entry in sorted(document["modules"], key=lambda item: (item["id"], item["version"])):
        package = entry["package"]
        dependencies = ",".join(
            f"{dependency['id']}={dependency['range']}"
            for dependency in sorted(
                entry.get("dependencies") or [],
                key=lambda dependency: (dependency["id"], dependency["range"]),
            )
        )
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
            ",".join(sorted(entry.get("tags") or [])),
            entry.get("homepage") or "",
            entry.get("source") or "",
            entry.get("license") or "",
            ",".join(sorted(entry.get("platforms") or [])),
            ",".join(sorted(entry.get("triggers") or [])),
        ]
        lines.append("\t".join(values))
    return ("\n".join(lines) + "\n").encode("utf-8")


def canonical_index(document: dict) -> bytes:
    lines = [
        document["kind"],
        str(document["schemaVersion"]),
        document["name"],
        csharp_timestamp(document["issuedAt"]),
        csharp_timestamp(document["expiresAt"]),
    ]
    for entry in sorted(document["registries"], key=lambda item: item["id"]):
        lines.append(
            "\t".join(
                [
                    entry["id"],
                    entry["displayName"],
                    entry["url"],
                    entry["publisher"],
                    entry["tier"],
                    entry.get("sha256").lower(),
                    ",".join(sorted(entry.get("tags") or [])),
                    entry.get("homepage") or "",
                ]
            )
        )
    return ("\n".join(lines) + "\n").encode("utf-8")


def der_length(length: int) -> bytes:
    if length < 0x80:
        return bytes([length])
    encoded = length.to_bytes((length.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(encoded)]) + encoded


def raw_to_der(signature: bytes) -> bytes:
    if len(signature) != 64:
        raise ValueError("signature is neither DER nor a 64-byte P-1363 value")

    def integer(raw: bytes) -> bytes:
        raw = raw.lstrip(b"\x00") or b"\x00"
        if raw[0] & 0x80:
            raw = b"\x00" + raw
        return b"\x02" + der_length(len(raw)) + raw

    body = integer(signature[:32]) + integer(signature[32:])
    return b"\x30" + der_length(len(body)) + body


def verify_signature(document: dict, canonical: bytes, public_key: Path, label: str) -> None:
    if document.get("signatureAlgorithm") != _ALGORITHM:
        fail(f"{label}: signatureAlgorithm must be {_ALGORITHM}")
    signature_text = document.get("signature")
    if not isinstance(signature_text, str) or not signature_text.strip():
        fail(f"{label}: signature is missing")
    try:
        signature = base64.b64decode(signature_text.strip(), validate=True)
        if len(signature) == 64:
            signature = raw_to_der(signature)
    except (ValueError, base64.binascii.Error) as error:
        fail(f"{label}: signature is not valid base64: {error}")
    with tempfile.TemporaryDirectory(prefix="rook-release-tree-verify-") as temporary:
        directory = Path(temporary)
        signature_path = directory / "signature.der"
        canonical_path = directory / "canonical.txt"
        signature_path.write_bytes(signature)
        canonical_path.write_bytes(canonical)
        result = subprocess.run(
            [
                "openssl",
                "dgst",
                "-sha256",
                "-verify",
                str(public_key),
                "-signature",
                str(signature_path),
                str(canonical_path),
            ],
            capture_output=True,
            check=False,
        )
        if result.returncode != 0:
            fail(
                f"{label}: signature does not verify under {public_key}: "
                + result.stderr.decode("utf-8", "replace").strip()
            )


def load_source(source_path: Path) -> tuple[dict, bool]:
    try:
        source = json.loads(source_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        fail(f"{source_path}: cannot read source.json: {error}")
    if not isinstance(source, dict):
        fail(f"{source_path}: source.json must be an object")
    directory = source_path.parent.name
    registry_id = source.get("id")
    if not isinstance(registry_id, str) or registry_id != directory or not _SAFE_ID.fullmatch(registry_id):
        fail(f"{source_path}: source id {registry_id!r} must equal directory {directory!r}")
    developer_only = source.get("developerOnly", False)
    channel = source.get("channel")
    if not isinstance(developer_only, bool):
        fail(f"{source_path}: developerOnly must be a boolean")
    if channel is not None and channel != "developer":
        fail(f"{source_path}: channel may only be 'developer'")
    is_developer = developer_only is True or channel == "developer"
    if bool(developer_only) != (channel == "developer"):
        fail(f"{source_path}: developerOnly and channel must be paired")
    enabled = source.get("enabled", True)
    if not isinstance(enabled, bool):
        fail(f"{source_path}: enabled must be a boolean")
    if is_developer and enabled is not False:
        fail(f"{source_path}: developerOnly/channel developer must be paired with enabled false")
    active = not (
        registry_id == "dev"
        or directory == "dev"
        or enabled is False
        or is_developer
    )
    return source, active


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True)
    parser.add_argument("--public-key", default=None)
    parser.add_argument("--allow-unsigned", action="store_true")
    parser.add_argument("--index-ids-output", default=None)
    args = parser.parse_args()

    root = canonical_path(args.root)
    registries_root = root / "registries"
    if not registries_root.is_dir():
        fail(f"{root}: registries/ is missing")
    public_key = canonical_path(args.public_key) if args.public_key else None
    if public_key is None and not args.allow_unsigned:
        fail("--public-key is required unless --allow-unsigned is explicit")
    if public_key is not None and not public_key.is_file():
        fail(f"registry public key '{public_key}' is missing")

    active_local: set[str] = set()
    active_sources: dict[str, dict] = {}
    for source_path in sorted(registries_root.glob("*/source.json")):
        source, active = load_source(source_path)
        registry_id = source_path.parent.name
        if not active:
            continue
        if source.get("external") is True:
            continue
        active_local.add(registry_id)
        active_sources[registry_id] = source

    index_path = root / "index.json"
    if not index_path.is_file():
        fail(f"{index_path}: root index is missing")
    try:
        index = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        fail(f"{index_path}: cannot read root index: {error}")
    if not isinstance(index, dict):
        fail(f"{index_path}: root index must be an object")
    if index.get("kind") != _INDEX_KIND or index.get("schemaVersion") != _INDEX_SCHEMA:
        fail(
            f"{index_path}: expected {_INDEX_KIND} schema {_INDEX_SCHEMA}, got "
            f"{index.get('kind')!r} schema {index.get('schemaVersion')!r}"
        )
    if public_key is not None:
        if args.allow_unsigned and not index.get("signature"):
            pass
        else:
            verify_signature(index, canonical_index(index), public_key, str(index_path))
    elif index.get("signature"):
        fail(f"{index_path}: signed index cannot be verified without --public-key")

    entries = index.get("registries")
    if not isinstance(entries, list) or not entries:
        fail(f"{index_path}: registries must be a non-empty array")
    seen: set[str] = set()
    local_routes: set[str] = set()
    id_lines: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            fail(f"{index_path}: registry entry must be an object")
        registry_id = entry.get("id")
        url = entry.get("url")
        digest = entry.get("sha256")
        if not isinstance(registry_id, str) or not _SAFE_ID.fullmatch(registry_id):
            fail(f"{index_path}: invalid registry id {registry_id!r}")
        if registry_id in seen:
            fail(f"{index_path}: duplicate registry id {registry_id!r}")
        seen.add(registry_id)
        if not isinstance(url, str) or not url:
            fail(f"{index_path}: registry {registry_id} has no url")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
            fail(f"{index_path}: registry {registry_id} has an invalid sha256")
        id_lines.append(f"{registry_id}\t{url}")
        if url.startswith(("http://", "https://", "file://")):
            if registry_id in active_local:
                fail(
                    f"{index_path}: active local registry {registry_id} must route to its child registry"
                )
            continue
        expected_url = f"registries/{registry_id}/registry.json"
        if url != expected_url:
            fail(f"{index_path}: registry {registry_id} route {url!r} must equal {expected_url!r}")
        if registry_id not in active_local:
            fail(
                f"{index_path}: registry {registry_id} route is not an enabled non-developer source"
            )
        child_path = root / expected_url
        if not child_path.is_file() or child_path.is_symlink():
            fail(f"{child_path}: routed child registry is missing or not a regular file")
        child_bytes = child_path.read_bytes()
        actual_digest = hashlib.sha256(child_bytes).hexdigest()
        if actual_digest != digest.lower():
            fail(f"{child_path}: digest does not match root index for {registry_id}")
        try:
            child = json.loads(child_bytes.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as error:
            fail(f"{child_path}: invalid child registry JSON: {error}")
        if (
            not isinstance(child, dict)
            or child.get("kind") != _REGISTRY_KIND
            or child.get("schemaVersion") != _REGISTRY_SCHEMA
        ):
            fail(f"{child_path}: expected {_REGISTRY_KIND} schema {_REGISTRY_SCHEMA}")
        if public_key is not None:
            if args.allow_unsigned and not child.get("signature"):
                pass
            else:
                verify_signature(child, canonical_registry(child), public_key, str(child_path))
        local_routes.add(registry_id)

    missing = active_local - local_routes
    if missing:
        fail(f"{index_path}: active source(s) not represented in index: {', '.join(sorted(missing))}")

    if args.index_ids_output:
        output_path = canonical_path(args.index_ids_output)
        output_path.write_text("\n".join(sorted(id_lines)) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
