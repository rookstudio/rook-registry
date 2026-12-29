#!/usr/bin/env python3
"""Offline check for a community external-registry submission.

Run before opening a pull request while the exact hosted child bytes are available locally:

    python3 scripts/check-community-submission.py \
        --source registries/<id>/source.json \
        --registry registries/<id>/reviewed.json

It reuses the tracked source audit, module-entry validator and child canonicalizer/signature
verifier, then confirms the exact child bytes hash to the proposed pin, module ids stay in the
registry namespace and the child signature verifies with the registry authority public key
(``keys/official-registry-public.pem`` unless ``--public-key`` overrides it). No network.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from runpy import run_path

from _registry_common import registry_text, require_p256, source_https_url, source_sha256

HERE = Path(__file__).resolve().parent

_quality = run_path(str(HERE / "check-quality.py"))
Report = _quality["Report"]
check_source = _quality["_check_source"]
parse_timestamp = _quality["_parse_timestamp"]

_builder = run_path(str(HERE / "build-registry.py"))
validate_entry = _builder["validate_entry"]

_tree = run_path(str(HERE / "validate-release-tree.py"))
canonical_registry = _tree["canonical_registry"]
verify_signature = _tree["verify_signature"]

_CHILD_KEYS = {
    "schemaVersion",
    "kind",
    "name",
    "issuedAt",
    "expiresAt",
    "modules",
    "signatureAlgorithm",
    "signature",
}
_TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                        r"(?:\.[0-9]{1,7})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])")
_PATH_SEGMENT = re.compile(r"[a-zA-Z0-9._~+-]+")


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _read(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise SystemExit(f"community submission: {path} is missing or not a regular file")
    try:
        return path.read_bytes()
    except OSError as error:
        raise SystemExit(f"community submission: {error}") from None


def _parse(raw: bytes, path: Path) -> dict:
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except ValueError as error:
        raise SystemExit(f"community submission: {path}: invalid JSON: {error}") from None
    if not isinstance(value, dict):
        raise SystemExit(f"community submission: {path} must be an object")
    return value


def _timestamp(document: dict, field: str) -> datetime:
    value = document[field]
    parsed = parse_timestamp(value)
    if parsed is None or not _TIMESTAMP.fullmatch(value):
        raise SystemExit(f"community submission: invalid {field} timestamp")
    return parsed


def _check_https(url: str, label: str) -> None:
    source_https_url(url, label)
    if "\\" in url or any(char.isspace() for char in url):
        raise SystemExit(f"{label} must not contain backslashes or whitespace")


def _check_offer(entry: dict, label: Path, source: dict) -> None:
    validate_entry(entry, label)
    project = entry.get("project")
    if not project or not project.get("credits"):
        raise SystemExit(f"{label}: a project with project.credits is required")
    if project.get("publisher") != source["publisher"]:
        raise SystemExit(f"{label}: project.publisher must match source publisher")
    namespace = source["id"]
    for field, identifier in (("module id", entry["id"]), ("project.id", project["id"])):
        if identifier != namespace and not identifier.startswith(namespace + "."):
            raise SystemExit(f"{label}: {field} {identifier!r} is outside the {namespace!r} namespace")

    credits = project["credits"]
    if len({(item["name"], item["role"]) for item in credits}) != len(credits):
        raise SystemExit(f"{label}: duplicate project credit")
    tags = entry.get("tags") or []
    if len(set(tags)) != len(tags):
        raise SystemExit(f"{label}: duplicate tag")
    dependencies = entry.get("dependencies") or []
    if len({item["id"] for item in dependencies}) != len(dependencies):
        raise SystemExit(f"{label}: duplicate dependency id")

    package = entry["package"]
    source_sha256(package["sha256"].lower(), f"{label}: package.sha256")
    url = package["url"]
    if url.startswith("https://"):
        _check_https(url, f"{label}: package.url")
    elif any(part in (".", "..") or not _PATH_SEGMENT.fullmatch(part) for part in url.split("/")):
        raise SystemExit(f"{label}: package.url must be HTTPS or a safe relative path")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", required=True, type=Path,
                        help="Proposed registries/<id>/source.json")
    parser.add_argument("--registry", required=True, type=Path,
                        help="Exact child registry.json bytes to be hosted at source.url")
    parser.add_argument("--public-key", type=Path,
                        default=HERE.parent / "keys" / "official-registry-public.pem",
                        help="Registry authority public PEM (default: tracked official key)")
    args = parser.parse_args()

    report = Report()
    # The shared source audit reads from disk with a last-key-wins JSON decoder.
    _parse(_read(args.source), args.source)
    source = check_source(args.source, report)
    for warning in report.warnings:
        print(f"community submission: warning [{warning['code']}] {warning['message']}",
              file=sys.stderr)
    if report.errors:
        for error in report.errors:
            print(f"community submission: error [{error['code']}] {error['message']}",
                  file=sys.stderr)
        raise SystemExit(1)
    if not isinstance(source, dict):
        raise SystemExit("community submission: source.json is not an object")
    if source.get("external") is not True:
        raise SystemExit("community submission: source must declare external: true")
    if not source.get("enabled", True) or source["id"] == "dev":
        raise SystemExit("community submission: source must be an active non-developer registry")
    _check_https(source["url"], "community submission: source.url")

    source_id = source["id"]
    raw = _read(args.registry)
    actual = hashlib.sha256(raw).hexdigest()
    if actual != source["sha256"]:
        raise SystemExit(
            f"community submission: {args.registry} sha256 {actual} does not match "
            f"source.json sha256 {source['sha256']}"
        )

    document = _parse(raw, args.registry)
    unknown = sorted(set(document) - _CHILD_KEYS)
    missing = sorted(_CHILD_KEYS - set(document))
    if unknown or missing:
        detail = []
        if unknown:
            detail.append("unknown field(s): " + ", ".join(unknown))
        if missing:
            detail.append("missing field(s): " + ", ".join(missing))
        raise SystemExit("community submission: child registry " + "; ".join(detail))
    if (document["kind"] != "re.module-registry" or not isinstance(document["schemaVersion"], int)
            or document["schemaVersion"] != 3):
        raise SystemExit(
            "community submission: child registry must be kind re.module-registry schema 3"
        )
    registry_text(document["name"], "community submission: child registry name", 120, required=True)
    if document.get("signatureAlgorithm") != "ecdsa-p256-sha256":
        raise SystemExit("community submission: child registry must use ecdsa-p256-sha256")
    issued = _timestamp(document, "issuedAt")
    expires = _timestamp(document, "expiresAt")
    if not issued <= datetime.now(timezone.utc) < expires:
        raise SystemExit("community submission: child must be current (issuedAt <= now < expiresAt)")

    modules = document.get("modules")
    if not isinstance(modules, list) or not modules:
        raise SystemExit("community submission: child registry modules must be a nonempty array")
    seen: set[str] = set()
    for index, entry in enumerate(modules):
        label = Path(f"{args.registry}:modules[{index}]")
        try:
            _check_offer(entry, label, source)
        except SystemExit as error:
            raise SystemExit(f"community submission: {error}") from None
        module_id = entry["id"]
        if module_id in seen:
            raise SystemExit(f"community submission: duplicate module id {module_id!r}")
        seen.add(module_id)

    if not args.public_key.is_file():
        raise SystemExit(f"community submission: registry public key {args.public_key} is missing")
    require_p256(str(args.public_key), private=False)
    try:
        verify_signature(document, canonical_registry(document), args.public_key, str(args.registry))
    except SystemExit as error:
        raise SystemExit(f"community submission: child registry signature check failed: {error}") from None

    print(
        f"community submission OK: {source_id} sha256={actual} "
        f"modules={len(modules)} signed-by={args.public_key}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
