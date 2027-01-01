#!/usr/bin/env python3
"""Build the signed Rook module registry from modules/*.json.

The canonical text matches rook/src/Re.Modules/ModuleRegistry.cs exactly. Package archives are
hashed here; a relative package URL resolves inside this repository, while an absolute URL must
already carry its sha256 in the source entry.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

KIND = "re.module-registry"
SCHEMA = 3

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_TAG = re.compile(r"^[a-z][a-z0-9.-]{0,31}$")
_TRIGGER = re.compile(r"^[a-z][a-z0-9-]*(?::[a-z][a-z0-9-]*)+$")
_TRIGGERS = (
    "app-installed:discord",
    "app-installed:epic",
    "app-installed:steam",
)
_MAX_TRIGGERS = 8
_MAX_TRIGGER_LENGTH = 64
_SHA256 = re.compile(r"^[0-9A-Fa-f]{64}$")
_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?:\+[0-9A-Za-z.-]+)?$")
_ENTRY_KEYS = {
    "id", "version", "kind", "displayName", "summary", "package", "optional",
    "default", "group", "minHostApi", "dependencies", "tags", "homepage",
    "source", "license", "platforms", "triggers", "project", "projectMedia",
}
_PLATFORMS = ("linux", "windows", "macos", "freebsd", "android", "ios")
_PROJECT_TEXT = {"name": 100, "summary": 400, "organization": 100, "publisher": 100}
_PROJECT_LINKS = ("homepage", "source", "support", "community")
_PROJECT_KEYS = {"id", "credits", "maintenance", "logo", "gallery", *_PROJECT_TEXT, *_PROJECT_LINKS}
_IMAGE_LIMIT = 8 * 1024 * 1024
_UNSAFE_PROJECT_TEXT = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ud800-\udfff]"
)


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


def _atomic_replace(temporary: Path, target: Path) -> None:
    try:
        info = target.lstat()
        mode = stat.S_IMODE(info.st_mode) if stat.S_ISREG(info.st_mode) else _default_file_mode()
    except OSError:
        mode = _default_file_mode()
    with temporary.open("rb") as handle:
        os.fsync(handle.fileno())
    os.chmod(temporary, mode)
    os.replace(temporary, target)
    _fsync_directory(target.parent)


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    descriptor, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
        _atomic_replace(temporary, path)
    except BaseException:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        raise


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _project_text(value, limit: int) -> bool:
    if not isinstance(value, str) or not 1 <= len(value) <= limit:
        return False
    if value[0].isspace() or value[-1].isspace() or _UNSAFE_PROJECT_TEXT.search(value):
        return False
    # The host measures UTF-16 code units, not Unicode scalars.
    return len(value) * 2 <= limit or len(value) + sum(ord(c) > 0xffff for c in value) <= limit


def _project_link(value) -> bool:
    if not _project_text(value, 512) or "\\" in value or any(c.isspace() for c in value):
        return False
    try:
        parts = urlsplit(value)
        parts.port  # Reject non-numeric and out-of-range ports.
        return parts.scheme == "https" and bool(parts.hostname) and "@" not in parts.netloc
    except ValueError:
        return False


def _image_path(value) -> bool:
    return (isinstance(value, str) and len(value) <= 260
            and all(part not in (".", "..") and re.fullmatch(r"[A-Za-z0-9._-]{1,100}", part)
                    for part in value.split("/"))
            and value.lower().endswith((".png", ".jpg", ".jpeg", ".webp")))


def _images(project: dict) -> set[str]:
    paths = set(project.get("gallery", []))
    if "logo" in project:
        paths.add(project["logo"])
    return paths


def project_error(project) -> str | None:
    if not isinstance(project, dict) or project.keys() - _PROJECT_KEYS:
        return "project must be an object with only known fields"
    identifier = project.get("id")
    if not isinstance(identifier, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", identifier):
        return "project.id must be a lower-case project identifier of 1..64 characters"
    for key, limit in _PROJECT_TEXT.items():
        if (key == "name" or key in project) and not _project_text(project.get(key), limit):
            return f"project.{key} must be trimmed, safe text of 1..{limit} characters"
    if "credits" in project:
        credits = project["credits"]
        if not isinstance(credits, list) or not 1 <= len(credits) <= 16:
            return "project.credits must be an array of 1..16 credits"
        for i, credit in enumerate(credits):
            if (not isinstance(credit, dict) or credit.keys() != {"name", "role"}
                    or not _project_text(credit["name"], 100) or not _project_text(credit["role"], 60)):
                return f"project.credits[{i}] requires only a name (1..100) and role (1..60)"
    for key in _PROJECT_LINKS:
        if key in project and not _project_link(project[key]):
            return f"project.{key} must be an absolute HTTPS URL without credentials, at most 512 characters"
    if "maintenance" in project and project["maintenance"] not in (
        "active", "stable", "experimental", "seeking-maintainers", "archived"
    ):
        return "project.maintenance is not a recognized status"
    if "logo" in project and not _image_path(project["logo"]):
        return "project.logo must be a relative PNG, JPEG or WebP path"
    if "gallery" in project:
        gallery = project["gallery"]
        if (not isinstance(gallery, list) or not 1 <= len(gallery) <= 8
                or not all(_image_path(image) for image in gallery)
                or len(set(image.lower() for image in gallery)) != len(gallery)):
            return "project.gallery requires 1..8 distinct relative PNG, JPEG or WebP paths"
    return None


def _text(value, label: str, maximum: int, *, required: bool = False) -> None:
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


def _range(value: str, label: str) -> None:
    text = value.strip()
    if not text or text == "*":
        return
    for token in text.replace(",", " ").split():
        operator = ""
        for prefix in (">=", "<=", "==", ">", "<", "=", "^", "~"):
            if token.startswith(prefix):
                operator = prefix
                break
        version = token[len(operator):]
        if not _VERSION.fullmatch(version):
            raise SystemExit(f"{label} contains an invalid version range token '{token}'")


def validate_entry(entry: dict, path: Path) -> None:
    if not isinstance(entry, dict):
        raise SystemExit(f"{path}: module entry must be an object")
    unknown = set(entry) - _ENTRY_KEYS
    if unknown:
        raise SystemExit(f"{path}: unknown module field(s): {', '.join(sorted(unknown))}")
    if not isinstance(entry.get("id"), str) or not _SAFE_ID.fullmatch(entry["id"]):
        raise SystemExit(f"{path}: id is not a safe module id")
    if not isinstance(entry.get("version"), str) or not _VERSION.fullmatch(entry["version"]):
        raise SystemExit(f"{path}: version is not a semantic version")
    if entry.get("kind") not in ("game", "extension", "assets"):
        raise SystemExit(f"{path}: kind must be game, extension or assets")
    _text(entry.get("displayName"), f"{path}: displayName", 120, required=True)
    _text(entry.get("summary"), f"{path}: summary", 512, required=True)
    # The signed index pins the full child document; project is not a v3 signature column.
    if "project" in entry and (problem := project_error(entry["project"])):
        raise SystemExit(f"{path}: {problem}")
    images = _images(entry.get("project", {}))
    if images or "projectMedia" in entry:
        files = entry.get("projectMedia")
        if (not images or not isinstance(files, dict) or files.keys() != images
                or not all(isinstance(d, str) and re.fullmatch(r"[a-f0-9]{64}", d) for d in files.values())):
            raise SystemExit(f"{path}: projectMedia must pin exactly the declared images by SHA-256")
    for key, maximum in (("group", 64), ("license", 64)):
        if key in entry:
            _text(entry[key], f"{path}: {key}", maximum)
    for key in ("homepage", "source"):
        if key in entry:
            _text(entry[key], f"{path}: {key}", 2048)
    package = entry.get("package")
    if not isinstance(package, dict) or set(package) - {"url", "sha256"}:
        raise SystemExit(f"{path}: package must carry only url and sha256")
    _text(package.get("url"), f"{path}: package.url", 2048, required=True)
    if not isinstance(package.get("sha256"), str) or not _SHA256.fullmatch(package["sha256"]):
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
            not isinstance(tag, str) or not _TAG.fullmatch(tag) for tag in tags
        ):
            raise SystemExit(f"{path}: tags must be at most 16 lower-case tags")
    platforms = entry.get("platforms")
    if platforms is not None:
        if not isinstance(platforms, list) or len(platforms) > len(_PLATFORMS) or any(
            not isinstance(platform, str) or platform not in _PLATFORMS
            for platform in platforms
        ):
            raise SystemExit(
                f"{path}: platforms must be a list of {', '.join(_PLATFORMS)}"
            )
        if len(set(platforms)) != len(platforms):
            raise SystemExit(f"{path}: platforms must not contain duplicates")
    triggers = entry.get("triggers")
    if triggers is not None:
        if not isinstance(triggers, list) or len(triggers) > _MAX_TRIGGERS:
            raise SystemExit(
                f"{path}: triggers must be a list of at most {_MAX_TRIGGERS} lower-case tokens"
            )
        seen_triggers: set[str] = set()
        for trigger in triggers:
            if (
                not isinstance(trigger, str)
                or len(trigger) > _MAX_TRIGGER_LENGTH
                or not _TRIGGER.fullmatch(trigger)
            ):
                raise SystemExit(
                    f"{path}: trigger {trigger!r} must match {_TRIGGER.pattern} "
                    f"and be at most {_MAX_TRIGGER_LENGTH} characters"
                )
            if trigger not in _TRIGGERS:
                raise SystemExit(
                    f"{path}: trigger '{trigger}' is not in the closed vocabulary "
                    f"({', '.join(_TRIGGERS)})"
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
            if not isinstance(dependency["id"], str) or not _SAFE_ID.fullmatch(dependency["id"]):
                raise SystemExit(f"{path}: dependency id is not a safe module id")
            if not isinstance(dependency["range"], str):
                raise SystemExit(f"{path}: dependency range must be a string")
            _range(dependency["range"], f"{path}: dependency '{dependency['id']}'")
    if entry.get("kind") == "assets" and dependencies:
        raise SystemExit(f"{path}: asset entries cannot declare module dependencies")


def csharp_timestamp(value: datetime) -> str:
    value = value.astimezone(timezone.utc)
    return value.strftime("%Y-%m-%dT%H:%M:%S") + f".{value.microsecond:06d}0+00:00"


def canonical(document: dict) -> bytes:
    lines = [
        document["kind"],
        str(document["schemaVersion"]),
        document["name"],
        csharp_timestamp(datetime.fromisoformat(document["issuedAt"].replace("Z", "+00:00"))),
        csharp_timestamp(datetime.fromisoformat(document["expiresAt"].replace("Z", "+00:00"))),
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
        for value in values:
            if "\t" in value or "\n" in value or "\r" in value:
                raise SystemExit(f"entry {entry['id']} contains a tab or newline")
        lines.append("\t".join(values))
    return ("\n".join(lines) + "\n").encode("utf-8")


def _publish_images(entry: dict, archive: Path | None, root: Path, output: Path) -> None:
    project = entry["project"]
    if problem := project_error(project):
        raise SystemExit(problem)
    paths = _images(project)
    if not paths:
        return
    output.mkdir(exist_ok=True)
    if output.is_symlink():
        raise SystemExit(f"{output}: media directory cannot be a link")
    files = {}

    def store(name, stream):
        if name in files:
            raise SystemExit(f"{name}: duplicate, empty or oversized project image")
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".image.", suffix=".tmp", dir=output
        )
        temporary = Path(temporary_name)
        digest = hashlib.sha256()
        size = 0
        try:
            with os.fdopen(descriptor, "wb") as dest:
                while chunk := stream.read(1 << 16):
                    size += len(chunk)
                    if size > _IMAGE_LIMIT:
                        raise SystemExit(f"{name}: duplicate, empty or oversized project image")
                    digest.update(chunk)
                    dest.write(chunk)
                dest.flush()
            if size == 0:
                raise SystemExit(f"{name}: duplicate, empty or oversized project image")
            value = digest.hexdigest()
            target = output / value
            if target.exists() or target.is_symlink():
                valid = (
                    not target.is_symlink()
                    and target.is_file()
                    and target.stat().st_size == size
                    and _sha256_file(target) == value
                )
                if valid:
                    temporary.unlink()
                elif target.is_dir() and not target.is_symlink():
                    raise SystemExit(f"{target}: invalid existing project image")
                else:
                    _atomic_replace(temporary, target)
            else:
                _atomic_replace(temporary, target)
            files[name] = value
        except BaseException:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
            raise

    if archive is None:
        # Absolute package URLs are never fetched by the publisher.
        for name in sorted(paths):
            source = root / "art" / project["id"] / name
            if source.resolve() != source or not source.is_file():
                raise SystemExit(f"{source}: expected a regular project image")
            with source.open("rb") as stream:
                store(name, stream)
    else:
        # Read only exact declared regular members. Never extract author paths to disk.
        try:
            with tarfile.open(archive, "r|gz") as package:
                for member in package:
                    name = member.name.removeprefix("./")
                    if name not in paths:
                        name = name.removeprefix(entry["id"] + "/")
                    if name not in paths:
                        continue
                    if not member.isfile() or not 0 < member.size <= _IMAGE_LIMIT:
                        raise SystemExit(f"{name}: expected a regular project image up to 8 MiB")
                    with package.extractfile(member) as stream:
                        store(name, stream)
        except (tarfile.TarError, OSError, EOFError) as error:
            raise SystemExit(f"{archive}: cannot read project images: {error}") from error
    if missing := paths - files.keys():
        raise SystemExit(f"{archive}: missing project images: {sorted(missing)}")
    entry["projectMedia"] = files


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", default=".",
                        help="Registry directory containing modules/, packages/ and registry.json")
    parser.add_argument("--modules", default="modules")
    parser.add_argument("--packages", default="packages")
    parser.add_argument("--out", default="registry.json")
    parser.add_argument("--name", default="Rook official modules")
    parser.add_argument("--issued-at", default=None)
    parser.add_argument("--expires-days", type=int, default=90)
    parser.add_argument("--key", default=None, help="ECDSA P-256 private key PEM")
    parser.add_argument(
        "--package-base-url",
        default=None,
        help="Rewrite relative package URLs to <base>/<archive> so the document can be hosted "
             "apart from immutable package assets",
    )
    args = parser.parse_args()
    package_base = args.package_base_url.rstrip("/") + "/" if args.package_base_url else ""

    root = Path(args.dir).resolve()
    modules_dir = (root / args.modules).resolve()
    packages_dir = (root / args.packages).resolve()
    issued = (
        datetime.fromisoformat(args.issued_at.replace("Z", "+00:00"))
        if args.issued_at
        else datetime.now(timezone.utc)
    ).replace(microsecond=0)
    expires = issued + timedelta(days=args.expires_days)

    entries = []
    for path in sorted(modules_dir.glob("*.json")):
        entry = json.loads(path.read_text())
        archive = None
        if "projectMedia" in entry:
            raise SystemExit(f"{path}: projectMedia is generated, not a source field")
        package = entry.setdefault("package", {})
        url = package.get("url", "")
        if not url:
            raise SystemExit(f"{path}: package.url is required")
        if url.startswith(("http://", "https://", "file://")):
            if not package.get("sha256"):
                raise SystemExit(f"{path}: absolute package URLs must declare sha256")
        else:
            archive = (root / url).resolve()
            if not archive.is_relative_to(root):
                raise SystemExit(f"{path}: package path escapes the registry directory: {url}")
            if not archive.is_file():
                raise SystemExit(f"{path}: package archive is missing: {url}")
            package["sha256"] = _sha256_file(archive)
            if package_base:
                package["url"] = package_base + archive.name
        if not package.get("sha256"):
            raise SystemExit(f"{path}: package.sha256 could not be determined")
        if "project" in entry and isinstance(entry.get("id"), str):
            _publish_images(entry, archive, root, (root / args.out).parent / "media")
        validate_entry(entry, path)
        entries.append(entry)

    entries.sort(key=lambda entry: (entry["id"], entry["version"]))
    document = {
        "schemaVersion": SCHEMA,
        "kind": KIND,
        "name": args.name,
        "issuedAt": csharp_timestamp(issued),
        "expiresAt": csharp_timestamp(expires),
        "modules": entries,
        "signatureAlgorithm": "ecdsa-p256-sha256",
    }

    if args.key:
        canonical_bytes = canonical(document)
        result = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", args.key],
            input=canonical_bytes,
            check=False,
            capture_output=True,
        )
        if result.returncode != 0:
            sys.stderr.write(result.stderr.decode("utf-8", "replace"))
            raise SystemExit("openssl signing failed")
        document["signature"] = base64.b64encode(result.stdout).decode("ascii")
    else:
        document["signature"] = None

    out = root / args.out
    payload = json.dumps(document, indent=2, ensure_ascii=False) + "\n"
    _atomic_write_bytes(out, payload.encode("utf-8"))
    print(f"wrote {out} ({len(entries)} modules, {'signed' if args.key else 'unsigned'})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
