#!/usr/bin/env python3
"""Exercise offline community intake and signed index routing with throwaway keys."""

from __future__ import annotations

import base64
import hashlib
import json
import io
import subprocess
import sys
import tarfile
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from _registry_common import (
    canonical_registry as canonical,
    csharp_timestamp,
    openssl,
    sign_registry_index,
)

HERE = Path(__file__).resolve().parent


def _key_pair(directory: Path, name: str) -> tuple[Path, Path]:
    private = directory / f"{name}.pem"
    public = directory / f"{name}-public.pem"
    openssl(["openssl", "genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256",
             "-out", str(private)])
    openssl(["openssl", "pkey", "-in", str(private), "-pubout", "-out", str(public)])
    return private, public


class CommunitySubmission(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        keys = tempfile.TemporaryDirectory()
        cls.addClassCleanup(keys.cleanup)
        cls.authority, cls.public = _key_pair(Path(keys.name), "authority")
        cls.publisher, cls.publisher_public = _key_pair(Path(keys.name), "publisher")

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        directory = self.root / "registries" / "indie"
        directory.mkdir(parents=True)
        self.source_path = directory / "source.json"
        self.reviewed = directory / "reviewed.json"
        self.index = self.root / "index.json"
        self.source = {
            "id": "indie", "displayName": "North Star", "publisher": "Indie Studio",
            "tier": "community", "external": True, "enabled": True,
            "url": "https://indie.example/releases/1/registry.json",
        }
        self.offer = {
            "id": "indie.maps", "version": "1.0.0", "kind": "extension",
            "displayName": "Star Maps", "summary": "Browse local maps.",
            "optional": True, "default": False, "minHostApi": 1, "license": "MIT",
            "project": {
                "id": "indie.atlas", "name": "North Star", "publisher": "Indie Studio",
                "credits": [{"name": "Alex", "role": "Author"}],
                "support": "https://indie.example/support",
            },
            "package": {"url": "packages/indie.maps-1.0.0.tar.gz",
                        "sha256": hashlib.sha256(b"package contents").hexdigest()},
        }
        self.now = datetime.now(timezone.utc)
        self.child = {
            "kind": "re.module-registry", "schemaVersion": 3, "name": "North Star",
            "issuedAt": csharp_timestamp(self.now - timedelta(hours=1)),
            "expiresAt": csharp_timestamp(self.now + timedelta(days=7)),
            "signatureAlgorithm": "ecdsa-p256-sha256", "modules": [self.offer],
        }

    def _pin(self, raw: bytes):
        self.reviewed.write_bytes(raw)
        self.source["sha256"] = hashlib.sha256(raw).hexdigest()
        self.source_path.write_text(json.dumps(self.source), encoding="utf-8")

    def _publish(self, key=None):
        signature = openssl(["openssl", "dgst", "-sha256", "-sign", str(key or self.authority)],
                            canonical(self.child))
        self.child["signature"] = base64.b64encode(signature).decode("ascii")
        self._pin(json.dumps(self.child).encode())

    def _command(self, script, *args, reject=None):
        result = subprocess.run([sys.executable, HERE / script, *args], cwd=self.root,
                                capture_output=True, text=True, check=False)
        if reject is None:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertNotIn("Traceback", result.stderr)
            if reject:
                self.assertIn(reject, result.stderr)

    def _check(self, reject=None, *, key=None, official=False):
        args = [] if official else ["--public-key", key or self.public]
        self._command("check-community-submission.py", "--source", self.source_path,
                      "--registry", self.reviewed, *args, reject=reject)

    def test_authority_is_not_the_publisher(self):
        self._publish(self.publisher)
        self._check("signature", official=True)
        self._check("signature")
        self._check(key=self.publisher_public)
        self._publish()
        self._check()
        self.child["modules"][0]["summary"] = "Not what the authority signed"
        self._pin(json.dumps(self.child).encode())
        self._check("signature")
        self.child["signature"] = None
        self._pin(json.dumps(self.child).encode())
        self._check("signature")

    def test_exact_bytes_bind_even_fields_outside_the_child_signature(self):
        self._publish()
        self.offer["project"]["credits"][0]["name"] = "Replacement"
        self.reviewed.write_bytes(json.dumps(self.child).encode())
        self._check("sha256")

    def test_duplicate_json_keys_are_not_last_wins(self):
        self._publish()
        for path in (self.source_path, self.reviewed):
            with self.subTest(path=path):
                data = path.read_bytes().replace(b'"publisher":', b'"publisher":"Other","publisher":', 1)
                if path == self.reviewed:
                    self._pin(data)
                else:
                    path.write_bytes(data)
                self._check("duplicate JSON key")

    def test_asset_entry_cannot_declare_dependencies(self):
        self.offer.update(kind="assets", dependencies=[{"id": "base", "range": "*"}])
        self._publish()
        self._check("asset entries cannot declare module dependencies")

    def test_only_active_external_community_sources(self):
        self._publish()
        for change in ({"enabled": False}, {"external": False}, {"tier": "official"},
                       {"url": "http://indie.example/registry.json"},
                       {"url": "https://user:password@indie.example/registry.json"},
                       {"channel": "developer", "developerOnly": True}):
            with self.subTest(change=change):
                self.source_path.write_text(json.dumps(self.source | change), encoding="utf-8")
                self._check("community submission")

    def test_current_ordered_lifetime(self):
        for start, end in ((-3, -1), (1, 3), (2, 1)):
            with self.subTest(start=start, end=end):
                self.child["issuedAt"] = csharp_timestamp(self.now + timedelta(days=start))
                self.child["expiresAt"] = csharp_timestamp(self.now + timedelta(days=end))
                self._publish()
                self._check("issuedAt")
        self.child["issuedAt"] = "2026-01-01T00:00:00"
        self._pin(json.dumps(self.child).encode())
        self._check("issuedAt")

    def test_truncated_existing_project_media_is_repaired(self):
        project = self.offer["project"]
        project.update(logo="images/mark.png")
        data = b"\x89PNG\r\n\x1a\nmedia payload"
        digest = hashlib.sha256(data).hexdigest()
        (self.root / "modules").mkdir()
        (self.root / "packages").mkdir()
        entry = self.root / "modules" / "indie.maps.json"
        entry.write_text(json.dumps(self.offer))
        archive = self.root / self.offer["package"]["url"]
        with tarfile.open(archive, "w:gz") as tar:
            member = tarfile.TarInfo("indie.maps/images/mark.png")
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))
        media = self.root / "media"
        media.mkdir()
        target = media / digest
        target.write_bytes(data[:5])
        self._command("build-registry.py", "--dir", self.root)
        self.assertEqual(target.read_bytes(), data)
        self.assertEqual([path.name for path in media.iterdir()], [digest])
        self._command("build-registry.py", "--dir", self.root)
        candidate = json.loads((self.root / "registry.json").read_bytes())["modules"][0]
        self.assertEqual(candidate["projectMedia"]["images/mark.png"], digest)

    def test_preview_publication_and_review(self):
        project = self.offer["project"]
        project.update(logo="images/mark.png", gallery=["first.webp", "second.jpg"])
        images = {"images/mark.png": b"logo", "first.webp": b"first", "second.jpg": b"second"}
        (self.root / "modules").mkdir()
        (self.root / "packages").mkdir()
        entry = self.root / "modules" / "indie.maps.json"
        entry.write_text(json.dumps(self.offer))
        archive = self.root / self.offer["package"]["url"]
        with tarfile.open(archive, "w:gz") as tar:
            for name, data in images.items():
                member = tarfile.TarInfo(f"indie.maps/{name}")
                member.size = len(data)
                tar.addfile(member, io.BytesIO(data))
        self._command("build-registry.py", "--dir", self.root)
        candidate = json.loads((self.root / "registry.json").read_text())["modules"][0]
        self.child["modules"] = [candidate]
        self._publish()
        self._check()
        for name, data in images.items():
            digest = candidate["projectMedia"][name]
            self.assertEqual(digest, hashlib.sha256(data).hexdigest())
            self.assertEqual((self.root / "media" / digest).read_bytes(), data)
        candidate["projectMedia"]["first.webp"] = "https://example.org/track"
        self._publish()
        self._check("projectMedia")
        for change in ({"logo": "../image.png"}, {"gallery": ["a.jpg", "A.jpg"]},
                       {"gallery": ["https://example.org/a.png"]}, {"logo": "absent.png"}):
            entry.write_text(json.dumps(self.offer | {"project": project | change}))
            self._command("build-registry.py", "--dir", self.root, reject="project")

    def test_namespaces_credits_and_offer_uniqueness(self):
        project = self.offer["project"]
        dependency = {"id": "indie.base", "range": "*"}
        for change, reason in (
            ({"id": "independent.maps"}, "namespace"),
            ({"project": project | {"id": "other.atlas"}}, "namespace"),
            ({"project": project | {"publisher": "Other"}}, "project.publisher"),
            ({"project": project | {"credits": []}}, "project.credits"),
            ({"project": {k: v for k, v in project.items() if k != "credits"}}, "project.credits"),
            ({"project": project | {"credits": project["credits"] * 2}}, "duplicate"),
            ({"project": project | {"support": "http://insecure.example/"}}, "project.support"),
            ({"tags": ["tools", "tools"]}, "duplicate"),
            ({"dependencies": [dependency, dependency]}, "duplicate"),
        ):
            with self.subTest(change=change):
                self.child["modules"] = [self.offer | change]
                self._publish()
                self._check(reason)
        self.child["modules"] = []
        self._publish()
        self._check("nonempty")
        del self.offer["project"]
        self.child["modules"] = [self.offer]
        self._publish()
        self._check("project")

    def test_one_version_per_id_but_projects_can_ship_several_modules(self):
        self.child["modules"].append(self.offer | {"id": "indie"})
        self._publish()
        self._check()
        for version in ("1.0.0", "2.0.0"):
            with self.subTest(version=version):
                self.child["modules"][1] = self.offer | {"version": version}
                self._publish()
                self._check("duplicate module")

    def test_package_location_and_digest(self):
        package = self.offer["package"]
        package["url"] = "https://cdn.indie.example/maps.tar.gz"
        self._publish()
        self._check()
        package["sha256"] = "0" * 64
        self._publish()
        self._check("package.sha256")
        package["sha256"] = hashlib.sha256(b"package contents").hexdigest()
        for url in ("http://cdn.example/p", "file:///tmp/p", "https://user@cdn.example/p",
                    "https://cdn.example:99999/p", "//cdn.example/p", "/p", "../p", "a/../p",
                    "a/%2e%2e/p", "a%2fp", "a\\p", "C:/p", "a//p", "p?q=1", "p#part"):
            with self.subTest(url=url):
                package["url"] = url
                self._publish()
                self._check("package.url")

    def _build(self, *, public=None, reject=None):
        self._command("build-registry-set.py", "--root", self.root, "--key", self.authority,
                      "--community-public-key", public or self.public, reject=reject)

    def _validate(self, *, public=None, reject=None):
        self._command("validate-release-tree.py", "--root", self.root, "--public-key",
                      public or self.public, reject=reject)

    def test_signed_external_route_must_still_be_listed(self):
        self._publish()
        self._build()
        self._validate()
        route, = json.loads(self.index.read_bytes())["registries"]
        for field in ("url", "tier", "publisher", "sha256"):
            self.assertEqual(route[field], self.source[field])
        self.assertFalse(self.reviewed.with_name("registry.json").exists())
        self.source_path.unlink()
        self._validate(reject="")

    def test_reviewed_snapshot_required_at_build_and_release(self):
        self._publish()
        self._build()
        self.reviewed.write_bytes(self.reviewed.read_bytes() + b"\n")
        self._validate(reject="")
        self._build(reject="")
        self.reviewed.unlink()
        self._validate(reject="")
        self._build(reject="")

    def test_stale_authority_cannot_be_rescued_by_a_fresh_index_signature(self):
        self._publish()
        self._build()
        self._validate(public=self.publisher_public, reject="")
        self._build(public=self.publisher_public, reject="")
        index = json.loads(self.index.read_bytes())
        self._publish(self.publisher)
        self._build(reject="")
        # Match both pins and sign the root correctly. Only the child key is wrong.
        index["registries"][0]["sha256"] = self.source["sha256"]
        sign_registry_index(index, str(self.authority))
        self.index.write_text(json.dumps(index), encoding="utf-8")
        self._validate(reject="")


if __name__ == "__main__":
    unittest.main()
