#!/usr/bin/env python3
"""Verify one canonical schema-2 per-domain revocation document and its ECDSA P-256 signature.

Usage: verify-revocation-v2.py <document.json> <revocation-public-key.pem>
Exit 0 only when the exact canonical unsigned body matches, the signer fingerprint matches the
public key, and the signature over `rook.module.revocation.v2\\n` + unsigned body verifies.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone

PATH, PUBLIC_KEY = sys.argv[1:3]
ALGORITHM = "ecdsa-p256-sha256"
KIND = "re.module-revocations"

def fail(message: str) -> None:
    sys.stderr.write(f"verify-revocation-v2: {message}\n")
    raise SystemExit(1)

try:
    raw = open(PATH, "rb").read()
    document = json.loads(raw.decode("utf-8"))
except (OSError, UnicodeDecodeError, ValueError) as error:
    fail(str(error))
if not isinstance(document, dict):
    fail("root must be an object")
expected = ["domain", "expiresAt", "issuedAt", "kind", "revoked", "schemaVersion", "sequence", "signature", "signatureAlgorithm", "signer"]
if list(document) != expected:
    fail("fields must be exactly canonical order: " + ", ".join(expected))
if document["schemaVersion"] != 2 or isinstance(document["schemaVersion"], bool):
    fail("schemaVersion must be 2")
if document["kind"] != KIND:
    fail("wrong kind")
domain = document["domain"]
if not isinstance(domain, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,127}", domain):
    fail("invalid domain")
sequence = document["sequence"]
if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 1:
    fail("sequence must be a positive integer")
if document["signatureAlgorithm"] != ALGORITHM:
    fail("unsupported signatureAlgorithm")
signer = document["signer"]
if not isinstance(signer, str) or not re.fullmatch(r"[0-9a-f]{64}", signer):
    fail("signer must be lowercase 64-hex SHA-256")
signature = document["signature"]
if not isinstance(signature, str) or not signature:
    fail("signature is required for schema 2")

def parse_timestamp(value):
    if not isinstance(value, str):
        fail("issuedAt/expiresAt must be strings")
    match = re.fullmatch(r"(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2}:\d{2})\.(\d{7})Z", value)
    if not match:
        fail(f"invalid canonical timestamp {value!r}")
    try:
        return datetime.fromisoformat(f"{match.group(1)}T{match.group(2)}.{match.group(3)}").replace(tzinfo=timezone.utc)
    except ValueError:
        fail(f"invalid canonical timestamp {value!r}")

issued = parse_timestamp(document["issuedAt"])
expires = parse_timestamp(document["expiresAt"])
if expires <= issued:
    fail("expiresAt must be after issuedAt")

revoked = document["revoked"]
if not isinstance(revoked, list):
    fail("revoked must be an array")
if len(revoked) > 512:
    fail("revoked exceeds 512 entries")
allowed_entry = {"id", "reason", "sha256", "version"}
previous = None
for item in revoked:
    if not isinstance(item, dict) or set(item) != allowed_entry:
        fail("each revoked entry must carry exactly id, reason, sha256 and version")
    if not isinstance(item["id"], str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,127}", item["id"]):
        fail("invalid revoked id")
    if not isinstance(item["reason"], str) or not item["reason"].strip() or len(item["reason"]) > 512 or any(ord(c) < 0x20 or c == "\x7f" for c in item["reason"]):
        fail("invalid revoked reason")
    if item["version"] is not None and (not isinstance(item["version"], str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?", item["version"])):
        fail("invalid revoked version")
    if item["sha256"] is not None and (not isinstance(item["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", item["sha256"])):
        fail("invalid revoked sha256")
    key = (item["id"], item["version"] or "", item["sha256"] or "", item["reason"])
    if previous is not None and key <= previous:
        fail("revoked entries are not in canonical sorted unique order")
    previous = key

def q(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

def body_parts() -> tuple[bytes, bytes]:
    entries = ",".join(
        "{" + f"\"id\":{q(e['id'])},\"reason\":{q(e['reason'])},\"sha256\":{q(e['sha256']) if e['sha256'] is not None else 'null'},\"version\":{q(e['version']) if e['version'] is not None else 'null'}" + "}"
        for e in revoked
    )
    head = (
        "{"
        f"\"domain\":{q(domain)},"
        f"\"expiresAt\":{q(document['expiresAt'])},"
        f"\"issuedAt\":{q(document['issuedAt'])},"
        f"\"kind\":{q(KIND)},"
        f"\"revoked\":[{entries}],"
        f"\"schemaVersion\":2,"
        f"\"sequence\":{sequence}"
    ).encode("utf-8")
    tail = f",\"signatureAlgorithm\":{q(ALGORITHM)},\"signer\":{q(signer)}}}".encode("utf-8")
    return head, tail

head, tail = body_parts()
unsigned = head + tail
full = head + f",\"signature\":{q(signature)}".encode("utf-8") + tail
if raw != full:
    fail("JSON bytes are not the exact canonical schema-2 document")

public_der = subprocess.run(
    ["openssl", "pkey", "-pubin", "-in", PUBLIC_KEY, "-outform", "DER"],
    capture_output=True,
)
if public_der.returncode != 0:
    fail("cannot read public key")
fingerprint = hashlib.sha256(public_der.stdout).hexdigest()
if fingerprint != signer:
    fail(f"signer {signer} does not match public key fingerprint {fingerprint}")
try:
    decoded = base64.b64decode(signature, validate=True)
except ValueError as error:
    fail(f"signature is not valid base64: {error}")
with tempfile.NamedTemporaryFile(delete=False) as canonical:
    canonical.write(b"rook.module.revocation.v2\n" + unsigned)
    canonical_path = canonical.name
with tempfile.NamedTemporaryFile(delete=False) as sig:
    sig.write(decoded)
    sig_path = sig.name
try:
    result = subprocess.run(
        ["openssl", "dgst", "-sha256", "-verify", PUBLIC_KEY, "-signature", sig_path, canonical_path],
        capture_output=True,
    )
    if result.returncode != 0:
        fail("signature verification failed")
finally:
    os.unlink(canonical_path)
    os.unlink(sig_path)
print(f"verify-revocation-v2: domain {domain} sequence {sequence} OK")
