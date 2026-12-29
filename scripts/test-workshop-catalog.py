#!/usr/bin/env python3
"""Offline Workshop catalog tests, including a reviewed child under a throwaway authority."""

import base64
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from runpy import run_path

from _registry_common import csharp_timestamp, openssl
from workshop_catalog import projects

HERE = Path(__file__).resolve().parent


def _offer(identifier, **fields):
    return {
        "id": identifier, "version": "1.2.0", "kind": "extension", "minHostApi": 5,
        "displayName": "Star maps", "summary": "Browse local maps.", "license": "MIT",
        "package": {"url": f"packages/{identifier}-1.2.0.tar.gz"},
    } | fields


class WorkshopCatalog(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def source(self, name, **fields):
        directory = self.root / "registries" / name
        directory.mkdir(parents=True, exist_ok=True)
        data = {"id": name, "publisher": "Sky Studio", "displayName": name, "tier": "official"}
        (directory / "source.json").write_text(json.dumps(data | fields), encoding="utf-8")
        return directory

    def local(self, directory, offer):
        modules = directory / "modules"
        modules.mkdir(exist_ok=True)
        path = modules / (offer["id"] + ".json")
        path.write_text(json.dumps(offer), encoding="utf-8")
        return path

    def test_project_preserves_roles_and_module_specific_links_without_staging(self):
        directory = self.source("maps", tags=["space", "import"])
        author = {"name": "Alex", "role": "Author"}
        artist = {"name": "Alex", "role": "Artist"}
        translator = {"name": "Ari", "role": "Translation"}
        shared = {"id": "atlas", "name": "Atlas", "publisher": "Former publisher",
                  "organization": "Sky Team", "homepage": "https://maps.example/"}
        first = _offer("maps.base", tags=["space"], source="https://code.example/base",
                       project=shared | {"credits": [author], "support": "https://maps.example/help"})
        second = _offer("maps.extra", tags=["tools"], source="https://code.example/extra",
                        project=shared | {"credits": [author, artist, translator], "summary": "Atlas tools",
                                          "support": "https://maps.example/extra"})
        self.local(directory, second)
        self.local(directory, first)
        project, = projects(self.root)
        self.assertEqual(project["publisher"], "Sky Studio")
        self.assertEqual(project["organization"], "Sky Team")
        self.assertEqual(project["summary"], "Atlas tools")
        self.assertEqual(project["credits"], [author, artist, translator])
        self.assertEqual(project["tags"], ["import", "space", "tools"])
        self.assertNotIn("support", project)
        self.assertEqual(project["homepage"], shared["homepage"])
        self.assertEqual(project["modules"], [
            {key: value for key, value in item.items() if key != "package"} for item in (first, second)
        ])

    def test_fallback_and_hidden_sources(self):
        self.source("dev")
        self.source("private", developerOnly=True, channel="developer", enabled=False)
        self.source("withdrawn", tier="community", external=True, enabled=False)
        self.local(self.source("maps"), _offer("maps.classic", homepage="https://classic.example/"))
        project, = projects(self.root)
        self.assertEqual((project["registry"], project["id"], project["name"], project["summary"]),
                         ("maps", "maps.classic", "Star maps", "Browse local maps."))
        self.assertEqual(project["homepage"], "https://classic.example/")
        self.assertEqual(project["credits"], [])
        self.assertNotIn("organization", project)

    def test_refuse_ambiguous_routes_and_duplicate_keys(self):
        directory = self.source("maps")
        self.local(directory, _offer("maps", project={"id": "maps.extra", "name": "Atlas"}))
        for offer in (_offer("maps.extra"),
                      _offer("maps.extra", project={"id": "maps.extra", "name": "Other"}),
                      _offer("maps.EXTRA")):
            with self.subTest(offer=offer):
                other = self.local(directory, offer)
                with self.assertRaisesRegex(SystemExit, "project route"):
                    projects(self.root)
                other.unlink()
        duplicate = directory / "modules" / "other.json"
        duplicate.write_text(json.dumps(_offer("maps", version="2.0.0")), encoding="utf-8")
        with self.assertRaisesRegex(SystemExit, "duplicate module"):
            projects(self.root)
        duplicate.write_text('{"id":"maps","id":"maps.other"}', encoding="utf-8")
        with self.assertRaisesRegex(SystemExit, "duplicate JSON key"):
            projects(self.root)

    def test_refuse_unsafe_routes_links_and_symlinks(self):
        directory = self.source("maps")
        for fields in ({"project": {"id": identifier, "name": "Maps"}}
                       for identifier in ("../escape", "escape.", "con.txt", "%2e%2e")):
            with self.subTest(fields=fields):
                self.local(directory, _offer("maps", **fields))
                with self.assertRaises(SystemExit):
                    projects(self.root)
        for link in ("javascript:alert(1)", "https://a@example.org", "https://host:99999",
                     "https://host\\other", "https://host/a b"):
            for fields in ({"source": link}, {"project": {"id": "maps", "name": "Maps", "community": link}}):
                with self.subTest(fields=fields):
                    self.local(directory, _offer("maps", **fields))
                    with self.assertRaises(SystemExit):
                        projects(self.root)
        entry = self.local(directory, _offer("maps"))
        entry.symlink_to(entry.rename(self.root / "outside.json"))
        with self.assertRaisesRegex(SystemExit, "regular file"):
            projects(self.root)

    def test_community_requires_a_reviewed_external_snapshot(self):
        directory = self.source("indie", tier="community")
        self.local(directory, _offer("indie"))
        with self.assertRaisesRegex(SystemExit, "external"):
            projects(self.root)
        self.source("indie", tier="community", external=True)
        with self.assertRaisesRegex(SystemExit, "reviewed"):
            projects(self.root)

    def test_reviewed_project_is_not_merged_or_ranked_below_official_namesake(self):
        # Run a disposable checkout so the real checker resolves its own authority
        # key. No override for the production key is exposed by the catalog.
        scripts = self.root / "scripts"
        shutil.copytree(HERE, scripts, ignore=shutil.ignore_patterns("__pycache__", "*.sh", "test-*"))
        keys = self.root / "keys"
        keys.mkdir()
        private = keys / "authority.pem"
        openssl(["openssl", "genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256",
                 "-out", str(private)])
        openssl(["openssl", "pkey", "-in", str(private), "-pubout",
                 "-out", str(keys / "official-registry-public.pem")])
        self.local(self.source("official"), _offer("official", project={"id": "indie", "name": "Zephyr"}))
        offer = _offer("indie.maps", project={"id": "indie", "name": "atlas", "publisher": "Sky Studio",
                                              "credits": [{"name": "Alex", "role": "Author"}]})
        offer["package"]["sha256"] = hashlib.sha256(b"package").hexdigest()
        now = datetime.now(timezone.utc)
        child = {
            "kind": "re.module-registry", "schemaVersion": 3, "name": "Atlas",
            "issuedAt": csharp_timestamp(now - timedelta(hours=1)),
            "expiresAt": csharp_timestamp(now + timedelta(days=1)),
            "signatureAlgorithm": "ecdsa-p256-sha256", "modules": [offer],
        }
        canonical = run_path(str(HERE / "build-registry.py"))["canonical"]
        signature = openssl(["openssl", "dgst", "-sha256", "-sign", str(private)], canonical(child))
        child["signature"] = base64.b64encode(signature).decode("ascii")
        raw = json.dumps(child).encode()
        directory = self.source("indie", tier="community", external=True, sha256=hashlib.sha256(raw).hexdigest(),
                                url="https://indie.example/registry.json")
        snapshot = directory / "reviewed.json"
        snapshot.write_bytes(raw)
        command = [sys.executable, "-c", "from pathlib import Path; from workshop_catalog import projects; "
                   "print([(p['registry'], p['tier'], p['name']) for p in projects(Path('..'))])"]
        result = subprocess.run(command, cwd=scripts, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines()[-1],
                         "[('indie', 'community', 'atlas'), ('official', 'official', 'Zephyr')]")
        offer["project"]["credits"][0]["name"] = "Impostor"
        snapshot.write_bytes(json.dumps(child).encode())
        result = subprocess.run(command, cwd=scripts, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("sha256", result.stderr)


if __name__ == "__main__":
    unittest.main()
