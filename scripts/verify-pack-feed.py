#!/usr/bin/env python3
"""Verify a signed recipe-pack feed directory.

A feed is a directory, not a package kind: ``index.json`` lists one entry per pack, ``index.sig``
is the base64-encoded DER ECDSA P-256/SHA-256 signature over the exact ``index.json`` bytes, and
every entry names a ``<pack>.json`` document whose SHA-256 is recorded in the index. The launcher
admits the feed through the module publisher keys, so the signature is verified with the official
module public key by default.

The verifier is deliberately strict: a directory that carries files the index does not list, a
symlink, a non-basename entry, an uppercase digest, or a document whose bytes do not match its
digest is refused. Run it before a registry release copies the feed to the ``registry`` branch.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

SCHEMA = 1
MAX_PACKS = 1024
PACK_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?$")
DIGEST = re.compile(r"^[0-9a-f]{64}$")
PACK_FILE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}\.json$")
INDEX_KEYS = {"schema", "packs"}
ENTRY_KEYS = {"id", "version", "sha256", "file"}
REQUIRED_FILES = {"index.json", "index.sig"}


def fail(message: str) -> None:
    print(f"verify-pack-feed: error: {message}", file=sys.stderr)
    raise SystemExit(1)


def safe_name(name: str) -> bool:
    return (
        bool(name)
        and name not in (".", "..")
        and name == os.path.basename(name)
        and "/" not in name
        and "\\" not in name
        and ":" not in name
        and "\0" not in name
    )


def read_regular_file(path: Path, label: str) -> bytes:
    if path.is_symlink():
        fail(f"{label} is a symlink")
    if not path.is_file():
        fail(f"{label} is missing or is not a regular file")
    try:
        return path.read_bytes()
    except OSError as error:
        fail(f"{label} cannot be read: {error}")


def load_index(feed: Path) -> list[dict[str, str]]:
    raw = read_regular_file(feed / "index.json", "index.json")
    try:
        document = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        fail(f"index.json is not valid JSON: {error}")
    if not isinstance(document, dict):
        fail("index.json must be an object")
    keys = set(document)
    if keys != INDEX_KEYS:
        extra = sorted(keys - INDEX_KEYS)
        missing = sorted(INDEX_KEYS - keys)
        detail = []
        if extra:
            detail.append("unexpected " + ", ".join(extra))
        if missing:
            detail.append("missing " + ", ".join(missing))
        fail("index.json has " + " and ".join(detail))
    if (
        not isinstance(document["schema"], int)
        or isinstance(document["schema"], bool)
        or document["schema"] != SCHEMA
    ):
        fail(f"index.json schema must be {SCHEMA}")
    packs = document["packs"]
    if not isinstance(packs, list) or not packs:
        fail("index.json packs must be a non-empty array")
    if len(packs) > MAX_PACKS:
        fail(f"index.json lists more than {MAX_PACKS} packs")

    entries: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    seen_files: set[str] = set()
    for position, entry in enumerate(packs):
        where = f"index.json packs[{position}]"
        if not isinstance(entry, dict):
            fail(f"{where} must be an object")
        keys = set(entry)
        if keys != ENTRY_KEYS:
            extra = sorted(keys - ENTRY_KEYS)
            missing = sorted(ENTRY_KEYS - keys)
            detail = []
            if extra:
                detail.append("unexpected " + ", ".join(extra))
            if missing:
                detail.append("missing " + ", ".join(missing))
            fail(f"{where} has " + " and ".join(detail))
        pack_id = entry["id"]
        version = entry["version"]
        digest = entry["sha256"]
        name = entry["file"]
        if not isinstance(pack_id, str) or not PACK_ID.fullmatch(pack_id):
            fail(f"{where} id is not a lowercase pack id")
        if pack_id in seen_ids:
            fail(f"{where} repeats pack id {pack_id!r}")
        if not isinstance(version, str) or not VERSION.fullmatch(version):
            fail(f"{where} version is not semantic version text")
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
            fail(f"{where} sha256 must be 64 lowercase hex characters")
        if not isinstance(name, str) or not PACK_FILE.fullmatch(name):
            fail(f"{where} file is not a safe pack basename")
        if name != f"{pack_id}.json":
            fail(f"{where} file {name!r} must be {pack_id}.json")
        if name in REQUIRED_FILES:
            fail(f"{where} file {name!r} collides with a reserved feed file")
        if name in seen_files:
            fail(f"{where} repeats pack file {name!r}")
        seen_ids.add(pack_id)
        seen_files.add(name)
        entries.append(
            {"id": pack_id, "version": version, "sha256": digest, "file": name}
        )
    return entries


def list_feed(feed: Path) -> set[str]:
    names: set[str] = set()
    try:
        entries = list(os.scandir(feed))
    except OSError as error:
        fail(f"{feed} cannot be listed: {error}")
    for entry in entries:
        name = entry.name
        if not safe_name(name):
            fail(f"feed contains an unsafe entry name {name!r}")
        if entry.is_symlink():
            fail(f"feed entry {name} is a symlink")
        if not entry.is_file():
            fail(f"feed entry {name} is not a regular file")
        names.add(name)
    return names


def verify_pack(feed: Path, entry: dict[str, str]) -> None:
    name = entry["file"]
    raw = read_regular_file(feed / name, name)
    try:
        document = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        fail(f"{name} is not valid JSON: {error}")
    if not isinstance(document, dict):
        fail(f"{name} must be an object")
    if document.get("id") != entry["id"]:
        fail(f"{name} id does not match the index entry")
    if document.get("version") != entry["version"]:
        fail(f"{name} version does not match the index entry")
    game = document.get("game")
    if isinstance(game, dict) and game.get("storageKey") != entry["id"]:
        fail(f"{name} storageKey must equal the pack id")
    digest = hashlib.sha256(raw).hexdigest()
    if digest != entry["sha256"]:
        fail(f"{name} digest does not match index.json")


def verify_signature(feed: Path, public_key: Path) -> None:
    signature_path = feed / "index.sig"
    if signature_path.is_symlink():
        fail("index.sig is a symlink")
    if not signature_path.is_file():
        fail("index.sig is missing")
    try:
        text = signature_path.read_text(encoding="ascii")
    except (OSError, UnicodeDecodeError) as error:
        fail(f"index.sig is not ASCII base64: {error}")
    stripped = text.strip()
    if not stripped:
        fail("index.sig is empty")
    if any(character.isspace() for character in stripped):
        fail("index.sig is not a single base64 value")
    try:
        signature = base64.b64decode(stripped, validate=True)
    except (ValueError, binascii.Error) as error:
        fail(f"index.sig is not valid base64: {error}")
    if not signature:
        fail("index.sig decodes to an empty signature")
    if not public_key.is_file():
        fail(f"public key {public_key} is missing")
    with tempfile.TemporaryDirectory() as directory:
        signature_file = Path(directory) / "index.sig.der"
        signature_file.write_bytes(signature)
        result = subprocess.run(
            [
                "openssl",
                "dgst",
                "-sha256",
                "-verify",
                str(public_key),
                "-signature",
                str(signature_file),
                str(feed / "index.json"),
            ],
            capture_output=True,
        )
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip()
        fail(f"index.sig does not verify over the exact index bytes{': ' + detail if detail else ''}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Verify a signed recipe-pack feed directory."
    )
    parser.add_argument("--feed", type=Path, required=True, help="feed directory")
    parser.add_argument(
        "--public-key",
        type=Path,
        default=Path("keys/official-module-public.pem"),
        help="module publisher public key in PEM form",
    )
    args = parser.parse_args()

    if not args.feed.is_dir():
        fail(f"{args.feed} is not a feed directory")
    if args.feed.is_symlink():
        fail(f"{args.feed} is a symlink")

    entries = load_index(args.feed)
    listed = list_feed(args.feed)
    expected = set(REQUIRED_FILES)
    expected.update(entry["file"] for entry in entries)
    missing = sorted(expected - listed)
    extra = sorted(listed - expected)
    if missing:
        fail("feed is missing " + ", ".join(missing))
    if extra:
        fail("feed contains unlisted files " + ", ".join(extra))

    for entry in entries:
        verify_pack(args.feed, entry)
    verify_signature(args.feed, args.public_key)

    print(f"VERIFY PACK FEED OK ({len(entries)} packs)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
