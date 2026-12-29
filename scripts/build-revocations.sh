#!/usr/bin/env bash
# Write one signed schema-2 per-domain revocation document (`re.module-revocations`).
#
# The canonical unsigned body is compact canonical JSON in the exact field order emitted by
# `Re.Modules.ModuleRevocationV2`. The ECDSA P-256/SHA-256 signature covers
# `rook.module.revocation.v2\n` followed by that body. A schema-1/document text feed is refused.
#
# Usage: scripts/build-revocations.sh [--key PEM] [--public-key PEM] [--out PATH]
#        [--domain NAME] [--sequence N] [--issued-at ISO] [--expires-days N] [--revoked FILE]
set -euo pipefail
script_dir=$(cd "$(dirname "$0")" && pwd)
cd "$script_dir/.."

key=""
public_key="keys/official-revocation-public.pem"
out="revocations.json"
domain="rook"
sequence="1"
issued_at=""
expires_days="30"
revoked_file=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --key) [ "$#" -ge 2 ] || { printf 'build-revocations: --key needs a path\n' >&2; exit 2; }; key="$2"; shift 2 ;;
    --public-key) [ "$#" -ge 2 ] || { printf 'build-revocations: --public-key needs a path\n' >&2; exit 2; }; public_key="$2"; shift 2 ;;
    --out) [ "$#" -ge 2 ] || { printf 'build-revocations: --out needs a path\n' >&2; exit 2; }; out="$2"; shift 2 ;;
    --domain) [ "$#" -ge 2 ] || { printf 'build-revocations: --domain needs a value\n' >&2; exit 2; }; domain="$2"; shift 2 ;;
    --sequence) [ "$#" -ge 2 ] || { printf 'build-revocations: --sequence needs a number\n' >&2; exit 2; }; sequence="$2"; shift 2 ;;
    --issued-at) [ "$#" -ge 2 ] || { printf 'build-revocations: --issued-at needs a timestamp\n' >&2; exit 2; }; issued_at="$2"; shift 2 ;;
    --expires-days) [ "$#" -ge 2 ] || { printf 'build-revocations: --expires-days needs a number\n' >&2; exit 2; }; expires_days="$2"; shift 2 ;;
    --revoked) [ "$#" -ge 2 ] || { printf 'build-revocations: --revoked needs a path\n' >&2; exit 2; }; revoked_file="$2"; shift 2 ;;
    *) printf 'build-revocations: unknown argument %s\n' "$1" >&2; exit 2 ;;
  esac
done

if [ -n "$revoked_file" ] && [ ! -f "$revoked_file" ]; then
  printf 'build-revocations: revoked list %s is missing\n' "$revoked_file" >&2
  exit 1
fi
for tool in python3 openssl; do
  command -v "$tool" >/dev/null || { printf 'build-revocations: %s is required\n' "$tool" >&2; exit 1; }
done
if [ -n "$key" ]; then
  [ -f "$key" ] && grep -q 'PRIVATE KEY' "$key" || {
    printf 'build-revocations: %s is not a private key\n' "$key" >&2
    exit 1
  }
  [ -f "$public_key" ] || {
    printf 'build-revocations: public key %s is missing\n' "$public_key" >&2
    exit 1
  }
  expected=$(openssl pkey -pubin -in "$public_key" -outform DER | sha256sum | cut -d' ' -f1)
  actual=$(openssl pkey -in "$key" -pubout 2>/dev/null | openssl pkey -pubin -outform DER | sha256sum | cut -d' ' -f1)
  [ "$expected" = "$actual" ] || {
    printf 'build-revocations: %s does not match %s\n' "$key" "$public_key" >&2
    exit 1
  }
fi

PYTHONPATH="$script_dir${PYTHONPATH:+:$PYTHONPATH}" \
python3 - "$key" "$public_key" "$out" "$domain" "$sequence" "$issued_at" "$expires_days" "$revoked_file" <<'PY'
from __future__ import annotations

import base64
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from _registry_common import atomic_write_bytes, csharp_timestamp

key, public_key, out, domain, sequence_text, issued_at, expires_days, revoked_path = sys.argv[1:9]

MAX_DOCUMENT_BYTES = 512 * 1024
MAX_REASON_LENGTH = 512
MAX_ENTRIES = 512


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


if not is_identifier(domain):
    raise SystemExit(f"build-revocations: invalid domain {domain!r}")
try:
    sequence = int(sequence_text)
except ValueError:
    raise SystemExit("build-revocations: sequence must be an integer")
if sequence < 1 or sequence > (1 << 63) - 1:
    raise SystemExit("build-revocations: sequence must be a positive 64-bit integer")
try:
    days = int(expires_days)
except ValueError:
    raise SystemExit("build-revocations: expires-days must be an integer")
if days < 1:
    raise SystemExit("build-revocations: expires-days must be at least 1")
if issued_at:
    parsed = datetime.fromisoformat(issued_at.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    issued = parsed.astimezone(timezone.utc).replace(microsecond=0)
else:
    issued = datetime.now(timezone.utc).replace(microsecond=0)
expires = issued + timedelta(days=days)


def load_revoked(path: str) -> list[dict]:
    if not path:
        return []
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise SystemExit(f"build-revocations: {path}: {error}")
    if isinstance(raw, dict) and isinstance(raw.get("revoked"), list):
        raw = raw["revoked"]
    if not isinstance(raw, list):
        raise SystemExit(f"build-revocations: {path}: revoked must be a JSON array")
    if len(raw) > MAX_ENTRIES:
        raise SystemExit(
            f"build-revocations: {path}: revoked exceeds {MAX_ENTRIES} entries"
        )
    entries = []
    allowed = {"id", "version", "sha256", "reason"}
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise SystemExit(f"build-revocations: {path}: entry {index} must be an object")
        extra = sorted(set(item) - allowed)
        if extra:
            raise SystemExit(f"build-revocations: {path}: entry {index} unknown fields: {', '.join(extra)}")
        entry_id = item.get("id")
        if not is_identifier(entry_id):
            raise SystemExit(f"build-revocations: {path}: entry {index} needs a safe module id")
        reason = item.get("reason")
        if not required_text(reason, MAX_REASON_LENGTH):
            raise SystemExit(
                f"build-revocations: {path}: entry {index} needs a non-empty reason "
                f"of at most {MAX_REASON_LENGTH} characters without control characters"
            )
        entry = {"id": entry_id, "reason": reason}
        version = item.get("version")
        if version is not None:
            if not is_version(version):
                raise SystemExit(f"build-revocations: {path}: entry {index} has an invalid version")
            entry["version"] = version
        digest = item.get("sha256")
        if digest is not None:
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise SystemExit(f"build-revocations: {path}: entry {index} sha256 must be lowercase 64-hex")
            entry["sha256"] = digest
        entries.append(entry)
    entries.sort(key=lambda e: (
        ordinal(e["id"]),
        ordinal(e.get("version", "")),
        ordinal(e.get("sha256", "")),
        ordinal(e["reason"]),
    ))
    for previous, current in zip(entries, entries[1:]):
        if (
            (previous["id"], previous.get("version", ""), previous.get("sha256", ""), previous["reason"])
            == (current["id"], current.get("version", ""), current.get("sha256", ""), current["reason"])
        ):
            raise SystemExit(f"build-revocations: revoked duplicate entry {current['id']}")
    return entries


revoked = load_revoked(revoked_path)
issued_text = csharp_timestamp(issued)
expires_text = csharp_timestamp(expires)
kind = "re.module-revocations"
algorithm = "ecdsa-p256-sha256"

if key:
    public_der = subprocess.run(
        ["openssl", "pkey", "-in", key, "-pubout", "-outform", "DER"],
        check=True, capture_output=True,
    ).stdout
else:
    public_der = subprocess.run(
        ["openssl", "pkey", "-pubin", "-in", public_key, "-outform", "DER"],
        check=True, capture_output=True,
    ).stdout
import hashlib
signer = hashlib.sha256(public_der).hexdigest()

# Build the exact unsigned canonical body emitted by ModuleRevocationV2.EmitDocumentBytes.
# Field order is fixed by that emitter, not by JSON dictionary sorting.
def q(value: str) -> str:
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"))

entries_json = ",".join(
    "{" + f"\"id\":{q(e['id'])},\"reason\":{q(e['reason'])},\"sha256\":{q(e['sha256']) if 'sha256' in e else 'null'},\"version\":{q(e['version']) if 'version' in e else 'null'}" + "}"
    for e in revoked
)
unsigned = (
    "{"
    f"\"domain\":{q(domain)},"
    f"\"expiresAt\":{q(expires_text)},"
    f"\"issuedAt\":{q(issued_text)},"
    f"\"kind\":{q(kind)},"
    f"\"revoked\":[{entries_json}],"
    f"\"schemaVersion\":2,"
    f"\"sequence\":{sequence},"
    f"\"signatureAlgorithm\":{q(algorithm)},"
    f"\"signer\":{q(signer)}"
    "}"
).encode("utf-8")

signature = None
if key:
    result = subprocess.run(
        ["openssl", "dgst", "-sha256", "-sign", key],
        input=b"rook.module.revocation.v2\n" + unsigned,
        check=False, capture_output=True,
    )
    if result.returncode != 0:
        sys.stderr.write(result.stderr.decode("utf-8", "replace"))
        raise SystemExit("build-revocations: openssl signing failed")
    signature = base64.b64encode(result.stdout).decode("ascii")

# Insert signature before signatureAlgorithm, matching ModuleRevocationV2 canonical signed bytes.
if signature is not None:
    full = unsigned.replace(
        f",\"signatureAlgorithm\":{q(algorithm)},\"signer\":{q(signer)}".encode("utf-8"),
        f",\"signature\":{q(signature)},\"signatureAlgorithm\":{q(algorithm)},\"signer\":{q(signer)}".encode("utf-8"),
    )
else:
    full = unsigned.replace(
        f",\"signatureAlgorithm\":{q(algorithm)},\"signer\":{q(signer)}".encode("utf-8"),
        f",\"signature\":null,\"signatureAlgorithm\":{q(algorithm)},\"signer\":{q(signer)}".encode("utf-8"),
    )
if len(full) > MAX_DOCUMENT_BYTES:
    raise SystemExit(
        f"build-revocations: canonical document exceeds the {MAX_DOCUMENT_BYTES}-byte bound"
    )
atomic_write_bytes(out, full)
print(f"wrote {out} (domain {domain}, sequence {sequence}, {'signed' if key else 'unsigned'}, verifies with {signer})")
PY
if [ -n "$key" ]; then
  printf 'publish it with scripts/release-registry.sh so the registry branch serves %s\n' "$out"
fi
