#!/usr/bin/env python3
"""Build a signed schema-1 domain enrollment statement (`re.module-domain-enrollment`).

Canonical JSON matches `Re.Modules.ModuleRevocationV2` exactly. The ECDSA P-256/SHA-256
signature covers `rook.module.revocation.v2\n` followed by the unsigned canonical bytes.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

KIND = "re.module-domain-enrollment"
ALGORITHM = "ecdsa-p256-sha256"
_SAFE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
_NS = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,127}$")
_HEX = re.compile(r"^[0-9a-f]{64}$")


def key_fingerprint(path: str, *, is_private: bool) -> str:
    args = ["openssl", "pkey", "-in", path]
    if is_private:
        args += ["-pubout", "-outform", "DER"]
    else:
        args += ["-pubin", "-outform", "DER"]
    result = subprocess.run(args, check=False, capture_output=True)
    if result.returncode != 0:
        raise SystemExit(f"build-enrollment: cannot read key {path}: {result.stderr.decode('utf-8', 'replace').strip()}")
    return hashlib.sha256(result.stdout).hexdigest()


def timestamp(value: datetime) -> str:
    value = value.astimezone(timezone.utc)
    return value.strftime("%Y-%m-%dT%H:%M:%S") + f".{value.microsecond:06d}0Z"


def q(value: str) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True, help="JSON enrollment config with domains")
    parser.add_argument("--key", help="ECDSA P-256 enrollment signing private PEM")
    parser.add_argument("--out", default="enrollment.json")
    parser.add_argument("--issued-at")
    parser.add_argument("--expires-days", type=int, default=90)
    args = parser.parse_args()

    try:
        config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise SystemExit(f"build-enrollment: {args.config}: {error}")
    if not isinstance(config, dict) or not isinstance(config.get("domains"), list) or not config["domains"]:
        raise SystemExit("build-enrollment: config needs a non-empty domains array")
    issued = (
        datetime.fromisoformat(args.issued_at.replace("Z", "+00:00"))
        if args.issued_at
        else (datetime.fromisoformat(config["issuedAt"].replace("Z", "+00:00")) if config.get("issuedAt") else datetime.now(timezone.utc))
    ).replace(microsecond=0)
    expires = (
        datetime.fromisoformat(config["expiresAt"].replace("Z", "+00:00"))
        if config.get("expiresAt")
        else issued + timedelta(days=config.get("expiresDays", args.expires_days))
    )
    domains = []
    seen_ns: list[str] = []
    for index, raw in enumerate(config["domains"]):
        if not isinstance(raw, dict):
            raise SystemExit(f"build-enrollment: domain {index} must be an object")
        domain = raw.get("domain")
        authority = raw.get("authority")
        namespaces = raw.get("namespaces")
        if not isinstance(domain, str) or not _SAFE.fullmatch(domain):
            raise SystemExit(f"build-enrollment: invalid domain {domain!r}")
        if authority not in ("launcher", "official", "community"):
            raise SystemExit(f"build-enrollment: domain {domain} authority must be launcher, official or community")
        if not isinstance(namespaces, list) or not namespaces or any(
            not isinstance(ns, str) or not _NS.fullmatch(ns) for ns in namespaces
        ):
            raise SystemExit(f"build-enrollment: domain {domain} namespaces must be safe namespace strings")
        namespaces = sorted(namespaces)
        if len(set(namespaces)) != len(namespaces):
            raise SystemExit(f"build-enrollment: domain {domain} has duplicate namespaces")
        for ns in namespaces:
            for other in seen_ns:
                if ns == other or ns.startswith(other + ".") or ns.startswith(other + "/") or other.startswith(ns + ".") or other.startswith(ns + "/"):
                    raise SystemExit(f"build-enrollment: namespace {ns!r} overlaps {other!r}")
            if (ns == "rook" or ns.startswith("rook.") or ns.startswith("rook/")) and authority != "launcher":
                raise SystemExit(f"build-enrollment: reserved launcher namespace {ns!r} requires authority launcher")
            seen_ns.append(ns)
        def digest_field(field: str, path_field: str) -> str:
            value = raw.get(field)
            if value is None and raw.get(path_field):
                value = key_fingerprint(str(raw[path_field]), is_private=False)
            if not isinstance(value, str) or not _HEX.fullmatch(value):
                raise SystemExit(f"build-enrollment: domain {domain} needs {field} or {path_field}")
            return value
        domains.append({
            "authority": authority,
            "domain": domain,
            "namespaces": namespaces,
            "publisherKeySha256": digest_field("publisherKeySha256", "publisherKeyFile"),
            "revocationKeySha256": digest_field("revocationKeySha256", "revocationKeyFile"),
        })
    domains.sort(key=lambda item: item["domain"])
    if any(a["domain"] == b["domain"] for a, b in zip(domains, domains[1:])):
        raise SystemExit("build-enrollment: duplicate domain")
    issued_text, expires_text = timestamp(issued), timestamp(expires)
    if expires <= issued:
        raise SystemExit("build-enrollment: expiresAt must be after issuedAt")

    domain_json = ",".join(
        "{" + f"\"authority\":{q(d['authority'])},\"domain\":{q(d['domain'])},\"namespaces\":[" + ",".join(q(n) for n in d["namespaces"]) + f"],\"publisherKeySha256\":{q(d['publisherKeySha256'])},\"revocationKeySha256\":{q(d['revocationKeySha256'])}" + "}"
        for d in domains
    )
    unsigned = (
        "{"
        f"\"domains\":[{domain_json}],"
        f"\"expiresAt\":{q(expires_text)},"
        f"\"issuedAt\":{q(issued_text)},"
        f"\"kind\":{q(KIND)},"
        f"\"schemaVersion\":1,"
        f"\"signatureAlgorithm\":{q(ALGORITHM)}"
        "}"
    ).encode("utf-8")
    if args.key:
        result = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", args.key],
            input=b"rook.module.revocation.v2\n" + unsigned,
            check=False, capture_output=True,
        )
        if result.returncode != 0:
            sys.stderr.write(result.stderr.decode("utf-8", "replace"))
            raise SystemExit("build-enrollment: openssl signing failed")
        signature = base64.b64encode(result.stdout).decode("ascii")
        full = unsigned.replace(
            f",\"signatureAlgorithm\":{q(ALGORITHM)}".encode("utf-8"),
            f",\"signature\":{q(signature)},\"signatureAlgorithm\":{q(ALGORITHM)}".encode("utf-8"),
        )
    else:
        signature = None
        full = unsigned
    Path(args.out).write_bytes(full)
    signer = key_fingerprint(args.key, is_private=True) if args.key else "unsigned"
    print(f"wrote {args.out} ({len(domains)} domain(s), signer {signer})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
