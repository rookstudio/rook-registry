#!/usr/bin/env python3
"""Exercise the output a browser receives, including a site hosted below a path prefix."""

import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from workshop_site import build


class Document(HTMLParser):
    def __init__(self, path):
        super().__init__()
        self.links = []
        self.text = []
        self.ids = set()
        self.feed(path.read_text(encoding='utf-8'))
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if 'id' in attrs:
            self.ids.add(attrs['id'])
        for name in ('href', 'src'):
            if name in attrs:
                self.links.append((tag, attrs[name]))

    def handle_data(self, data):
        self.text.append(data)


def listing(registry, tier='community'):
    return {
        'id': registry, 'registry': registry, 'publisher': 'Sky', 'tier': tier,
        'name': 'Atlas ' + registry, 'summary': 'Local maps', 'credits': [{'name': 'Ari', 'role': 'Artist'}],
        'support': 'https://help.example/', 'tags': [],
        'modules': [{'id': registry + '.one', 'kind': 'extension', 'version': '1.2.0', 'minHostApi': 5,
                     'displayName': 'One', 'summary': 'Open a map'}],
    }


class WorkshopSite(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.site = Path(temp.name)

    def test_same_credit_and_publisher_cannot_absorb_another_registry(self):
        catalog = [listing('one'), listing('two'), listing('tools', 'official'), listing('maps', 'official')]
        catalog[0]['credits'].append({'name': 'Ari', 'role': 'Translator'})
        build(self.site, catalog, [])
        for section in ('creators', 'publishers'):
            sections = []
            for path in (self.site / section).glob('*/index.html'):
                doc = Document(path)
                sections.append(sorted(t for t in doc.text if t.startswith('Atlas ')))
                if 'Atlas one' in doc.text and section == 'creators':
                    self.assertIn('Artist, Translator', doc.text)
            self.assertCountEqual(sections, [['Atlas one'], ['Atlas two'], ['Atlas maps', 'Atlas tools']])

    def test_crawl_nested_links_escaping_and_variant_help(self):
        catalog = [listing('one'), listing('two')]
        catalog[1]['modules'][0]['dependencies'] = [{'id': 'one.one', 'range': '>=1.0.0'}]
        unsafe = '\"><img src=\"https://outside.example/image\"> & test'
        catalog[0]['summary'] = unsafe
        catalog[0]['modules'][0]['project'] = {'support': 'https://help.example/one'}
        origin = 'https://site.example/workshop/'
        build(self.site, catalog, [], origin)
        pages = {p.parent.relative_to(self.site): Document(p) for p in self.site.rglob('index.html')}
        visited = set()
        todo = [Path('.')]
        while todo:
            path = todo.pop()
            if path in visited:
                continue
            visited.add(path)
            doc = pages[path]
            base = origin if path == Path('.') else origin + str(path) + '/'
            self.assertIn(('link', base), doc.links)
            for tag, link in doc.links:
                url = urljoin(base, link)
                if not url.startswith(origin):
                    self.assertEqual(tag, 'a', url)
                    self.assertTrue(url.startswith('https://'), url)
                    continue
                target = Path(urlsplit(url[len(origin):]).path)
                if tag == 'a':
                    self.assertIn(target, pages, url)
                    todo.append(target)
                    if fragment := urlsplit(url).fragment:
                        self.assertIn(fragment, pages[target].ids)
                elif tag != 'link' or url != base:
                    self.assertTrue((self.site / target).is_file(), url)
        self.assertEqual(visited, set(pages))
        first = pages[Path('projects/one/one')]
        self.assertIn(unsafe, first.text)
        self.assertIn(('a', 'https://help.example/one'), first.links)
        self.assertIn('Atlas two', first.text)
        self.assertNotIn('Fund this project', ''.join(first.text))

    def test_direct_funding_is_scoped_to_reviewed_recipient(self):
        item = {'publisher': 'Sky', 'tier': 'community', 'goal': 'Sponsor maps', 'url': 'https://fund.example/ari'}
        for change in ({'url': 'javascript:alert(1)'}, {'url': 'https://other.example@fund.example/'},
                       {'url': 'https://fund.example\\other'}, {'publisher': 'New owner'}, {'tier': 'official'}):
            with self.subTest(change=change), self.assertRaises(SystemExit):
                build(self.site, [listing('one')], [{'project': 'one/one', 'funding': item | change}])
        build(self.site, [listing('one'), listing('two')], [{'project': 'one/one', 'funding': item}])
        first = Document(self.site / 'projects/one/one/index.html')
        self.assertIn(('a', item['url']), first.links)
        self.assertIn('Sponsor maps', first.text)
        self.assertIn(('a', 'https://help.example/'), first.links)
        self.assertNotIn(('a', item['url']), Document(self.site / 'projects/two/two/index.html').links)

    def test_do_not_mix_with_an_older_site_after_withdrawal(self):
        build(self.site, [listing('one')], [])
        with self.assertRaisesRegex(SystemExit, 'empty directory'):
            build(self.site, [listing('two')], [])


if __name__ == '__main__':
    unittest.main()
