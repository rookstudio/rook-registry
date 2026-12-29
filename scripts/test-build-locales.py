#!/usr/bin/env python3
"""Exercise the installed localization CLI and the actual registry signer without a network."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parent
TOOL = ['--tool', os.environ['BABEL_TOOL']] if os.environ.get('BABEL_TOOL') else []


class LocaleStage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / 'Localization'
        self.source.mkdir()
        self.responses = self.root / 'answers' / 'demo'
        self.responses.mkdir(parents=True)
        self.out = self.root / 'registry'
        self.messages = {'demo.title': 'Title', 'demo.launch': 'Launch {game}'}
        (self.source / 'owner.json').write_text('{"id":"demo","version":"1.0.0"}')
        data = dict(format=1, locale='en', sourceLocale='en', messages=self.messages)
        (self.source / 'en.json').write_text(json.dumps(data))
        data['messages'] = dict(sorted(self.messages.items()))
        self.digest = 'sha256:' + hashlib.sha256(json.dumps(data, separators=(',', ':')).encode()).hexdigest()

    def author(self, messages):
        data = dict(format=1, locale='ru', sourceLocale='en', messages=messages,
                    provenance=dict(kind='human', sourceHash=self.digest))
        (self.source / 'ru.json').write_text(json.dumps(data))

    def generate(self, messages, success=True):
        (self.responses / 'ru.json').write_text(json.dumps(messages))
        run = subprocess.run([sys.executable, SCRIPTS / 'build-locales.py', '--locale', 'ru', '--responses',
                              self.responses.parent, '--version', '2.0.0', '--out', self.out, *TOOL,
                              self.source], capture_output=True, text=True)
        self.assertEqual(run.returncode == 0, success, run.stderr)
        if not success:
            self.assertFalse(self.out.exists())

    def test_policy_plans_each_required_locale_without_a_provider(self):
        policy = self.root / 'policy.json'
        policy.write_text('{"requiredLocales":["ru","de"]}')
        self.author({'demo.title': 'Titel'})
        output = subprocess.check_output([sys.executable, SCRIPTS / 'build-locales.py', '--plan',
                                          '--policy', policy, *TOOL, self.source], text=True)
        self.assertIn('ru: 1/2 missing', output)
        self.assertIn('de: 2/2 missing', output)

    def test_partial_author_overlay_becomes_signed_gap_only_offer(self):
        self.author({'demo.title': '\u041d\u0430\u0437\u0432\u0430\u043d\u0438\u0435'})
        answer = {'demo.launch': '\u0417\u0430\u043f\u0443\u0441\u0442\u0438\u0442\u044c {game}'}
        self.generate(answer)
        key = self.root / 'test.pem'
        subprocess.run(['openssl', 'ecparam', '-name', 'prime256v1', '-genkey', '-noout', '-out', key], check=True)
        subprocess.run([sys.executable, SCRIPTS / 'build-registry.py', '--dir', self.out, '--key', key], check=True)
        document = json.loads((self.out / 'registry.json').read_bytes())
        self.assertTrue(document['signature'])
        offer, = document['modules']
        self.assertEqual(offer['kind'], 'assets')
        archive = self.out / offer['package']['url']
        self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(), offer['package']['sha256'])
        with tarfile.open(archive) as package:
            entry, = json.load(package.extractfile('locale.json'))['catalogs']
            self.assertEqual(entry['catalog']['messages'], answer)
            self.assertEqual(entry['catalog']['provenance']['sourceHash'], self.digest)

    def test_no_overlay_and_complete_overlay(self):
        answer = {'demo.launch': '\u0417\u0430\u043f\u0443\u0441\u0442\u0438\u0442\u044c {game}', 'demo.title': '\u041d\u0430\u0437\u0432\u0430\u043d\u0438\u0435'}
        self.generate(answer)
        self.assertTrue((self.out / 'modules/locale.ru.json').exists())
        self.out = self.root / 'complete'
        self.author(answer)
        self.generate({})
        self.assertFalse(self.out.exists())

    def test_refuse_removed_argument_author_overwrite_and_stale_catalog(self):
        self.author({'demo.title': '\u041d\u0430\u0437\u0432\u0430\u043d\u0438\u0435'})
        self.generate({'demo.launch': '\u0417\u0430\u043f\u0443\u0441\u0442\u0438\u0442\u044c'}, False)
        self.generate({'demo.launch': '\u0417\u0430\u043f\u0443\u0441\u0442\u0438\u0442\u044c {game}', 'demo.title': '\u0417\u0430\u043c\u0435\u043d\u0430'}, False)
        self.digest = 'sha256:' + '0' * 64
        self.author({'demo.title': '\u041d\u0430\u0437\u0432\u0430\u043d\u0438\u0435'})
        self.generate({'demo.launch': '\u0417\u0430\u043f\u0443\u0441\u0442\u0438\u0442\u044c {game}'}, False)


if __name__ == '__main__':
    unittest.main()
