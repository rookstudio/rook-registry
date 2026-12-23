#!/usr/bin/env python3
"""Build the signed netplay relay revocation feed from relays/revoked.json.

The canonical bytes must match `NetplayRelayRevocations.CanonicalBytes` in
`rook-modules/modules/Re.Module.Netplay/NetplayRelayRevocations.cs`: the kind, schema version,
UTC `O` timestamps, then one `revoked=<url>` line per entry in source order. The signature is an
ECDSA P-256/SHA-256 value encoded as the raw 64-byte IEEE-P1363 r||s form in base64url.
"""

from __future__ import annotations

import argparse
import base64
import json
from datetime import timedelta
from pathlib import Path

from _registry_common import (
    csharp_timestamp,
    parse_issued_at,
    public_der,
    relay_url,
    require_p256,
    sign,
    verify,
)

KIND = "rook-relay-revocations"
SCHEMA = 1
MAX_REVOKED = 64
MAX_URL = 512
SIGNATURE_ALGORITHM = "ES256"
SOURCE_KEYS = {"revoked", "ttlDays"}
DEFAULT_TTL_DAYS = 30
MAX_TTL_DAYS = 3650


def load_source(path: Path) -> tuple[list[str], int]:
    try:
        source = json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise SystemExit(f"{path}: {error}") from None
    except ValueError as error:
        raise SystemExit(f"{path}: not valid JSON: {error}") from None
    if not isinstance(source, dict):
        raise SystemExit(f"{path}: the source must be a JSON object")
    unknown = set(source) - SOURCE_KEYS
    if unknown:
        raise SystemExit(f"{path}: unknown field(s): {', '.join(sorted(unknown))}")
    revoked = source.get("revoked")
    if not isinstance(revoked, list):
        raise SystemExit(f"{path}: revoked must be an array")
    if len(revoked) > MAX_REVOKED:
        raise SystemExit(f"{path}: at most {MAX_REVOKED} revoked URLs are allowed")
    ttl = source.get("ttlDays", DEFAULT_TTL_DAYS)
    if isinstance(ttl, bool) or not isinstance(ttl, int) or not 1 <= ttl <= MAX_TTL_DAYS:
        raise SystemExit(f"{path}: ttlDays must be an integer between 1 and {MAX_TTL_DAYS}")

    entries = []
    seen = set()
    for index, entry in enumerate(revoked):
        url = relay_url(entry, f"revoked #{index + 1}", MAX_URL)
        if url in seen:
            raise SystemExit(f"{path}: duplicate revoked URL {url}")
        seen.add(url)
        entries.append(url)
    return entries, ttl


def canonical_bytes(issued_at: str, expires_at: str, revoked: list[str]) -> bytes:
    lines = [
        KIND,
        f"schemaVersion={SCHEMA}",
        f"issuedAt={issued_at}",
        f"expiresAt={expires_at}",
    ]
    for url in revoked:
        lines.append(f"revoked={url}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", default="relays/revoked.json")
    parser.add_argument("--out", default="relay-revocations.json")
    parser.add_argument("--issued-at", default=None)
    parser.add_argument("--expires-days", type=int, default=None,
                        help="Override the source ttlDays for one build")
    parser.add_argument("--key", default=None, help="ECDSA P-256 private key PEM")
    parser.add_argument("--public-key", default=None,
                        help="Public key used to verify the produced signature")
    parser.add_argument("--canonical-out", default=None,
                        help="Write the exact signed canonical bytes to this path")
    args = parser.parse_args()

    revoked, ttl_days = load_source(Path(args.source))
    expires_days = args.expires_days if args.expires_days is not None else ttl_days
    if not 1 <= expires_days <= MAX_TTL_DAYS:
        raise SystemExit(f"--expires-days must be between 1 and {MAX_TTL_DAYS}")
    issued = parse_issued_at(args.issued_at)
    expires = issued + timedelta(days=expires_days)

    document = {
        "kind": KIND,
        "schemaVersion": SCHEMA,
        "issuedAt": csharp_timestamp(issued),
        "expiresAt": csharp_timestamp(expires),
        "revoked": revoked,
        "signatureAlgorithm": SIGNATURE_ALGORITHM,
    }
    canonical = canonical_bytes(document["issuedAt"], document["expiresAt"], revoked)

    if args.key:
        if not args.public_key:
            raise SystemExit("--key requires --public-key so the signature can be verified")
        require_p256(args.key, private=True)
        require_p256(args.public_key, private=False)
        if public_der(args.key, private=True) != public_der(args.public_key, private=False):
            raise SystemExit(f"{args.key} does not match {args.public_key}")
        signature = sign(args.key, canonical)
        if not verify(args.public_key, canonical, signature):
            raise SystemExit("the produced signature does not verify against the public key")
        document["signature"] = base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")
    elif args.public_key:
        raise SystemExit("--public-key requires --key")

    Path(args.out).write_text(
        json.dumps(document, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    if args.canonical_out:
        Path(args.canonical_out).write_bytes(canonical)
    print(f"wrote {args.out} ({len(revoked)} revoked, {'signed' if args.key else 'unsigned'})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
