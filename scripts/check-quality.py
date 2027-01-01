#!/usr/bin/env python3
"""Offline quality audit of the registry sources.

Reads the tracked source tree only: ``registries/*/source.json``,
``registries/*/modules/*.json``, ``feeds/recipes.json`` and, when present,
``revocations.json``. It never reads the network, derives no signature and writes no
tracked file. ``scripts/gate.sh`` remains the build and canonical-format authority; this
audit catches metadata defects that the build would silently accept or defer.

Usage:
    scripts/check-quality.py [--root DIR] [--json]
    scripts/check-quality.py --self-test

Exit status is 1 when any finding is an error, 0 otherwise. Warnings do not change the
exit status.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from _registry_common import (
    KINDS as _KINDS,
    LOWERCASE_SHA256 as _LOWERCASE_SHA256,
    MAX_TRIGGERS as _MAX_TRIGGERS,
    MAX_TRIGGER_LENGTH as _MAX_TRIGGER_LENGTH,
    PLATFORMS as _PLATFORMS,
    SAFE_ID as _ID,
    SHA256 as _SHA256,
    SOURCE_KEYS as _SOURCE_KEYS,
    SOURCE_TIERS as _TIERS,
    TAG as _TAG,
    TRIGGER as _TRIGGER,
    TRIGGERS as _TRIGGERS,
    VERSION as _VERSION,
    Report,
    check_source as _check_source,
    check_tags as _check_tags,
    http_url_error as _http_url,
    load_json_object as _load,
    parse_timestamp as _parse_timestamp,
    project_error as _project_error,
    safe_text_error as _safe_text,
    sha256_file,
    version_range_error as _range_error,
)

_CANONICAL_IDENTIFIER = re.compile(r"^[a-z][a-z0-9]*(?:[./-][a-z0-9]+)*$")
_REVOCATION_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?$")
_FEED_RELEASE = re.compile(r"^(?:modules|feed)-v[0-9A-Za-z][0-9A-Za-z._-]*$")
_FEED_ASSET = re.compile(r"^recipe-packs-[0-9A-Za-z._-]+\.tar\.gz$")
_ABSOLUTE_PACKAGE_SCHEMES = ("http", "https", "file")


def _check_triggers(value, path: Path, report: Report) -> None:
    if value is None:
        return
    code = "module.triggers"
    if not isinstance(value, list):
        report.error(code, path, "triggers must be an array")
        return
    if len(value) > _MAX_TRIGGERS:
        report.error(code, path, f"triggers must carry at most {_MAX_TRIGGERS} entries")
        return
    seen: set[str] = set()
    previous: str | None = None
    for trigger in value:
        if (
            not isinstance(trigger, str)
            or len(trigger) > _MAX_TRIGGER_LENGTH
            or not _TRIGGER.fullmatch(trigger)
        ):
            report.error(code, path,
                         f"trigger {trigger!r} must match {_TRIGGER.pattern} and be at most "
                         f"{_MAX_TRIGGER_LENGTH} characters")
            continue
        if trigger not in _TRIGGERS:
            report.error(code, path,
                         f"trigger '{trigger}' is not in the closed vocabulary "
                         f"({', '.join(_TRIGGERS)})")
        if trigger in seen:
            report.error(code, path, f"trigger '{trigger}' is repeated")
        elif previous is not None and trigger < previous:
            report.error(code, path,
                         "triggers must be sorted in canonical ordinal order")
        previous = trigger
        seen.add(trigger)


def _check_module(path: Path, registry_dir: str, seen: dict[str, Path], report: Report) -> None:
    document = _load(path, report)
    if document is None:
        return

    identifier = document.get("id")
    version = document.get("version")
    if not isinstance(identifier, str) or not _ID.fullmatch(identifier):
        report.error("module.id", path, "id must be a safe module id")
    else:
        if identifier != registry_dir and not identifier.startswith(registry_dir + "."):
            report.error("module.namespace", path,
                         f"id '{identifier}' is outside the '{registry_dir}' namespace")
    if not isinstance(version, str) or not _VERSION.fullmatch(version):
        report.error("module.version", path, "version must be a semantic version")

    if identifier and version and _ID.fullmatch(identifier) and _VERSION.fullmatch(version):
        key = f"{identifier}@{version}"
        previous = seen.get(key)
        if previous is not None:
            report.error("module.duplicate", path,
                         f"duplicate {key} in registries/{registry_dir} (also {previous})")
        else:
            seen[key] = path

    if document.get("kind") not in _KINDS:
        report.error("module.kind", path, "kind must be game, extension or assets")

    for key, maximum in (("displayName", 120), ("summary", 512)):
        problem = _safe_text(document.get(key), maximum, required=True)
        if problem:
            report.error(f"module.{key}", path, f"{key} {problem}")

    group = document.get("group")
    if group is not None:
        problem = _safe_text(group, 64)
        if problem:
            report.error("module.group", path, f"group {problem}")

    for key in ("optional", "default"):
        if key in document and not isinstance(document[key], bool):
            report.error(f"module.{key}", path, f"{key} must be a boolean")

    minimum = document.get("minHostApi")
    if isinstance(minimum, bool) or not isinstance(minimum, int) or not 1 <= minimum <= 5:
        report.error("module.min-host-api", path, "minHostApi must be an integer between 1 and 5")

    license_text = document.get("license")
    problem = _safe_text(license_text, 64, required=True)
    if problem:
        report.error("module.license", path, f"license {problem}")

    for key in ("homepage", "source"):
        value = document.get(key)
        if value is not None:
            problem = _http_url(value)
            if problem:
                report.error(f"module.{key}", path, f"{key} {problem}")

    if "project" in document and (problem := _project_error(document["project"])):
        report.error("module.project", path, problem)

    _check_tags(document.get("tags"), path, report, "module.tags")
    _check_triggers(document.get("triggers"), path, report)

    platforms = document.get("platforms")
    if platforms is not None:
        if not isinstance(platforms, list):
            report.error("module.platforms", path, "platforms must be an array")
        elif len(platforms) > len(_PLATFORMS):
            report.error("module.platforms", path, "platforms carries too many entries")
        else:
            seen_platforms: set[str] = set()
            for platform in platforms:
                if not isinstance(platform, str) or platform not in _PLATFORMS:
                    report.error("module.platforms", path,
                                 f"platform {platform!r} is not one of {', '.join(_PLATFORMS)}")
                    continue
                if platform in seen_platforms:
                    report.error("module.platforms", path, f"platform '{platform}' is repeated")
                seen_platforms.add(platform)

    dependencies = document.get("dependencies")
    if dependencies is not None:
        if not isinstance(dependencies, list):
            report.error("module.dependencies", path, "dependencies must be an array")
        else:
            for dependency in dependencies:
                if not isinstance(dependency, dict) or set(dependency) != {"id", "range"}:
                    report.error("module.dependencies", path,
                                 "each dependency must carry exactly id and range")
                    continue
                dependency_id = dependency["id"]
                if not isinstance(dependency_id, str) or not _ID.fullmatch(dependency_id):
                    report.error("module.dependencies", path,
                                 f"dependency id {dependency_id!r} is not a safe module id")
                problem = _range_error(dependency["range"])
                if problem:
                    report.error("module.dependencies", path,
                                 f"dependency '{dependency_id}' range {problem}")
            if document.get("kind") == "assets" and dependencies:
                report.error("module.dependencies", path,
                             "asset entries cannot declare module dependencies")

    package = document.get("package")
    if not isinstance(package, dict):
        report.error("module.package", path, "package must be an object")
        return
    unknown = set(package) - {"url", "sha256"}
    if unknown:
        report.error("module.package", path,
                     "package must carry only url and sha256")
    package_url = package.get("url")
    problem = _safe_text(package_url, 2048, required=True)
    if problem:
        report.error("module.package-url", path, f"package.url {problem}")
        return
    declared_digest = package.get("sha256")
    if declared_digest is not None and (
        not isinstance(declared_digest, str) or not _SHA256.fullmatch(declared_digest)
    ):
        report.error("module.package-sha256", path,
                     "package.sha256 must be 64 hexadecimal characters")

    if not identifier or not version:
        return
    expected = f"{identifier}-{version}.tar.gz"
    try:
        parts = urlsplit(package_url)
    except ValueError:
        report.error("module.package-url", path, "package.url is not a valid URL")
        return
    absolute = parts.scheme in _ABSOLUTE_PACKAGE_SCHEMES
    basename = parts.path.rsplit("/", 1)[-1]
    if absolute:
        if not parts.path:
            report.error("module.package-url", path, "absolute package.url needs a path")
        elif not basename:
            report.error("module.package-url", path, "absolute package.url needs a basename")
    else:
        if package_url.startswith("/") or ".." in parts.path.split("/"):
            report.error("module.package-url", path, "relative package.url must stay inside the registry")
        elif basename != expected:
            report.error("module.package-url", path,
                         f"package.url must end in {expected}, found {basename}")
        elif declared_digest and isinstance(declared_digest, str) and _SHA256.fullmatch(declared_digest):
            archive = path.parent.parent / package_url
            if archive.is_file():
                actual = sha256_file(archive)
                if actual != declared_digest.lower():
                    report.error("module.package-digest", path,
                                 f"package.sha256 {declared_digest.lower()} does not match "
                                 f"{actual} for {package_url}")
            else:
                report.warning("module.package-missing", path,
                               f"declares package.sha256 but {package_url} is not staged")


def _check_feed(path: Path, report: Report) -> None:
    if not path.is_file():
        report.error("feed.missing", path, "feeds/recipes.json is required")
        return
    document = _load(path, report)
    if document is None:
        return
    report.counts["feeds"] += 1
    report.facts["feed"] = {"release": document.get("release"), "sha256": document.get("sha256")}

    expected = ["asset", "id", "release", "schemaVersion", "sha256"]
    if sorted(document) != expected:
        report.error("feed.shape", path, "pin must carry exactly " + ", ".join(expected))
        return
    if document["schemaVersion"] != 1 or isinstance(document["schemaVersion"], bool):
        report.error("feed.schema-version", path, "schemaVersion must be 1")
    if document["id"] != path.stem:
        report.error("feed.id", path, f"id must be {path.stem!r}")
    if not isinstance(document["release"], str) or not _FEED_RELEASE.fullmatch(document["release"]):
        report.error("feed.release", path, "release must be a modules-v* or feed-v* tag")
    if not isinstance(document["asset"], str) or not _FEED_ASSET.fullmatch(document["asset"]):
        report.error("feed.asset", path, "asset must be a recipe-packs-*.tar.gz basename")
    if not isinstance(document["sha256"], str) or not _LOWERCASE_SHA256.fullmatch(document["sha256"]):
        report.error("feed.sha256", path, "sha256 must be 64 lowercase hex characters")
    elif document["sha256"] == "0" * 64:
        report.warning("feed.unpinned", path,
                       "feed digest is the all-zero template; a tagged release refuses it")


def _check_revocations(path: Path, report: Report) -> None:
    if not path.is_file():
        return
    document = _load(path, report)
    if document is None:
        return
    report.counts["revocations"] += 1
    expected = {
        "domain", "expiresAt", "issuedAt", "kind", "revoked", "schemaVersion",
        "sequence", "signatureAlgorithm", "signer", "signature",
    }
    unknown = set(document) - expected
    missing = expected - set(document)
    if unknown or missing:
        report.error("revocations.shape", path,
                     "fields must be exactly " + ", ".join(sorted(expected)))
        return
    if document["schemaVersion"] != 2 or isinstance(document["schemaVersion"], bool):
        report.error("revocations.schema-version", path,
                     "schemaVersion must be exactly 2; schema 1 is refused at the Stage 3 cut")
    if document["kind"] != "re.module-revocations":
        report.error("revocations.kind", path, "kind must be re.module-revocations")
    if document["signatureAlgorithm"] != "ecdsa-p256-sha256":
        report.error("revocations.algorithm", path, "signatureAlgorithm must be ecdsa-p256-sha256")
    domain = document["domain"]
    if not isinstance(domain, str) or len(domain) > 128 or not _CANONICAL_IDENTIFIER.fullmatch(domain):
        report.error("revocations.domain", path, "domain must be a canonical domain identifier")
    elif domain != "rook":
        report.error(
            "revocations.domain", path,
            "tracked registry revocations must use the canonical 'rook' domain (matches OfficialEnrollment)")
    sequence = document["sequence"]
    if (
        isinstance(sequence, bool)
        or not isinstance(sequence, int)
        or not 1 <= sequence <= (1 << 63) - 1
    ):
        report.error("revocations.sequence", path, "sequence must be an integer >= 1")
    signer = document["signer"]
    if not isinstance(signer, str) or not _LOWERCASE_SHA256.fullmatch(signer):
        report.error("revocations.signer", path, "signer must be a lowercase 64-hex SHA-256 fingerprint")
    revoked = document["revoked"]
    if not isinstance(revoked, list):
        report.error("revocations.revoked", path, "revoked must be an array")
    elif len(revoked) > 512:
        report.error("revocations.revoked", path, "revoked must carry at most 512 entries")
    else:
        previous = None
        for entry in revoked:
            if not isinstance(entry, dict):
                report.error("revocations.revoked", path,
                             "each revoked entry must be an id/version/sha256/reason object")
                break
            if set(entry) != {"id", "version", "sha256", "reason"}:
                report.error("revocations.revoked", path,
                             "revoked entries must carry exactly id, version, sha256 and reason")
                break
            entry_id = entry.get("id")
            if (
                not isinstance(entry_id, str)
                or len(entry_id) > 128
                or not _CANONICAL_IDENTIFIER.fullmatch(entry_id)
            ):
                report.error("revocations.revoked", path,
                             "each revoked entry needs a safe module id")
                break
            entry_version = entry.get("version")
            if entry_version is not None and (
                not isinstance(entry_version, str)
                or len(entry_version) > 64
                or not _REVOCATION_VERSION.fullmatch(entry_version)
            ):
                report.error("revocations.revoked", path,
                             f"revoked entry '{entry_id}' version must be a semantic version")
                break
            entry_digest = entry.get("sha256")
            if entry_digest is not None and (
                not isinstance(entry_digest, str) or not _LOWERCASE_SHA256.fullmatch(entry_digest)
            ):
                report.error("revocations.revoked", path,
                             f"revoked entry '{entry_id}' sha256 must be lowercase 64 hexadecimal characters")
                break
            entry_reason = entry.get("reason")
            if not isinstance(entry_reason, str):
                report.error("revocations.revoked", path,
                             f"revoked entry '{entry_id}' reason must be a string")
                break
            problem = _safe_text(entry_reason, 512, required=True)
            if problem:
                report.error("revocations.revoked", path,
                             f"revoked entry '{entry_id}' reason {problem}")
                break
            current = (
                entry["id"].encode("utf-16-be", "surrogatepass"),
                (entry_version or "").encode("utf-16-be", "surrogatepass"),
                (entry_digest or "").encode("utf-16-be", "surrogatepass"),
                entry_reason.encode("utf-16-be", "surrogatepass"),
            )
            if previous is not None and current <= previous:
                report.error("revocations.revoked", path,
                             "revoked entries must be in canonical sorted unique order")
                break
            previous = current
    signature = document["signature"]
    if signature is not None and not isinstance(signature, str):
        report.error("revocations.signature", path, "signature must be a string or null")
    elif not signature:
        report.warning("revocations.unsigned", path,
                       "tracked revocation snapshot is unsigned; sign with the revocation key before release")

    issued = _parse_timestamp(document["issuedAt"])
    expires = _parse_timestamp(document["expiresAt"])
    if issued is None:
        report.error("revocations.issued-at", path, "issuedAt must be an ISO-8601 timestamp with a zone")
    if expires is None:
        report.error("revocations.expires-at", path, "expiresAt must be an ISO-8601 timestamp with a zone")
    if issued is not None and expires is not None:
        if expires <= issued:
            report.error("revocations.window", path, "expiresAt must be after issuedAt")
        now = datetime.now(timezone.utc)
        report.facts["revocations"] = {
            "issuedAt": document["issuedAt"],
            "expiresAt": document["expiresAt"],
            "expired": expires <= now,
            "entries": len(revoked) if isinstance(revoked, list) else None,
        }
        if expires <= now:
            report.warning("revocations.expired", path, "the tracked snapshot has already expired")


def check_quality(root: Path) -> Report:
    report = Report()
    registries = root / "registries"
    sources = sorted(registries.glob("*/source.json"))
    if not sources:
        report.error("registry.none", registries, "no registries/*/source.json found")
    report.counts["registries"] = len(sources)

    for source_path in sources:
        source = _check_source(source_path, report)
        if source is None:
            continue
        seen: dict[str, Path] = {}
        for module_path in sorted((source_path.parent / "modules").glob("*.json")):
            _check_module(module_path, source_path.parent.name, seen, report)
            report.counts["modules"] += 1

    _check_feed(root / "feeds" / "recipes.json", report)
    _check_revocations(root / "revocations.json", report)
    return report


def _print_report(report: Report) -> None:
    for warning in report.warnings:
        print(f"quality: warning [{warning['code']}] {warning['path']}: {warning['message']}")
    for error in report.errors:
        print(f"quality: error [{error['code']}] {error['path']}: {error['message']}")
    counts = report.counts
    print(
        "quality: checked "
        f"{counts['registries']} registries, {counts['modules']} modules, "
        f"{counts['feeds']} feed(s), {counts['revocations']} revocation snapshot(s): "
        f"{len(report.errors)} error(s), {len(report.warnings)} warning(s)"
    )
    facts = report.facts.get("revocations")
    if facts:
        state = "expired" if facts["expired"] else "valid"
        print(f"quality: revocations expiresAt={facts['expiresAt']} ({state}, "
              f"{facts['entries']} entr(y/ies))")
    if report.ok:
        print("QUALITY GREEN")
    else:
        print("QUALITY RED")


def _self_test() -> int:
    """Prove broken copies are refused, using a temporary tree."""
    failures: list[str] = []
    project = {"id": "demo.tools", "name": "Demo Tools"}
    credit = {"name": "Demo team", "role": "Maintainer"}
    for case, fields in (
        ("uppercase id", {"id": "Demo"}),
        ("surrounding space", {"name": " Demo"}),
        ("UTF-16 limit", {"name": "a" * 99 + "\U00010400"}),
        ("line separator", {"summary": "one\u2028two"}),
        ("bidi override", {"publisher": "Studio\u202eName"}),
        ("control", {"organization": "Studio\x80Name"}),
        ("empty credits", {"credits": []}),
        ("too many credits", {"credits": [credit] * 17}),
        ("missing role", {"credits": [{"name": "Demo team"}]}),
        ("extra credit field", {"credits": [{**credit, "link": "https://example.org"}]}),
        ("invalid status", {"maintenance": "official"}),
        ("unknown field", {"tier": "official"}),
        ("relative URL", {"homepage": "/project"}),
        ("missing host", {"homepage": "https:///project"}),
        ("wrong scheme", {"source": "http://example.org"}),
        ("credentials", {"support": "https://user@example.org"}),
        ("invalid port", {"community": "https://example.org:99999"}),
        ("backslash", {"support": "https://example.org\\path"}),
        ("whitespace", {"source": "https://example.org/bad path"}),
    ):
        if not _project_error({**project, **fields}):
            failures.append(f"accepted project with {case}")
    with tempfile.TemporaryDirectory(prefix="rook-registry-quality.") as work:
        base = Path(work)
        for name, source_tier, digest, module_extra, expected_code, source_extra in (
            ("digest", "official", "0" * 64, {}, "module.package-digest", {}),
            ("entry", "nonsense", None, {}, "source.tier", {}),
            ("triggers", "official", None,
             {"triggers": ["app-installed:steam", "app-installed:discord"]}, "module.triggers", {}),
            ("project", "official", None, {"project": {"id": "demo"}}, "module.project", {}),
            ("dev-enabled", "official", None, {}, "source.developer-enabled",
             {"enabled": True, "channel": "developer", "developerOnly": True}),
            ("dev-pairing", "official", None, {}, "source.developer-channel",
             {"enabled": False, "channel": "developer"}),
            ("community-local", "community", None, {}, "source.community-local", {}),
            ("external-no-tier", None, None, {}, "source.tier",
             {"external": True, "url": "https://example.org/registry.json",
              "sha256": "b" * 64}),
            ("external-official", "official", None, {}, "source.external-tier",
             {"external": True, "url": "https://example.org/registry.json",
              "sha256": "b" * 64}),
            ("external-http", "community", None, {}, "source.external-url",
             {"external": True, "url": "http://example.org/registry.json",
              "sha256": "b" * 64}),
            ("external-unpinned", "community", None, {}, "source.external-sha256",
             {"external": True, "url": "https://example.org/registry.json"}),
            ("external-uppercase", "community", None, {}, "source.external-sha256",
             {"external": True, "url": "https://example.org/registry.json",
              "sha256": "B" * 64}),
            ("external-zero", "community", None, {}, "source.external-unpinned",
             {"external": True, "url": "https://example.org/registry.json",
              "sha256": "0" * 64}),
            ("external-claim", "community", None, {}, "source.unknown-field",
             {"external": True, "url": "https://example.org/registry.json",
              "sha256": "b" * 64, "verified": True}),
            ("external-local", "community", None, {}, "source.external-local",
             {"external": True, "url": "https://example.org/registry.json",
              "sha256": "b" * 64}),
        ):
            root = base / name
            registry = root / "registries" / "demo"
            registry.mkdir(parents=True)
            source = {
                "id": "demo",
                "displayName": "Demo",
                "publisher": "Rook Studio",
                "tier": source_tier,
                **source_extra,
            }
            (registry / "source.json").write_text(json.dumps(source) + "\n", encoding="utf-8")
            external_case = source_extra.get("external") is True
            if not external_case or name == "external-local":
                modules = registry / "modules"
                modules.mkdir()
                package = {"url": "packages/demo-0.1.0.tar.gz"}
                if digest is not None:
                    package["sha256"] = digest
                module = {
                    "id": "demo",
                    "version": "0.1.0",
                    "kind": "extension",
                    "displayName": "Demo",
                    "summary": "Demo module",
                    "package": package,
                    "minHostApi": 3,
                    "license": "MPL-2.0",
                    **module_extra,
                }
                (modules / "demo.json").write_text(json.dumps(module) + "\n", encoding="utf-8")
                if digest is not None:
                    packages = registry / "packages"
                    packages.mkdir()
                    (packages / "demo-0.1.0.tar.gz").write_bytes(b"not the declared bytes")
            result = check_quality(root)
            codes = {finding["code"] for finding in result.errors}
            if expected_code not in codes:
                failures.append(f"{name}: expected {expected_code}, saw {sorted(codes)}")

        ok_root = base / "external-ok"
        ok_registry = ok_root / "registries" / "community-demo"
        ok_registry.mkdir(parents=True)
        (ok_registry / "source.json").write_text(json.dumps({
            "id": "community-demo",
            "displayName": "Community demo",
            "publisher": "Demo author",
            "tier": "community",
            "external": True,
            "enabled": True,
            "url": "https://example.org/community-demo/registry.json",
            "sha256": "b" * 64,
            "tags": ["demo"],
            "homepage": "https://example.org/community-demo",
        }) + "\n", encoding="utf-8")
        (ok_root / "feeds").mkdir()
        (ok_root / "feeds" / "recipes.json").write_text(json.dumps({
            "schemaVersion": 1,
            "id": "recipes",
            "release": "feed-v2026-01-01.1",
            "asset": "recipe-packs-feed-v2026-01-01.1.tar.gz",
            "sha256": "0" * 64,
        }) + "\n", encoding="utf-8")
        result = check_quality(ok_root)
        if not result.ok:
            failures.append(
                "external-ok: valid external community source was rejected: "
                + ", ".join(finding["code"] for finding in result.errors)
            )
    if failures:
        for failure in failures:
            print(f"quality: self-test FAIL: {failure}", file=sys.stderr)
        return 1
    print(
        "quality: self-test PASS (broken digest, broken entry, invalid projects, unsorted triggers, "
        "developer-channel mismatches, external tier/url/digest/claim/local-file defects are refused; "
        "a valid external community source is accepted)"
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=".", help="registry checkout root (default: .)")
    parser.add_argument("--json", action="store_true", help="print one JSON object")
    parser.add_argument("--self-test", action="store_true",
                        help="run the negative probe against a temporary copy and exit")
    arguments = parser.parse_args()

    if arguments.self_test:
        return _self_test()

    root = Path(arguments.root).resolve()
    report = check_quality(root)
    if arguments.json:
        payload = {
            "ok": report.ok,
            "counts": report.counts,
            "errors": report.errors,
            "warnings": report.warnings,
            "facts": report.facts,
        }
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        _print_report(report)
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
