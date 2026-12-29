"""Read public Workshop projects from tracked registry metadata, never staged packages."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from runpy import run_path

import _registry_common as registry

# validate_entry requires a built package digest. Reuse the publisher's profile and
# field rules without building a child, manufacturing a digest or touching archives.
_builder = run_path(str(Path(__file__).with_name("build-registry.py")))
_DEVICE = re.compile(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", re.I)


def _unique(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _read(path: Path, digest: str | None = None) -> dict:
    if path.is_symlink() or not path.is_file():
        raise SystemExit(f"{path}: expected a regular file")
    try:
        raw = path.read_bytes()
        if digest is not None and hashlib.sha256(raw).hexdigest() != digest:
            raise SystemExit(f"{path}: reviewed registry changed after validation")
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (OSError, ValueError) as error:
        raise SystemExit(f"{path}: {error}") from None
    if not isinstance(document, dict):
        raise SystemExit(f"{path}: expected a JSON object")
    return document


def _component(value, path: Path) -> None:
    if (not isinstance(value, str) or not _builder["_SAFE_ID"].fullmatch(value)
            or value.endswith(".") or _DEVICE.fullmatch(value)):
        raise SystemExit(f"{path}: unsafe path component {value!r}")


def _metadata(data: dict, path: Path, fields: tuple[str, ...]) -> None:
    for key in fields:
        limit = 512 if key == "summary" else 120
        value = data.get(key)
        registry.registry_text(value, f"{path}: {key}", limit, required=True)
        if _builder["_UNSAFE_PROJECT_TEXT"].search(value):
            raise SystemExit(f"{path}: unsafe text in {key}")
    for key in ("homepage", "source"):
        if data.get(key) is not None:
            link = registry.source_https_url(data[key], f"{path}: {key}")
            if "\\" in link or any(c.isspace() for c in link) or _builder["_UNSAFE_PROJECT_TEXT"].search(link):
                raise SystemExit(f"{path}: invalid {key} link")
    tags = data.get("tags")
    if tags is not None and (not isinstance(tags, list) or len(tags) > 16 or any(
            not isinstance(tag, str) or not _builder["_TAG"].fullmatch(tag) for tag in tags)):
        raise SystemExit(f"{path}: invalid tags")


def _active(source: dict, path: Path) -> bool:
    if source.keys() - registry.SOURCE_KEYS:
        raise SystemExit(f"{path}: unknown source fields")
    _component(source.get("id"), path)
    if source["id"] != path.parent.name:
        raise SystemExit(f"{path}: registry id does not match directory")
    for key in ("enabled", "developerOnly", "external"):
        if key in source and not isinstance(source[key], bool):
            raise SystemExit(f"{path}: {key} must be a boolean")
    if (not source.get("enabled", True) or source["id"].casefold() == "dev"
            or source.get("developerOnly") or source.get("channel") == "developer"):
        return False
    if "channel" in source or source.get("tier") not in registry.SOURCE_TIERS:
        raise SystemExit(f"{path}: invalid registry channel or tier")
    if (source["tier"] == "community") != source.get("external", False):
        raise SystemExit(f"{path}: only reviewed external community or local official sources are allowed")
    _metadata(source, path, ("displayName", "publisher"))
    return True


def _offers(source: dict, path: Path):
    directory = path.parent / "modules"
    if directory.is_symlink():
        raise SystemExit(f"{directory}: symlinked module directory")
    if source["tier"] == "community":
        registry.check_community_source(path, None)
        snapshot = path.with_name("reviewed.json")
        for offer in _read(snapshot, source["sha256"])["modules"]:
            yield snapshot, offer
    else:
        entries = sorted(directory.glob("*.json"))
        if not entries:
            raise SystemExit(f"{directory}: no module offers")
        for entry in entries:
            yield entry, _read(entry)


def _project(source: dict, identifier: str, modules: list[dict]) -> dict:
    modules.sort(key=lambda module: module["id"])
    profiles = [module["project"] for module in modules if "project" in module]
    first = modules[0]
    if profiles and (len(profiles) != len(modules) or len({p["name"] for p in profiles}) != 1):
        raise SystemExit(f"{source['id']}/{identifier}: ambiguous project route")
    credits = {}
    tags = set(source.get("tags") or [])
    for module in modules:
        tags.update(module.get("tags") or [])
        for credit in module.get("project", {}).get("credits", []):
            credits[credit["name"], credit["role"]] = credit
    result = {
        "id": identifier,
        "name": profiles[0]["name"] if profiles else first["displayName"],
        "summary": next((p["summary"] for p in profiles if "summary" in p), first["summary"]),
        "registry": source["id"], "publisher": source["publisher"], "tier": source["tier"],
        "credits": list(credits.values()), "tags": sorted(tags), "modules": modules,
    }
    # Never promote one variant's link or status over another. Each original
    # profile remains on its offer, including links distinct from the offer's own.
    for key in ("organization", "maintenance", "homepage", "source", "support", "community"):
        values = {p[key] for p in profiles or modules if p.get(key) is not None}
        if len(values) == 1:
            result[key] = values.pop()
    return result


def projects(root: Path) -> list[dict]:
    """Return registry-scoped projects, raising SystemExit on invalid public input."""
    registries = root / "registries"
    if registries.is_symlink() or not registries.is_dir():
        raise SystemExit(f"{registries}: expected a registry source directory")
    result = []
    registry_ids = set()
    module_ids = set()
    for directory in sorted(registries.iterdir()):
        if directory.is_symlink():
            raise SystemExit(f"{directory}: symlinked registry directory")
        path = directory / "source.json"
        if not path.exists() and not path.is_symlink():
            continue
        source = _read(path)
        if not _active(source, path):
            continue
        namespace = source["id"]
        if namespace.casefold() in registry_ids:
            raise SystemExit(f"{path}: duplicate registry route")
        registry_ids.add(namespace.casefold())
        groups = {}
        for entry, module in _offers(source, path):
            module.pop("package", None)
            if module.keys() - _builder["_ENTRY_KEYS"]:
                raise SystemExit(f"{entry}: unknown module fields")
            _component(module.get("id"), entry)
            identifier = module["id"]
            if identifier != namespace and not identifier.startswith(namespace + "."):
                raise SystemExit(f"{entry}: module outside registry namespace")
            if identifier.casefold() in module_ids:
                raise SystemExit(f"{entry}: duplicate module id {identifier!r}")
            module_ids.add(identifier.casefold())
            if module.get("kind") not in ("game", "extension", "assets") or not (
                    isinstance(module.get("version"), str) and _builder["_VERSION"].fullmatch(module["version"])):
                raise SystemExit(f"{entry}: invalid module kind or version")
            _metadata(module, entry, ("displayName", "summary"))
            if "project" in module:
                if problem := _builder["project_error"](module["project"]):
                    raise SystemExit(f"{entry}: {problem}")
                identifier = module["project"]["id"]
                _component(identifier, entry)
            groups.setdefault(identifier, []).append(module)
        if len({key.casefold() for key in groups}) != len(groups):
            raise SystemExit(f"{path}: duplicate project route")
        result.extend(_project(source, key, modules) for key, modules in groups.items())
    return sorted(result, key=lambda p: (p["name"].casefold(), p["registry"], p["id"]))
