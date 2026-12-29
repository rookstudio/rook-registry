#!/usr/bin/env python3
"""Shared strict text, timestamp, DER and OpenSSL helpers for registry scripts.

The helpers here define the exact wire formats used by the registries, relays, pack feeds and
revocations: canonical C# UTC timestamps, strict ECDSA P-256 DER/raw conversions and the OpenSSL
command invocations that sign and verify those documents.
"""

from __future__ import annotations

import base64
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit


SOURCE_KEYS = frozenset({
    "id",
    "displayName",
    "publisher",
    "tier",
    "enabled",
    "tags",
    "homepage",
    "registryName",
    "external",
    "url",
    "sha256",
    "developerOnly",
    "channel",
})
SOURCE_TIERS = ("official", "community")


def check_community_source(source: Path, public_key: Path | None) -> None:
    """Check the exact remote document offline, before signing or accepting its route."""
    snapshot = source.with_name("reviewed.json")
    if snapshot.is_symlink() or not snapshot.is_file():
        raise SystemExit(f"{snapshot}: expected a reviewed community registry file")
    command = [
        sys.executable, str(Path(__file__).with_name("check-community-submission.py")),
        "--source", str(source), "--registry", str(snapshot),
    ]
    if public_key is not None:
        command.extend(["--public-key", str(public_key)])
    if subprocess.run(command, check=False).returncode:
        raise SystemExit(f"{source}: community registry review failed")


def has_control(value: str) -> bool:
    return any(ord(character) < 0x20 or ord(character) == 0x7F for character in value)


def source_https_url(value, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise SystemExit(f"{label} must be an absolute https URL")
    if len(value) > 2048:
        raise SystemExit(f"{label} is longer than 2048 characters")
    if any(ord(character) <= 0x20 or ord(character) == 0x7F for character in value):
        raise SystemExit(f"{label} must not contain whitespace or control characters")
    try:
        parts = urlsplit(value)
        host = parts.hostname
        parts.port  # Raises ValueError for an out-of-range or non-numeric port.
    except ValueError:
        raise SystemExit(f"{label} is not a valid https URL") from None
    if parts.scheme != "https" or not host:
        raise SystemExit(f"{label} must be an absolute https URL with a host")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise SystemExit(f"{label} must not carry credentials")
    return value


def source_sha256(value, label: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise SystemExit(f"{label} must be 64 lowercase hexadecimal characters")
    if value == "0" * 64:
        raise SystemExit(f"{label} must not be the all-zero placeholder")
    return value


def relay_text(value, label: str, maximum: int) -> str:
    if not isinstance(value, str):
        raise SystemExit(f"{label} must be a string")
    if len(value) > maximum:
        raise SystemExit(f"{label} is longer than {maximum} characters")
    if has_control(value):
        raise SystemExit(f"{label} contains control characters")
    return value


def relay_url(value, label: str, maximum: int) -> str:
    text = relay_text(value, label, maximum).strip()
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


def registry_text(value, label: str, maximum: int, *, required: bool = False) -> None:
    if value is None:
        if required:
            raise SystemExit(f"{label} is required")
        return
    if not isinstance(value, str) or len(value) > maximum or any(
        character in "\t\r\n" or ord(character) < 0x20 or ord(character) == 0x7F
        for character in value
    ):
        raise SystemExit(f"{label} is not safe text of at most {maximum} characters")
    if required and not value.strip():
        raise SystemExit(f"{label} must not be empty")


def csharp_timestamp(value: datetime, utc_suffix: str = "Z") -> str:
    value = value.astimezone(timezone.utc)
    return value.strftime("%Y-%m-%dT%H:%M:%S") + f".{value.microsecond:06d}0{utc_suffix}"


def canonical_timestamp(value: str) -> str:
    return csharp_timestamp(
        datetime.fromisoformat(value.replace("Z", "+00:00")),
        "+00:00",
    )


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


def canonical_index(
    document: dict,
    *,
    validate_safe_text: bool = False,
    require_sha256: bool = False,
) -> bytes:
    lines = [
        document["kind"],
        str(document["schemaVersion"]),
        document["name"],
        canonical_timestamp(document["issuedAt"]),
        canonical_timestamp(document["expiresAt"]),
    ]
    registries = sorted(document["registries"], key=lambda entry: entry["id"])
    for entry in registries:
        digest = entry.get("sha256")
        values = [
            entry["id"],
            entry["displayName"],
            entry["url"],
            entry["publisher"],
            entry["tier"],
            digest.lower() if require_sha256 else (digest or "").lower(),
            ",".join(sorted(entry.get("tags") or [])),
            entry.get("homepage") or "",
        ]
        if validate_safe_text:
            for value in values:
                if "\t" in value or "\n" in value or "\r" in value:
                    raise SystemExit(f"registry {entry['id']} contains a tab or newline")
        lines.append("\t".join(values))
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


def raw_to_der(signature: bytes, *, length_error: str = "an ES256 signature is 64 bytes") -> bytes:
    if len(signature) != 64:
        raise ValueError(length_error)
    body = (
        _der_encode_integer(int.from_bytes(signature[:32], "big"))
        + _der_encode_integer(int.from_bytes(signature[32:], "big"))
    )
    return b"\x30" + _der_length_bytes(len(body)) + body


def run_openssl(args: list[str], data: bytes | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(args, input=data, check=False, capture_output=True)


def openssl(
    args: list[str],
    data: bytes | None = None,
    *,
    error: str | None = None,
) -> bytes:
    result = run_openssl(args, data)
    if result.returncode != 0:
        sys.stderr.write(result.stderr.decode("utf-8", "replace"))
        raise SystemExit(error or f"openssl failed: {' '.join(args[:2])}")
    return result.stdout


def require_p256(path: str, private: bool) -> None:
    args = ["openssl", "pkey"]
    if not private:
        args.append("-pubin")
    args.extend(["-in", path, "-text", "-noout"])
    text = openssl(args).decode("utf-8", "replace")
    if "prime256v1" not in text and "P-256" not in text:
        raise SystemExit(f"{path} is not an ECDSA P-256 key")


def public_der(path: str, private: bool) -> bytes:
    if private:
        return openssl(["openssl", "pkey", "-in", path, "-pubout", "-outform", "DER"])
    return openssl(["openssl", "pkey", "-pubin", "-in", path, "-outform", "DER"])


def sign(key: str, data: bytes) -> bytes:
    return der_to_raw(openssl(["openssl", "dgst", "-sha256", "-sign", key], data))


def verify_der_signature(
    public_key: str | Path,
    data: bytes,
    signature_der: bytes,
) -> subprocess.CompletedProcess:
    with tempfile.TemporaryDirectory() as directory:
        canonical_path = Path(directory) / "canonical"
        signature_path = Path(directory) / "signature.der"
        canonical_path.write_bytes(data)
        signature_path.write_bytes(signature_der)
        return subprocess.run(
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
            check=False,
            capture_output=True,
        )


def verify(public_key: str, data: bytes, signature: bytes) -> bool:
    result = verify_der_signature(public_key, data, raw_to_der(signature))
    return result.returncode == 0


def decode_base64_strict(text: str) -> bytes:
    return base64.b64decode(text, validate=True)
