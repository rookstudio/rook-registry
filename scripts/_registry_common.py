#!/usr/bin/env python3
"""Shared strict text, timestamp, DER and OpenSSL helpers for registry scripts.

The helpers here define the exact wire formats used by the registries, relays, pack feeds and
revocations: canonical C# UTC timestamps, strict ECDSA P-256 DER/raw conversions and the OpenSSL
command invocations that sign and verify those documents.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import shutil
import stat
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

REGISTRY_KIND = "re.module-registry"
REGISTRY_SCHEMA = 3
REGISTRY_INDEX_KIND = "re.module-registry-index"
REGISTRY_INDEX_SCHEMA = 2
REGISTRY_ALGORITHM = "ecdsa-p256-sha256"

SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
TAG = re.compile(r"^[a-z][a-z0-9.-]{0,31}$")
TRIGGER = re.compile(r"^[a-z][a-z0-9-]*(?::[a-z][a-z0-9-]*)+$")
TRIGGERS = (
    "app-installed:discord",
    "app-installed:epic",
    "app-installed:steam",
)
MAX_TRIGGERS = 8
MAX_TRIGGER_LENGTH = 64
SHA256 = re.compile(r"^[0-9A-Fa-f]{64}$")
LOWERCASE_SHA256 = re.compile(r"^[0-9a-f]{64}$")
VERSION = re.compile(
    r"^[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?:\+[0-9A-Za-z.-]+)?$"
)
ENTRY_KEYS = {
    "id", "version", "kind", "displayName", "summary", "package", "optional",
    "default", "group", "minHostApi", "dependencies", "tags", "homepage",
    "source", "license", "platforms", "triggers", "project", "projectMedia",
}
KINDS = ("game", "extension", "assets")
PLATFORMS = ("linux", "windows", "macos", "freebsd", "android", "ios")
PROJECT_TEXT = {"name": 100, "summary": 400, "organization": 100, "publisher": 100}
PROJECT_LINKS = ("homepage", "source", "support", "community")
PROJECT_KEYS = {"id", "credits", "maintenance", "logo", "gallery", *PROJECT_TEXT, *PROJECT_LINKS}
IMAGE_LIMIT = 8 * 1024 * 1024
UNSAFE_PROJECT_TEXT = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ud800-\udfff]"
)
_PROJECT_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_IMAGE_PART = re.compile(r"[A-Za-z0-9._-]{1,100}")


def _default_file_mode() -> int:
    mask = os.umask(0)
    os.umask(mask)
    return 0o666 & ~mask


def _fsync_directory(directory: Path) -> None:
    try:
        descriptor = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


def atomic_replace(temporary: str | Path, path: str | Path) -> Path:
    """Fsync a same-directory temporary file and atomically replace *path* with it."""
    source = Path(temporary)
    target = Path(path)
    try:
        info = target.lstat()
        mode = stat.S_IMODE(info.st_mode) if stat.S_ISREG(info.st_mode) else _default_file_mode()
    except OSError:
        mode = _default_file_mode()
    with source.open("rb") as handle:
        os.fsync(handle.fileno())
    os.chmod(source, mode)
    os.replace(source, target)
    _fsync_directory(target.parent)
    return target


def atomic_write_bytes(path: str | Path, data: bytes) -> Path:
    target = Path(path)
    descriptor, name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
        return atomic_replace(temporary, target)
    except BaseException:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        raise


def atomic_write_text(path: str | Path, text: str, *, encoding: str = "utf-8") -> Path:
    return atomic_write_bytes(path, text.encode(encoding))


def atomic_write_json(
    path: str | Path,
    document: object,
    *,
    indent: int | None = 2,
    ensure_ascii: bool = False,
) -> Path:
    return atomic_write_text(path, json.dumps(document, indent=indent, ensure_ascii=ensure_ascii) + "\n")


def atomic_copy_file(source: str | Path, path: str | Path, *, chunk_size: int = 1 << 20) -> Path:
    target = Path(path)
    with open(source, "rb") as src:
        descriptor, name = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
        )
        temporary = Path(name)
        try:
            with os.fdopen(descriptor, "wb") as dest:
                shutil.copyfileobj(src, dest, chunk_size)
                dest.flush()
            return atomic_replace(temporary, target)
        except BaseException:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
            raise


def sha256_file(path: str | Path, *, chunk_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def project_text(value, limit: int) -> bool:
    if not isinstance(value, str) or not 1 <= len(value) <= limit:
        return False
    if value[0].isspace() or value[-1].isspace() or UNSAFE_PROJECT_TEXT.search(value):
        return False
    # The host measures UTF-16 code units, not Unicode scalars.
    return len(value) * 2 <= limit or len(value) + sum(ord(c) > 0xffff for c in value) <= limit


def project_link(value) -> bool:
    if not project_text(value, 512) or "\\" in value or any(c.isspace() for c in value):
        return False
    try:
        parts = urlsplit(value)
        parts.port  # Reject non-numeric and out-of-range ports.
        return parts.scheme == "https" and bool(parts.hostname) and "@" not in parts.netloc
    except ValueError:
        return False


def image_path(value) -> bool:
    return (isinstance(value, str) and len(value) <= 260
            and all(part not in (".", "..") and _IMAGE_PART.fullmatch(part)
                    for part in value.split("/"))
            and value.lower().endswith((".png", ".jpg", ".jpeg", ".webp")))


def project_images(project: dict) -> set[str]:
    paths = set(project.get("gallery", []))
    if "logo" in project:
        paths.add(project["logo"])
    return paths


def project_error(project) -> str | None:
    if not isinstance(project, dict) or project.keys() - PROJECT_KEYS:
        return "project must be an object with only known fields"
    identifier = project.get("id")
    if not isinstance(identifier, str) or not _PROJECT_ID.fullmatch(identifier):
        return "project.id must be a lower-case project identifier of 1..64 characters"
    for key, limit in PROJECT_TEXT.items():
        if (key == "name" or key in project) and not project_text(project.get(key), limit):
            return f"project.{key} must be trimmed, safe text of 1..{limit} characters"
    if "credits" in project:
        credits = project["credits"]
        if not isinstance(credits, list) or not 1 <= len(credits) <= 16:
            return "project.credits must be an array of 1..16 credits"
        for i, credit in enumerate(credits):
            if (not isinstance(credit, dict) or credit.keys() != {"name", "role"}
                    or not project_text(credit["name"], 100) or not project_text(credit["role"], 60)):
                return f"project.credits[{i}] requires only a name (1..100) and role (1..60)"
    for key in PROJECT_LINKS:
        if key in project and not project_link(project[key]):
            return f"project.{key} must be an absolute HTTPS URL without credentials, at most 512 characters"
    if "maintenance" in project and project["maintenance"] not in (
        "active", "stable", "experimental", "seeking-maintainers", "archived"
    ):
        return "project.maintenance is not a recognized status"
    if "logo" in project and not image_path(project["logo"]):
        return "project.logo must be a relative PNG, JPEG or WebP path"
    if "gallery" in project:
        gallery = project["gallery"]
        if (not isinstance(gallery, list) or not 1 <= len(gallery) <= 8
                or not all(image_path(image) for image in gallery)
                or len(set(image.lower() for image in gallery)) != len(gallery)):
            return "project.gallery requires 1..8 distinct relative PNG, JPEG or WebP paths"
    return None


def version_range_error(value) -> str | None:
    if not isinstance(value, str):
        return "must be a string"
    text = value.strip()
    if not text or text == "*":
        return None
    for token in text.replace(",", " ").split():
        operator = ""
        for prefix in (">=", "<=", "==", ">", "<", "=", "^", "~"):
            if token.startswith(prefix):
                operator = prefix
                break
        version = token[len(operator):]
        if not VERSION.fullmatch(version):
            return f"contains an invalid version range token '{token}'"
    return None


def validate_module_entry(entry: dict, path: Path) -> None:
    if not isinstance(entry, dict):
        raise SystemExit(f"{path}: module entry must be an object")
    unknown = set(entry) - ENTRY_KEYS
    if unknown:
        raise SystemExit(f"{path}: unknown module field(s): {', '.join(sorted(unknown))}")
    if not isinstance(entry.get("id"), str) or not SAFE_ID.fullmatch(entry["id"]):
        raise SystemExit(f"{path}: id is not a safe module id")
    if not isinstance(entry.get("version"), str) or not VERSION.fullmatch(entry["version"]):
        raise SystemExit(f"{path}: version is not a semantic version")
    if entry.get("kind") not in KINDS:
        raise SystemExit(f"{path}: kind must be game, extension or assets")
    registry_text(entry.get("displayName"), f"{path}: displayName", 120, required=True)
    registry_text(entry.get("summary"), f"{path}: summary", 512, required=True)
    # The signed index pins the full child document; project is not a v3 signature column.
    if "project" in entry and (problem := project_error(entry["project"])):
        raise SystemExit(f"{path}: {problem}")
    images = project_images(entry.get("project", {}))
    if images or "projectMedia" in entry:
        files = entry.get("projectMedia")
        if (not images or not isinstance(files, dict) or files.keys() != images
                or not all(isinstance(d, str) and LOWERCASE_SHA256.fullmatch(d) for d in files.values())):
            raise SystemExit(f"{path}: projectMedia must pin exactly the declared images by SHA-256")
    for key, maximum in (("group", 64), ("license", 64)):
        if key in entry:
            registry_text(entry[key], f"{path}: {key}", maximum)
    for key in ("homepage", "source"):
        if key in entry:
            registry_text(entry[key], f"{path}: {key}", 2048)
    package = entry.get("package")
    if not isinstance(package, dict) or set(package) - {"url", "sha256"}:
        raise SystemExit(f"{path}: package must carry only url and sha256")
    registry_text(package.get("url"), f"{path}: package.url", 2048, required=True)
    if not isinstance(package.get("sha256"), str) or not SHA256.fullmatch(package["sha256"]):
        raise SystemExit(f"{path}: package.sha256 must be 64 hexadecimal characters")
    minimum = entry.get("minHostApi", 1)
    if isinstance(minimum, bool) or not isinstance(minimum, int) or minimum < 1 or minimum > 5:
        raise SystemExit(f"{path}: minHostApi must be an integer between 1 and 5")
    for key in ("optional", "default"):
        if key in entry and not isinstance(entry[key], bool):
            raise SystemExit(f"{path}: {key} must be a boolean")
    tags = entry.get("tags")
    if tags is not None:
        if not isinstance(tags, list) or len(tags) > 16 or any(
            not isinstance(tag, str) or not TAG.fullmatch(tag) for tag in tags
        ):
            raise SystemExit(f"{path}: tags must be at most 16 lower-case tags")
    platforms = entry.get("platforms")
    if platforms is not None:
        if not isinstance(platforms, list) or len(platforms) > len(PLATFORMS) or any(
            not isinstance(platform, str) or platform not in PLATFORMS
            for platform in platforms
        ):
            raise SystemExit(
                f"{path}: platforms must be a list of {', '.join(PLATFORMS)}"
            )
        if len(set(platforms)) != len(platforms):
            raise SystemExit(f"{path}: platforms must not contain duplicates")
    triggers = entry.get("triggers")
    if triggers is not None:
        if not isinstance(triggers, list) or len(triggers) > MAX_TRIGGERS:
            raise SystemExit(
                f"{path}: triggers must be a list of at most {MAX_TRIGGERS} lower-case tokens"
            )
        seen_triggers: set[str] = set()
        for trigger in triggers:
            if (
                not isinstance(trigger, str)
                or len(trigger) > MAX_TRIGGER_LENGTH
                or not TRIGGER.fullmatch(trigger)
            ):
                raise SystemExit(
                    f"{path}: trigger {trigger!r} must match {TRIGGER.pattern} "
                    f"and be at most {MAX_TRIGGER_LENGTH} characters"
                )
            if trigger not in TRIGGERS:
                raise SystemExit(
                    f"{path}: trigger '{trigger}' is not in the closed vocabulary "
                    f"({', '.join(TRIGGERS)})"
                )
            if trigger in seen_triggers:
                raise SystemExit(f"{path}: trigger '{trigger}' is repeated")
            seen_triggers.add(trigger)
        if triggers != sorted(triggers):
            raise SystemExit(f"{path}: triggers must be sorted in canonical ordinal order")
    dependencies = entry.get("dependencies")
    if dependencies is not None:
        if not isinstance(dependencies, list):
            raise SystemExit(f"{path}: dependencies must be an array")
        for dependency in dependencies:
            if not isinstance(dependency, dict) or set(dependency) != {"id", "range"}:
                raise SystemExit(f"{path}: each dependency must carry exactly id and range")
            if not isinstance(dependency["id"], str) or not SAFE_ID.fullmatch(dependency["id"]):
                raise SystemExit(f"{path}: dependency id is not a safe module id")
            if not isinstance(dependency["range"], str):
                raise SystemExit(f"{path}: dependency range must be a string")
            if problem := version_range_error(dependency["range"]):
                raise SystemExit(f"{path}: dependency '{dependency['id']}' {problem}")
    if entry.get("kind") == "assets" and dependencies:
        raise SystemExit(f"{path}: asset entries cannot declare module dependencies")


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


def canonical_registry(document: dict, *, validate_safe_text: bool = False) -> bytes:
    lines = [
        document["kind"],
        str(document["schemaVersion"]),
        document["name"],
        canonical_timestamp(document["issuedAt"]),
        canonical_timestamp(document["expiresAt"]),
    ]
    modules = sorted(
        document["modules"],
        key=lambda entry: (entry["id"], entry["version"]),
    )
    for entry in modules:
        package = entry["package"]
        dependencies = ",".join(
            f"{dependency['id']}={dependency['range']}"
            for dependency in sorted(
                entry.get("dependencies") or [],
                key=lambda dependency: (dependency["id"], dependency["range"]),
            )
        )
        tags = ",".join(sorted(entry.get("tags") or []))
        platforms = ",".join(sorted(entry.get("platforms") or []))
        triggers = ",".join(sorted(entry.get("triggers") or []))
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
            tags,
            entry.get("homepage") or "",
            entry.get("source") or "",
            entry.get("license") or "",
            platforms,
            triggers,
        ]
        if validate_safe_text:
            for value in values:
                if "\t" in value or "\n" in value or "\r" in value:
                    raise SystemExit(f"entry {entry['id']} contains a tab or newline")
        lines.append("\t".join(values))
    return ("\n".join(lines) + "\n").encode("utf-8")


def sign_registry_index(document: dict, key: str | None) -> None:
    if not key:
        document["signature"] = None
        return
    signed = openssl(
        ["openssl", "dgst", "-sha256", "-sign", key],
        canonical_index(document, validate_safe_text=True),
        error="openssl signing failed",
    )
    document["signature"] = base64.b64encode(signed).decode("ascii")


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


def verify_registry_signature(
    document: dict,
    canonical: bytes,
    public_key: str | Path,
    label: str,
) -> None:
    if document.get("signatureAlgorithm") != REGISTRY_ALGORITHM:
        raise SystemExit(f"{label}: signatureAlgorithm must be {REGISTRY_ALGORITHM}")
    signature_text = document.get("signature")
    if not isinstance(signature_text, str) or not signature_text.strip():
        raise SystemExit(f"{label}: signature is missing")
    try:
        signature = decode_base64_strict(signature_text.strip())
        if len(signature) == 64:
            signature = raw_to_der(
                signature,
                length_error="signature is neither DER nor a 64-byte P-1363 value",
            )
    except (ValueError, binascii.Error) as error:
        raise SystemExit(f"{label}: signature is not valid base64: {error}") from None
    result = verify_der_signature(public_key, canonical, signature)
    if result.returncode != 0:
        raise SystemExit(
            f"{label}: signature does not verify under {public_key}: "
            + result.stderr.decode("utf-8", "replace").strip()
        )


class Report:
    def __init__(self) -> None:
        self.errors: list[dict] = []
        self.warnings: list[dict] = []
        self.counts = {"registries": 0, "modules": 0, "feeds": 0, "revocations": 0}
        self.facts: dict = {}

    def error(self, code: str, path: Path | str, message: str) -> None:
        self.errors.append({"code": code, "path": str(path), "message": message})

    def warning(self, code: str, path: Path | str, message: str) -> None:
        self.warnings.append({"code": code, "path": str(path), "message": message})

    @property
    def ok(self) -> bool:
        return not self.errors


def safe_text_error(value, maximum: int, *, required: bool = False) -> str | None:
    if value is None or value == "":
        return "is required" if required else None
    if not isinstance(value, str):
        return "must be a string"
    if len(value) > maximum:
        return f"must be at most {maximum} characters"
    if any(character in "\t\r\n" or ord(character) < 0x20 or ord(character) == 0x7F
           for character in value):
        return "must not contain control characters, tabs or newlines"
    if required and not value.strip():
        return "must not be empty"
    return None


def http_url_error(value) -> str | None:
    if not isinstance(value, str) or not value:
        return "must be an absolute http or https URL"
    if len(value) > 2048:
        return "must be at most 2048 characters"
    if any(character in "\t\r\n" or ord(character) < 0x20 for character in value):
        return "must not contain control characters"
    try:
        parts = urlsplit(value)
    except ValueError:
        return "must be an absolute http or https URL"
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return "must be an absolute http or https URL"
    return None


def https_url_error(value) -> str | None:
    if not isinstance(value, str) or not value:
        return "must be an absolute https URL"
    if len(value) > 2048:
        return "must be at most 2048 characters"
    if any(ord(character) <= 0x20 or ord(character) == 0x7F for character in value):
        return "must not contain whitespace or control characters"
    try:
        parts = urlsplit(value)
        parts.port  # Reject non-numeric and out-of-range ports.
    except ValueError:
        return "must be an absolute https URL"
    if parts.scheme != "https" or not parts.hostname:
        return "must be an absolute https URL with a host"
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        return "must not carry credentials"
    return None


def load_json_object(path: Path, report: Report) -> dict | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        report.error("json.invalid", path, f"cannot be read as JSON: {error}")
        return None
    if not isinstance(value, dict):
        report.error("json.shape", path, "must be a JSON object")
        return None
    return value


def check_tags(value, path: Path, report: Report, code: str) -> None:
    if value is None:
        return
    if not isinstance(value, list):
        report.error(code, path, "tags must be an array")
        return
    if len(value) > 16:
        report.error(code, path, "tags must carry at most 16 entries")
        return
    seen: set[str] = set()
    for tag in value:
        if not isinstance(tag, str) or not TAG.fullmatch(tag):
            report.error(code, path, f"tag {tag!r} must match {TAG.pattern}")
            continue
        if tag in seen:
            report.error(code, path, f"tag '{tag}' is repeated")
        seen.add(tag)


def parse_timestamp(text) -> datetime | None:
    if not isinstance(text, str):
        return None
    try:
        value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return value if value.tzinfo else None


def check_source(path: Path, report: Report) -> dict | None:
    document = load_json_object(path, report)
    if document is None:
        return None
    registry_dir = path.parent.name
    unknown = sorted(set(document) - SOURCE_KEYS)
    if unknown:
        report.error("source.unknown-field", path,
                     "unknown source field(s): " + ", ".join(unknown))

    identifier = document.get("id")
    if not isinstance(identifier, str) or not SAFE_ID.fullmatch(identifier):
        report.error("source.id", path, "id must be a safe lowercase registry id")
    elif identifier != registry_dir:
        report.error("source.id-mismatch", path,
                     f"id '{identifier}' does not match directory '{registry_dir}'")

    for key, maximum in (("displayName", 120), ("publisher", 120)):
        problem = safe_text_error(document.get(key), maximum, required=True)
        if problem:
            report.error(f"source.{key}", path, f"{key} {problem}")

    if document.get("tier") not in SOURCE_TIERS:
        report.error("source.tier", path, "tier must be explicit official or community")

    external = document.get("external", False)
    enabled = document.get("enabled", True)
    if not isinstance(external, bool):
        report.error("source.external", path, "external must be a boolean")
    if not isinstance(enabled, bool):
        report.error("source.enabled", path, "enabled must be a boolean")

    developer_only = document.get("developerOnly")
    if "developerOnly" in document and not isinstance(developer_only, bool):
        report.error("source.developer-only", path, "developerOnly must be a boolean")
    channel = document.get("channel")
    if "channel" in document and channel != "developer":
        report.error("source.channel", path, 'channel must be "developer" when present')
    developer_flag = developer_only is True
    developer_channel = channel == "developer"
    if developer_flag != developer_channel:
        report.error(
            "source.developer-channel",
            path,
            'developerOnly: true and channel: "developer" must be paired',
        )
    if developer_channel and enabled is not False:
        report.error(
            "source.developer-enabled",
            path,
            'developer channel sources must set enabled: false',
        )

    url = document.get("url")
    if isinstance(external, bool) and external:
        if document.get("tier") != "community":
            report.error("source.external-tier", path,
                         "external registry must declare tier community")
        problem = https_url_error(url)
        if problem:
            report.error("source.external-url", path, f"external registry url {problem}")
        digest = document.get("sha256")
        if not isinstance(digest, str) or not LOWERCASE_SHA256.fullmatch(digest):
            report.error("source.external-sha256", path,
                         "external registry sha256 must be 64 lowercase hexadecimal characters")
        elif digest == "0" * 64:
            report.error("source.external-unpinned", path,
                         "external registry sha256 must not be the all-zero placeholder")
        for local_kind, suffix in (("modules", "*.json"), ("packages", "*.tar.gz")):
            local_dir = path.parent / local_kind
            if local_dir.is_dir() and any(local_dir.glob(suffix)):
                report.error("source.external-local", path,
                             f"external registry directory must not carry local {local_kind}/")
    else:
        if document.get("tier") == "community":
            report.error("source.community-local", path, "community listings must be external")
        if "sha256" in document:
            report.error("source.sha256", path,
                         "sha256 is only valid for external registry sources")
        if url not in (None, ""):
            problem = http_url_error(url)
            if problem:
                report.error("source.url", path, f"source url {problem}")

    check_tags(document.get("tags"), path, report, "source.tags")

    homepage = document.get("homepage")
    if homepage is not None:
        problem = http_url_error(homepage)
        if problem:
            report.error("source.homepage", path, f"homepage {problem}")

    name = document.get("registryName")
    if name is not None:
        problem = safe_text_error(name, 120)
        if problem:
            report.error("source.registry-name", path, f"registryName {problem}")
    return document
