#!/usr/bin/env python3
"""Build the signed netplay relay directory from relays/source.json.

The canonical bytes must match `NetplayRelayDirectory.CanonicalBytes` in
`rook-modules/modules/Re.Module.Netplay/NetplayRelayDirectory.cs`: the kind, schema version,
UTC `O` timestamps, then every relay's url/region/contact in source order. The signature is an
ECDSA P-256/SHA-256 value encoded as the raw 64-byte IEEE-P1363 r||s form in base64url.
"""

from __future__ import annotations

import argparse
import base64
import json
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

KIND = "rook-relay-directory"
SCHEMA = 1
MAX_RELAYS = 16
MAX_LABEL = 64
MAX_URL = 512
SIGNATURE_ALGORITHM = "ES256"
SOURCE_KEYS = {"relays", "ttlDays"}
ENTRY_KEYS = {"url", "region", "contact"}
DEFAULT_TTL_DAYS = 30
MAX_TTL_DAYS = 3650


def _has_control(value: str) -> bool:
    return any(ord(character) < 0x20 or ord(character) == 0x7F for character in value)


def _text(value, label: str, maximum: int) -> str:
    if not isinstance(value, str):
        raise SystemExit(f"{label} must be a string")
    if len(value) > maximum:
        raise SystemExit(f"{label} is longer than {maximum} characters")
    if _has_control(value):
        raise SystemExit(f"{label} contains control characters")
    return value


def _relay_url(value, label: str) -> str:
    text = _text(value, label, MAX_URL).strip()
    if not text:
        raise SystemExit(f"{label} is empty")
    if any(ord(character) <= 0x20 or ord(character) == 0x7F for character in text):
        raise SystemExit(f"{label} contains whitespace or control characters")
    try:
        parts = urlsplit(text)
        host = parts.hostname
        parts.port  # Raises ValueError for an out-of-range or non-numeric port.
    except ValueError:
        raise SystemExit(f"{label} is not a valid URL") from None
    if parts.scheme not in ("http", "https") or not host:
        raise SystemExit(f"{label} must be an absolute http or https URL with a host")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise SystemExit(f"{label} must not carry credentials")
    return text


def _relay_entry(entry, index: int) -> dict:
    label = f"relay #{index + 1}"
    if not isinstance(entry, dict):
        raise SystemExit(f"{label} must be an object")
    unknown = set(entry) - ENTRY_KEYS
    if unknown:
        raise SystemExit(f"{label} has unknown field(s): {', '.join(sorted(unknown))}")
    if "url" not in entry:
        raise SystemExit(f"{label} needs a url")
    relay = {"url": _relay_url(entry["url"], f"{label} url")}
    for key in ("region", "contact"):
        if key in entry:
            value = _text(entry[key], f"{label} {key}", MAX_LABEL)
            if value:
                relay[key] = value
    return relay


def load_source(path: Path) -> tuple[list[dict], int]:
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
    relays = source.get("relays")
    if not isinstance(relays, list):
        raise SystemExit(f"{path}: relays must be an array")
    if len(relays) > MAX_RELAYS:
        raise SystemExit(f"{path}: at most {MAX_RELAYS} relays are allowed")
    ttl = source.get("ttlDays", DEFAULT_TTL_DAYS)
    if isinstance(ttl, bool) or not isinstance(ttl, int) or not 1 <= ttl <= MAX_TTL_DAYS:
        raise SystemExit(f"{path}: ttlDays must be an integer between 1 and {MAX_TTL_DAYS}")

    entries = []
    seen = set()
    for index, entry in enumerate(relays):
        relay = _relay_entry(entry, index)
        if relay["url"] in seen:
            raise SystemExit(f"{path}: duplicate relay URL {relay['url']}")
        seen.add(relay["url"])
        entries.append(relay)
    return entries, ttl


def csharp_timestamp(value: datetime) -> str:
    value = value.astimezone(timezone.utc)
    return value.strftime("%Y-%m-%dT%H:%M:%S") + f".{value.microsecond:06d}0Z"


def canonical_bytes(issued_at: str, expires_at: str, relays: list[dict]) -> bytes:
    lines = [
        KIND,
        f"schemaVersion={SCHEMA}",
        f"issuedAt={issued_at}",
        f"expiresAt={expires_at}",
    ]
    for relay in relays:
        lines.append(f"relay={relay['url']}")
        lines.append(f"region={relay.get('region', '')}")
        lines.append(f"contact={relay.get('contact', '')}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def _der_length(data: bytes, offset: int) -> tuple[int, int]:
    if offset >= len(data):
        raise ValueError("truncated DER length")
    first = data[offset]
    offset += 1
    if first < 0x80:
        return first, offset
    count = first & 0x7F
    if count == 0 or count > 2 or offset + count > len(data):
        raise ValueError("unsupported DER length")
    length = int.from_bytes(data[offset:offset + count], "big")
    if length < 0x80:
        raise ValueError("non-minimal DER length")
    return length, offset + count


def _der_integer(data: bytes, offset: int) -> tuple[int, int]:
    if offset >= len(data) or data[offset] != 0x02:
        raise ValueError("expected a DER INTEGER")
    length, offset = _der_length(data, offset + 1)
    end = offset + length
    if length == 0 or end > len(data):
        raise ValueError("truncated DER INTEGER")
    if data[offset] & 0x80:
        raise ValueError("negative DER INTEGER")
    return int.from_bytes(data[offset:end], "big"), end


def der_to_raw(signature: bytes) -> bytes:
    if len(signature) < 2 or signature[0] != 0x30:
        raise ValueError("expected a DER SEQUENCE")
    length, offset = _der_length(signature, 1)
    end = offset + length
    if end != len(signature):
        raise ValueError("DER SEQUENCE length does not match the signature")
    r, offset = _der_integer(signature, offset)
    s, offset = _der_integer(signature, offset)
    if offset != end or r >= 1 << 256 or s >= 1 << 256:
        raise ValueError("the signature is not a P-256 DER value")
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def _der_length_bytes(length: int) -> bytes:
    if length < 0x80:
        return bytes([length])
    encoded = length.to_bytes((length.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(encoded)]) + encoded


def _der_encode_integer(value: int) -> bytes:
    encoded = value.to_bytes(max(1, (value.bit_length() + 7) // 8), "big")
    if encoded[0] & 0x80:
        encoded = b"\x00" + encoded
    return b"\x02" + _der_length_bytes(len(encoded)) + encoded


def raw_to_der(signature: bytes) -> bytes:
    if len(signature) != 64:
        raise ValueError("an ES256 signature is 64 bytes")
    body = (
        _der_encode_integer(int.from_bytes(signature[:32], "big"))
        + _der_encode_integer(int.from_bytes(signature[32:], "big"))
    )
    return b"\x30" + _der_length_bytes(len(body)) + body


def _openssl(args: list[str], data: bytes | None = None) -> bytes:
    result = subprocess.run(args, input=data, check=False, capture_output=True)
    if result.returncode != 0:
        sys.stderr.write(result.stderr.decode("utf-8", "replace"))
        raise SystemExit(f"openssl failed: {' '.join(args[:2])}")
    return result.stdout


def require_p256(path: str, private: bool) -> None:
    args = ["openssl", "pkey"]
    if not private:
        args.append("-pubin")
    args.extend(["-in", path, "-text", "-noout"])
    text = _openssl(args).decode("utf-8", "replace")
    if "prime256v1" not in text and "P-256" not in text:
        raise SystemExit(f"{path} is not an ECDSA P-256 key")


def public_der(path: str, private: bool) -> bytes:
    if private:
        return _openssl(["openssl", "pkey", "-in", path, "-pubout", "-outform", "DER"])
    return _openssl(["openssl", "pkey", "-pubin", "-in", path, "-outform", "DER"])


def sign(key: str, data: bytes) -> bytes:
    return der_to_raw(_openssl(["openssl", "dgst", "-sha256", "-sign", key], data))


def verify(public_key: str, data: bytes, signature: bytes) -> bool:
    with tempfile.TemporaryDirectory() as directory:
        canonical_path = Path(directory) / "canonical"
        signature_path = Path(directory) / "signature.der"
        canonical_path.write_bytes(data)
        signature_path.write_bytes(raw_to_der(signature))
        result = subprocess.run(
            ["openssl", "dgst", "-sha256", "-verify", public_key,
             "-signature", str(signature_path), str(canonical_path)],
            check=False,
            capture_output=True,
        )
        return result.returncode == 0


def parse_issued_at(text: str | None) -> datetime:
    if text is None:
        return datetime.now(timezone.utc).replace(microsecond=0)
    try:
        value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise SystemExit(f"--issued-at {text!r} is not an ISO-8601 timestamp") from None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).replace(microsecond=0)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", default="relays/source.json")
    parser.add_argument("--out", default="relays.json")
    parser.add_argument("--issued-at", default=None)
    parser.add_argument("--expires-days", type=int, default=None,
                        help="Override the source ttlDays for one build")
    parser.add_argument("--key", default=None, help="ECDSA P-256 private key PEM")
    parser.add_argument("--public-key", default=None,
                        help="Public key used to verify the produced signature")
    parser.add_argument("--canonical-out", default=None,
                        help="Write the exact signed canonical bytes to this path")
    args = parser.parse_args()

    relays, ttl_days = load_source(Path(args.source))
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
        "relays": relays,
        "signatureAlgorithm": SIGNATURE_ALGORITHM,
    }
    canonical = canonical_bytes(document["issuedAt"], document["expiresAt"], relays)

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
    print(f"wrote {args.out} ({len(relays)} relays, {'signed' if args.key else 'unsigned'})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
