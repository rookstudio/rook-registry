#!/usr/bin/env python3
"""Verify one canonical schema-2 per-domain revocation document and its ECDSA P-256 signature.

Usage: verify-revocation-v2.py <document.json> <revocation-public-key.pem>
Exit 0 only when the exact canonical unsigned body matches, the signer fingerprint matches the
public key, and the signature over `rook.module.revocation.v2\\n` + unsigned body verifies.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import sys
from datetime import datetime, timezone

from _registry_common import decode_base64_strict, run_openssl, verify_der_signature

PATH, PUBLIC_KEY = sys.argv[1:3]
ALGORITHM = "ecdsa-p256-sha256"
KIND = "re.module-revocations"
MAX_DOCUMENT_BYTES = 512 * 1024
MAX_REASON_LENGTH = 512
MAX_SIGNATURE_LENGTH = 512
MAX_ENTRIES = 512

def fail(message: str) -> None:
    sys.stderr.write(f"verify-revocation-v2: {message}\n")
    raise SystemExit(1)


def is_identifier(value: str, maximum: int = 128) -> bool:
    if not isinstance(value, str) or not value or len(value) > maximum:
        return False
    if not ("a" <= value[0] <= "z"):
        return False
    after_separator = False
    for character in value[1:]:
        if ("a" <= character <= "z") or ("0" <= character <= "9"):
            after_separator = False
        elif character in "./-":
            if after_separator:
                return False
            after_separator = True
        else:
            return False
    return not after_separator


def is_version(value: str) -> bool:
    return (
        isinstance(value, str)
        and len(value) <= 64
        and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?", value) is not None
    )


def required_text(value: str, maximum: int) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    if len(value.encode("utf-16-be")) // 2 > maximum:
        return False
    return not any(ord(character) < 0x20 or 0x7F <= ord(character) <= 0x9F for character in value)


def ordinal(value: str) -> bytes:
    return value.encode("utf-16-be")

try:
    raw = open(PATH, "rb").read()
    if len(raw) > MAX_DOCUMENT_BYTES:
        fail(f"document exceeds the {MAX_DOCUMENT_BYTES}-byte bound")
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
if not is_identifier(domain):
    fail("invalid domain")
sequence = document["sequence"]
if isinstance(sequence, bool) or not isinstance(sequence, int) or not 1 <= sequence <= (1 << 63) - 1:
    fail("sequence must be a positive 64-bit integer")
if document["signatureAlgorithm"] != ALGORITHM:
    fail("unsupported signatureAlgorithm")
signer = document["signer"]
if not isinstance(signer, str) or not re.fullmatch(r"[0-9a-f]{64}", signer):
    fail("signer must be lowercase 64-hex SHA-256")
signature = document["signature"]
if not isinstance(signature, str) or not signature:
    fail("signature is required for schema 2")
if len(signature) > MAX_SIGNATURE_LENGTH:
    fail("signature exceeds the 512-character bound")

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
if len(revoked) > MAX_ENTRIES:
    fail(f"revoked exceeds {MAX_ENTRIES} entries")
allowed_entry = {"id", "reason", "sha256", "version"}
previous = None
for item in revoked:
    if not isinstance(item, dict) or set(item) != allowed_entry:
        fail("each revoked entry must carry exactly id, reason, sha256 and version")
    if not is_identifier(item["id"]):
        fail("invalid revoked id")
    if not required_text(item["reason"], MAX_REASON_LENGTH):
        fail("invalid revoked reason")
    if item["version"] is not None and not is_version(item["version"]):
        fail("invalid revoked version")
    if item["sha256"] is not None and (not isinstance(item["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", item["sha256"])):
        fail("invalid revoked sha256")
    key = (
        ordinal(item["id"]),
        ordinal(item["version"] or ""),
        ordinal(item["sha256"] or ""),
        ordinal(item["reason"]),
    )
    if previous is not None and key <= previous:
        fail("revoked entries are not in canonical sorted unique order")
    previous = key

def q(value):
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"))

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

public_der_result = run_openssl(
    ["openssl", "pkey", "-pubin", "-in", PUBLIC_KEY, "-outform", "DER"],
)
if public_der_result.returncode != 0:
    fail("cannot read public key")
fingerprint = hashlib.sha256(public_der_result.stdout).hexdigest()
if fingerprint != signer:
    fail(f"signer {signer} does not match public key fingerprint {fingerprint}")
try:
    decoded = decode_base64_strict(signature)
except (ValueError, binascii.Error) as error:
    fail(f"signature is not valid base64: {error}")
if base64.b64encode(decoded).decode("ascii") != signature:
    fail("signature is not canonical base64")
result = verify_der_signature(
    PUBLIC_KEY,
    b"rook.module.revocation.v2\n" + unsigned,
    decoded,
)
if result.returncode != 0:
    fail("signature verification failed")
print(f"verify-revocation-v2: domain {domain} sequence {sequence} OK")
