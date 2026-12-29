#!/usr/bin/env python3
"""Build Workshop as static pages, independently of release artifacts and signing keys."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from html import escape as e
from pathlib import Path
from urllib.parse import urlsplit

from _registry_common import atomic_copy_file, atomic_write_text, registry_text, source_https_url
from workshop_catalog import projects

ASSETS = Path(__file__).with_name('workshop')
ROOT = ASSETS.parent.parent
REPO = 'https://github.com/rookstudio/rook-registry'
GUIDE = REPO + '/blob/main/docs/registry.md'
DOCS = 'https://github.com/rookstudio/rook/blob/main/docs/'
INSTALL = DOCS + 'install.md'
SCENES = ('cavern', 'coast', 'grove', 'harbor', 'orbit', 'ridge')
ICONS = {
    'open': 'M6 18 18 6M6 6h12v12', 'next': 'm9 5 7 7-7 7', 'prev': 'm15 5-7 7 7 7',
    'arrow': 'M4 12h16m-7-7 7 7-7 7', 'search': 'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0Zm-2 5 6 6',
    'link': 'm10 14 4-4m-6 1-2 2a4 4 0 1 0 5 5l2-2m3-3 2-2a4 4 0 1 0-5-5l-2 2',
    'copy': 'M9 9h11v12H9zM5 15H3V3h11v2', 'heart': 'M12 21 3 12C-2 5 7 0 12 7c5-7 14-2 9 5z',
    'game': 'M8 6h8q4 0 5 6l1 5q0 5-6-1H8q-6 6-6 1l1-5q1-6 5-6ZM6 11h4m-2-2v4m7-1h.1m2-2h.1',
    'tool': 'M12 2 2 7l10 5 10-5zM2 12l10 5 10-5M2 17l10 5 10-5',
}


RESOURCE_LABELS = {'community': 'Community', 'support': 'Get help', 'source': 'Source code', 'homepage': 'Website'}

def icon(key):
    return (f'<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" '
            f'stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
            f'<path d="{ICONS[key]}"/></svg>')


def count(n, noun='project'):
    return f'{n} {noun}' + ('' if n == 1 else 's')


def external(label, url, css=''):
    return f'<a class="external {css}" href="{e(url)}" rel="noreferrer">{e(label)} {icon("open")}</a>'


def share():
    return f'<button data-share hidden>{icon("link")} Copy link</button>'


def key(p):
    return f'{p["registry"]}/{p["id"]}'


def route(p):
    return f'projects/{key(p)}/'


def kind(p):
    return 'game' if any(m['kind'] == 'game' for m in p['modules']) else 'tool'


def category(p):
    return 'Game integration' if kind(p) == 'game' else 'Tool'


def editorial(catalog, entries):
    """Only reviewed site metadata may select a funding destination. Never infer one from support."""
    lookup = {key(p): p for p in catalog}
    seen = set()
    for row in entries:
        ref = row['project']
        if ref in seen or ref not in lookup or row.keys() - {'project', 'art', 'funding'}:
            raise SystemExit(f'Invalid or duplicate Workshop entry: {ref}')
        seen.add(ref)
        project = lookup[ref]
        if 'art' in row:
            if row['art'] not in SCENES:
                raise SystemExit(f'Unknown artwork for {ref}')
            project['art'] = row['art']
        if 'funding' in row:
            item = row['funding']
            if (set(item) != {'publisher', 'tier', 'goal', 'url'} or item['publisher'] != project['publisher']
                    or item['tier'] != project['tier']):
                raise SystemExit(f'Review funding recipient for {ref}')
            registry_text(item['goal'], 'Funding goal', 160, required=True)
            url = source_https_url(item['url'], 'Funding destination')
            if '\\' in url or any(c.isspace() for c in url) or not urlsplit(url).hostname.isascii():
                raise SystemExit(f'Invalid funding destination for {ref}')
            project['funding'] = item


def scene(p):
    return p.get('art') or SCENES[sum(key(p).encode()) % len(SCENES)]


def profile_path(p, name=None):
    # Credits are publisher statements, not global accounts. Independent feeds cannot claim a namesake.
    scope = [p['tier'], p['publisher'], p['registry'] if p['tier'] == 'community' else '', name]
    suffix = hashlib.sha256(json.dumps(scope).encode()).hexdigest()[:12]
    slug = re.sub('[^a-z0-9]+', '-', (name or p['publisher']).lower()).strip('-')[:48]
    group = 'creators' if name else 'publishers'
    return f'{group}/{slug + "-" if slug else ""}{suffix}/'


def profiles(catalog):
    result = {}
    for p in catalog:
        for name in [None, *dict.fromkeys(c['name'] for c in p.get('credits', []))]:
            path = profile_path(p, name)
            result.setdefault(path, (name, []))[1].append(p)
    return result


def profile_link(base, p, name=None):
    return f'<a href="{base}{profile_path(p, name)}">{e(name or p["publisher"])}</a>'


def byline(base, p):
    credits = p.get('credits', [])
    parts = [profile_link(base, p, credits[0]['name'])] if credits else []
    parts.append(profile_link(base, p))
    return '<span class="byline">' + ' <span>·</span> '.join(parts) + '</span>'


def artwork(base, art, lazy=False):
    loading = ' loading="lazy"' if lazy else ''
    return f'<img class="art" src="{base}assets/art/{art}.svg"{loading} alt="">'


def page(out, path, title, summary, body, active, origin):
    base = '../' * path.count('/') or './'
    nav = ''.join(f'<a href="{base}{url}"' + (' aria-current="page"' if active == url else '') + f'>{label}</a>'
                  for url, label in [('', 'Projects'), ('creators/', 'Creators'), ('contribute/', 'For creators')])
    canonical = ''
    if origin:
        url = e(origin + path)
        canonical = f'<link rel="canonical" href="{url}"><meta property="og:url" content="{url}">'
    dest = out / path
    dest.mkdir(parents=True, exist_ok=True)
    html = f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'">
<meta name="referrer" content="no-referrer"><title>{e(title)} · Rook Workshop</title>
<meta name="description" content="{e(summary)}"><meta property="og:title" content="{e(title)} · Rook Workshop">
<meta property="og:description" content="{e(summary)}"><meta property="og:type" content="website">{canonical}
<link rel="icon" href="{base}assets/rook.svg"><link rel="stylesheet" href="{base}assets/workshop.css">
<script defer src="{base}assets/workshop.js"></script></head><body>
<a class="skip" href="#main">Skip to content</a>
<header><div class="wrap"><a class="brand" href="{base}"><img src="{base}assets/rook-on-dark.svg" width="104" height="30" alt="Rook">Workshop</a>
<nav>{nav}</nav>{external('Get Rook', INSTALL, 'button')}</div></header>
<main class="wrap" id="main">{body}</main>
<footer class="wrap"><span>Rook Workshop · Pre-release</span>{external('Source catalog', REPO)}{external('Review & appeals', GUIDE + '#community-submissions')}</footer>
<div id="notice" role="status"></div><div id="manual" hidden><label>Copy manually <input readonly></label><button>Close</button></div>
</body></html>'''
    atomic_write_text(dest / 'index.html', html)


def card(base, p, role=''):
    search = [key(p), p['publisher'], p.get('organization', ''), *p['tags'],
              *(c['name'] + ' ' + c['role'] for c in p.get('credits', [])),
              *(m['id'] + ' ' + m['displayName'] + ' ' + m['summary'] for m in p['modules'])]
    label = e(role) if role else byline(base, p)
    return f'''<article class="card" data-kind="{kind(p)}" data-search="{e(' '.join(search))}">
<div class="cover">{artwork(base, scene(p), True)}<span>{icon(kind(p))} {category(p)}</span></div>
<div class="info"><h3><a class="stretch" href="{base}{route(p)}">{e(p['name'])}</a></h3>
<div class="credit">{label}</div><p>{e(p['summary'])}</p>
<div class="meta">{p['tier'].title()} <span>·</span> {count(len(p['modules']), 'module')} {icon('arrow')}</div></div></article>'''


def home(catalog):
    # Rotate through the same ordered set as the grid. The selected card stays reachable without JS.
    slides = []
    for i, p in enumerate(catalog):
        slides.append(f'''<div class="slide"{'' if i == 0 else ' hidden'}>{artwork('./', scene(p), i != 0)}
<div class="copy"><div class="eyebrow">{icon(kind(p))} {category(p)} · {p['tier'].title()}</div>
<h2>{e(p['name'])}</h2><p>{e(p['summary'])}</p>
<div class="actions"><a class="button primary" href="{route(p)}">View project {icon('arrow')}</a>{byline('./', p)}</div></div></div>''')
    return f'''<h1 class="sr">Rook Workshop</h1>
<section class="hero feature" aria-label="Explore projects"><div aria-live="polite">{''.join(slides)}</div>
<div id="pager" hidden><span></span><button aria-label="Previous project">{icon('prev')}</button><button aria-label="Next project">{icon('next')}</button></div></section>
<section><div class="toolbar"><h2>Explore <small id="total" role="status">{len(catalog)}</small></h2>
<div class="filter" hidden><button data-kind="all" aria-pressed="true">All</button><button data-kind="game">Games</button><button data-kind="tool">Tools</button></div>
<label class="search" hidden>{icon('search')}<input type="search" aria-label="Search projects" placeholder="Project, creator or task" maxlength="150"><kbd>/</kbd></label></div>
<div id="empty" hidden><h3>No matches</h3><p>Try another name, a module ID or a different category.</p><button>Clear filters</button></div>
<div class="grid">{''.join(card('./', p) for p in catalog)}</div></section>'''


def context(p):
    return p['tier'].title() + (' · ' + e(p['registry']) if p['tier'] == 'community' else '')


def credit_roles(p, name):
    return ', '.join(dict.fromkeys(c['role'] for c in p.get('credits', []) if c['name'] == name))


def people(out, catalog, origin):
    groups = profiles(catalog)
    rows = {'creators': [], 'publishers': []}
    for path, (author, works) in groups.items():
        p = works[0]
        group = path.split('/')[0]
        name = author or p['publisher']
        roles = list(dict.fromkeys(credit_roles(w, author) for w in works)) if author else ['Publisher']
        subtitle = ' · '.join(e(r) for r in roles)
        where = context(p) + (' · ' + e(p['publisher']) if author else '')
        badge = f'<span class="avatar">{e(name[0].upper())}</span>'
        rows[group].append((name.casefold(), f'''<a class="person" href="../{path}">{badge}<div><h3>{e(name)}</h3>
<p>{subtitle}</p><small>{where} · {count(len(works))}</small></div>{icon('arrow')}</a>'''))
        art = 'ridge' if author else 'harbor'
        content = f'''<a class="back" href="../../creators/">{icon('prev')} Creators</a>
<div class="hero"><div class="slide">{artwork('../../', art)}<div class="copy"><div class="eyebrow">{where}</div>
<h1>{e(name)}</h1><p>{subtitle}</p><div class="actions">{share()}</div></div></div></div>
<h2 class="section-title">{'Project credits' if author else 'Published projects'} <small>{len(works)}</small></h2>
<div class="grid">{''.join(card('../../', w, credit_roles(w, author)) for w in works)}</div>'''
        page(out, path, name, f'{count(len(works))} · {", ".join(roles)}', content, 'creators/', origin)
    content = '<h1 class="title">Creators</h1><p>Credits are listed by publisher. Each role comes from the project itself.</p>'
    for group, title in [('creators', 'People & teams'), ('publishers', 'Publishers')]:
        if rows[group]:
            content += f'<h2 class="section-title">{title}</h2><div class="grid">' + ''.join(r for _, r in sorted(rows[group])) + '</div>'
    page(out, 'creators/', 'Creators', 'Explore project credits and publishers.', content, 'creators/', origin)


def module(m, owners, common_links):
    deps = []
    for dep in m.get('dependencies') or []:
        target = owners.get(dep['id'])
        label = e(dep['id'] + ' ' + dep['range'])
        deps.append(f'<a href="../../../{route(target)}">{label}</a>' if target else label)
    requires = '<p>Requires ' + ', '.join(deps) + '</p>' if deps else ''
    facts = [m['version'], m.get('license'), 'Host API ≥ ' + str(m.get('minHostApi', 1)), ', '.join(m.get('platforms') or [])]
    specific = {}
    for data in (m.get('project', {}), m):
        for field, label in RESOURCE_LABELS.items():
            if (url := data.get(field)) and url not in common_links:
                specific.setdefault(url, label)
    links = ''.join(external(label, url) for url, label in specific.items())
    return f'''<article class="module"><h3>{e(m['displayName'])}</h3><p>{e(m['summary'])}</p>
<div class="id"><code>{e(m['id'])}</code><button hidden data-copy="{e(m['id'])}" aria-label="Copy module ID {e(m['id'])}">{icon('copy')}</button></div>
{requires}<div class="meta">{e(' · '.join(filter(None, facts)))} {links}</div></article>'''


def funding(p):
    if 'funding' not in p:
        return ''
    item = p['funding']
    return f'''<section class="panel"><h2>{icon('heart')} Fund this project</h2><p>{e(item['goal'])}</p>
{external('Support on ' + urlsplit(item['url']).hostname, item['url'])}<p>External funding page. Rook handles no payments.</p></section>'''


def project(p, owners, related):
    base = '../../../'
    credits = ''.join(f'<div>{profile_link(base, p, c["name"])}<small>{e(c["role"])}</small></div>' for c in p.get('credits', []))
    if p.get('organization') and p['organization'] != p['publisher']:
        credits += f'<div>{e(p["organization"])}<small>Team</small></div>'
    links = {}
    for field, label in RESOURCE_LABELS.items():
        if url := p.get(field):
            links.setdefault(url, label)
    resources = ''.join(f'<div>{external(label, url)}<small>{e(urlsplit(url).hostname)}</small></div>' for url, label in links.items())
    if resources:
        resources = f'<section class="panel"><h2>Project links</h2>{resources}</section>'
    state = ' · ' + e(p['maintenance'].replace('-', ' ').capitalize()) if p.get('maintenance') else ''
    more = ''
    if related:
        more = '<h2 class="section-title">Works with this project</h2><div class="grid">' + ''.join(card(base, w) for w in related) + '</div>'
    return f'''<a class="back" href="{base}">{icon('prev')} All projects</a>
<div class="hero"><div class="slide">{artwork(base, scene(p))}<div class="copy">
<div class="eyebrow">{icon(kind(p))} {category(p)} · {context(p)}{state}</div>
<h1>{e(p['name'])}</h1>{byline(base, p)}
<div class="actions"><a class="button primary" href="#modules">Use in Rook {icon('arrow')}</a>{share()}</div></div></div></div>
<div class="layout"><div><p class="lead">{e(p['summary'])}</p>
<section id="modules"><h2>Modules <small>{len(p['modules'])}</small></h2>
<p>Copy a module ID and search for it in <strong>Workshop</strong> in Rook. Check the publisher and review the install plan there. Availability depends on your registry.</p>
{''.join(module(m, owners, links) for m in p['modules'])}</section></div>
<aside><section class="panel"><h2>Credits</h2>{credits}<div>{profile_link(base, p)}<small>Publisher</small></div></section>{funding(p)}{resources}</aside></div>{more}'''


def contribute():
    sections = [
        ('Build a module', 'Start with the public SDK used by official projects. Ship locally or run an independent feed.',
         [('SDK quick start', DOCS + 'module-sdk.md#status-and-quick-start')]),
        ('Join Workshop', 'Give your project a name, credit each contributor and link your own community. Submit a candidate for review.',
         [('Listing criteria', GUIDE + '#community-submissions'), ('Submit a project', REPO + '/issues/new?template=community.yml')]),
        ('Ship with Rook', 'Broadly useful tools can apply for built-in delivery. Each version needs a separate review, even for official projects.',
         [('Built-in review', DOCS + 'module-sdk.md#built-in-review')]),
        ('Fund your work', 'Link directly to a funding goal on your own platform. Rook takes no cut and sells no placement.',
         [('Request a funding link', GUIDE + '#direct-support')]),
        ('Ecosystem proposals', 'Ask for sponsorship or offer help with a public milestone. There is no open Rook funding round or promise of payment.',
         [('Review criteria', GUIDE + '#ecosystem-proposals'), ('Propose a grant', REPO + '/issues/new?template=grant.yml'),
          ('Browse proposals', REPO + '/issues?q=is%3Aissue+in%3Atitle+%22%5BGrant%5D%22')]),
        ('Keep control', 'Request a correction, withdraw a listing or appeal a review. Your project and audience stay yours.',
         [('Contact reviewers', REPO + '/issues/new?template=community.yml')]),
    ]
    cards = ''.join(f'<section class="panel"><h2>{title}</h2><p>{text}</p>' + ''.join(external(*link) for link in links) + '</section>'
                    for title, text, links in sections)
    return f'''<div class="hero intro"><div class="slide">{artwork('../', 'ridge')}<div class="copy">
<div class="eyebrow">For creators</div><h1>Bring your project to Rook</h1>
<p>Build a game integration or a tool. Keep your name, your community and your distribution.</p></div></div></div>
<div class="grid opportunities">{cards}</div>'''


def build(out, catalog, entries, origin=''):
    if not catalog:
        raise SystemExit('No public projects')
    if origin:
        source_https_url(origin, 'Canonical site')
        if any(c in origin for c in '?#\\'):
            raise SystemExit('Expected a site URL without query, backslash or fragment')
        origin = origin.rstrip('/') + '/'
    editorial(catalog, entries)
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise SystemExit(f'Build into an empty directory: {out}')
    assets = out / 'assets'
    (assets / 'art').mkdir(parents=True)
    for name in ['workshop.css', 'workshop.js', 'rook-on-dark.svg', 'rook.svg', *(f'art/{s}.svg' for s in SCENES)]:
        atomic_copy_file(ASSETS / name, assets / name)
    page(out, '', 'Projects', 'Find game integrations and tools for Rook.', home(catalog), '', origin)
    people(out, catalog, origin)
    page(out, 'contribute/', 'For creators', 'Build a module, join Workshop or propose a grant.', contribute(), 'contribute/', origin)
    owners = {m['id']: p for p in catalog for m in p['modules']}
    related = {key(p): [] for p in catalog}
    for p in catalog:
        for ref in {key(owners[d['id']]) for m in p['modules'] for d in (m.get('dependencies') or []) if d['id'] in owners}:
            if ref != key(p):
                related[ref].append(p)
    for p in catalog:
        page(out, route(p), p['name'], p['summary'], project(p, owners, related[key(p)]), '', origin)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True, help='New or empty static site directory')
    parser.add_argument('--origin', default='', help='Public HTTPS site root, including any path prefix')
    args = parser.parse_args()
    catalog = projects(ROOT)
    build(args.out, catalog, json.loads((ROOT / 'workshop.json').read_text(encoding='utf-8')), args.origin)
    print(f'Workshop: {count(len(catalog))}, {len(profiles(catalog))} credit and publisher pages → {args.out}')
