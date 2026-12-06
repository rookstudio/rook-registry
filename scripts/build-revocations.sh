#!/usr/bin/env bash
# Write the signed revocation document published as `revocations.json` on the registry branch.
# The document is intentionally empty (`revoked: []`): adding an entry is a deliberate edit followed
# by re-signing, not a side effect of a release. Signing uses the dedicated revocation ECDSA P-256
# key and canonical text from `src/Re.Modules/ModuleRevocation.cs`.
#
# Usage: scripts/build-revocations.sh [--key PEM] [--public-key PEM] [--out PATH]
#        [--issued-at ISO] [--expires-days N]
set -euo pipefail
cd "$(dirname "$0")/.."

key=""
public_key="keys/official-revocation-public.pem"
out="revocations.json"
issued_at=""
expires_days="30"
while [ "$#" -gt 0 ]; do
  case "$1" in
    --key)
      [ "$#" -ge 2 ] || { printf 'build-revocations: --key needs a path\n' >&2; exit 2; }
      key="$2"
      shift 2
      ;;
    --public-key)
      [ "$#" -ge 2 ] || { printf 'build-revocations: --public-key needs a path\n' >&2; exit 2; }
      public_key="$2"
      shift 2
      ;;
    --out)
      [ "$#" -ge 2 ] || { printf 'build-revocations: --out needs a path\n' >&2; exit 2; }
      out="$2"
      shift 2
      ;;
    --issued-at)
      [ "$#" -ge 2 ] || { printf 'build-revocations: --issued-at needs a timestamp\n' >&2; exit 2; }
      issued_at="$2"
      shift 2
      ;;
    --expires-days)
      [ "$#" -ge 2 ] || { printf 'build-revocations: --expires-days needs a number\n' >&2; exit 2; }
      expires_days="$2"
      shift 2
      ;;
    *)
      printf 'build-revocations: unknown argument %s\n' "$1" >&2
      exit 2
      ;;
  esac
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
command -v python3 >/dev/null || { printf 'build-revocations: python3 is required\n' >&2; exit 1; }
command -v openssl >/dev/null || { printf 'build-revocations: openssl is required\n' >&2; exit 1; }

python3 - "$key" "$out" "$issued_at" "$expires_days" <<'PY'
from __future__ import annotations

import base64
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

KIND = "re.module-revocations"
SCHEMA = 1
ALGORITHM = "ecdsa-p256-sha256"

key, out, issued_at, expires_days = sys.argv[1:5]
issued = (
    datetime.fromisoformat(issued_at.replace("Z", "+00:00"))
    if issued_at
    else datetime.now(timezone.utc)
).replace(microsecond=0)
expires = issued + timedelta(days=int(expires_days))


def csharp_timestamp(value: datetime) -> str:
    value = value.astimezone(timezone.utc)
    return value.strftime("%Y-%m-%dT%H:%M:%S") + f".{value.microsecond:06d}0+00:00"


issued_text = csharp_timestamp(issued)
expires_text = csharp_timestamp(expires)
canonical = "\n".join([KIND, str(SCHEMA), issued_text, expires_text]) + "\n"

document = {
    "schemaVersion": SCHEMA,
    "kind": KIND,
    "issuedAt": issued_text,
    "expiresAt": expires_text,
    "revoked": [],
    "signatureAlgorithm": ALGORITHM,
    "signature": None,
}

if key:
    result = subprocess.run(
        ["openssl", "dgst", "-sha256", "-sign", key],
        input=canonical.encode("utf-8"),
        check=False,
        capture_output=True,
    )
    if result.returncode != 0:
        sys.stderr.write(result.stderr.decode("utf-8", "replace"))
        raise SystemExit("openssl signing failed")
    document["signature"] = base64.b64encode(result.stdout).decode("ascii")

Path(out).write_text(json.dumps(document, indent=2) + "\n")
print(f"wrote {out} ({'signed' if key else 'unsigned'}, expires {expires_text})")
PY

if [ -n "$key" ]; then
  printf 'publish it with scripts/release-registry.sh so the registry branch serves %s\n' "$out"
fi
