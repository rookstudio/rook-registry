#!/usr/bin/env python3
"""Stage one data-only locale offer. Signing stays in build-registry.py."""
import argparse
import gzip
import http.client
import io
import re
import subprocess
import sys
import tarfile
from pathlib import Path

from _registry_common import atomic_write_bytes, safe_text_error

BABEL = Path(__file__).resolve().parents[2] / 'rook-babel'
if not (BABEL / 'babel_catalogs.py').is_file():
    raise SystemExit(f'build-locales: checkout rook-babel next to rook-registry ({BABEL})')
sys.path.insert(0, str(BABEL))
import babel_catalogs as catalogs

TOOL = (Path(__file__).resolve().parents[2] / 'rook/Respect.Babel/tools/Respect.Babel.Tool/bin/Release/net11.0/Respect.Babel.Tool.dll')
# A later schema ceiling must not raise the minimum for unchanged catalog bundles.
CATALOG_BUNDLE_MIN_HOST_API = 5


def stage(args, entries):
    payload = catalogs.encode({'locale': args.locale, 'catalogs': entries})
    if len(payload) > 1024 * 1024 or len(entries) > 256:
        raise ValueError('locale bundle exceeds client limits')
    name = 'locale.' + args.locale.lower()
    title = 'Rook — ' + args.locale
    manifest = dict(schemaVersion=1, id=name, version=args.version, kind='locale', displayName=title, entry='locale.json')
    archive = io.BytesIO()
    with gzip.GzipFile(fileobj=archive, mode='wb', mtime=0) as compressed, \
            tarfile.open(fileobj=compressed, mode='w') as package:
        for path, data in [('assets.json', catalogs.encode(manifest)), ('locale.json', payload)]:
            info = tarfile.TarInfo(path)
            info.size = len(data)
            package.addfile(info, io.BytesIO(data))
    url = f'packages/{name}-{args.version}.tar.gz'
    offer = dict(id=name, version=args.version, displayName=title, kind='assets', optional=True,
                 default=False, license=args.license, minHostApi=CATALOG_BUNDLE_MIN_HOST_API,
                 summary='Supplemental launcher and module translations for ' + args.locale, package={'url': url})
    (args.out / 'packages').mkdir(parents=True, exist_ok=True)
    (args.out / 'modules').mkdir(exist_ok=True)
    atomic_write_bytes(args.out / url, archive.getvalue())
    atomic_write_bytes(args.out / 'modules' / (name + '.json'), catalogs.encode(offer) + b'\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('catalogs', type=Path, nargs='+', help='Localization directories')
    parser.add_argument('--locale', help='one target instead of the registry policy')
    parser.add_argument('--policy', type=Path, default=Path(__file__).with_name('locale-policy.json'))
    parser.add_argument('--tool', type=Path, help='Respect.Babel.Tool DLL (default: $BABEL_TOOL or workspace build)')
    parser.add_argument('--version')
    parser.add_argument('--license', help='license for staged locale offers (required unless --plan)')
    parser.add_argument('--out', type=Path, help='empty registry staging directory')
    parser.add_argument('--cache', type=Path)
    parser.add_argument('--model')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--plan', action='store_true')
    mode.add_argument('--responses', type=Path, help='offline translations: <id>/<locale>.json')
    mode.add_argument('--deepseek', action='store_true', help='send only missing English UI messages to DeepSeek')
    args = parser.parse_args()
    args.tool = catalogs.resolve_tool(args.tool, default=TOOL)
    locales = [args.locale] if args.locale else catalogs.load(args.policy.read_bytes())['requiredLocales']
    if (not isinstance(locales, list) or not locales or len(set(locales)) != len(locales)
            or any(not re.fullmatch(r'[a-z]{2,3}(?:-[a-zA-Z0-9]{2,8})*', tag)
                   or tag in ('en', 'en-XA') or len(tag) > 57 for tag in locales)):
        parser.error('expected distinct canonical target locales')
    if not args.plan and (not args.out or not catalogs.VERSION.fullmatch(args.version or '') or
                          (args.out.exists() and any(args.out.iterdir()))):
        parser.error('supply --version and an empty --out directory')
    if not args.plan:
        problem = safe_text_error(args.license, 64, required=True)
        if problem:
            parser.error(f'--license {problem}')
    plans = [(tag, catalogs.plan(args, tag)) for tag in locales]
    if not args.plan:
        # Validate all inputs and provider responses before writing the first offer.
        offers = []
        for args.locale, tasks in plans:
            entries = [catalogs.translate(args, *tasks[key]) for key in sorted(tasks) if tasks[key][1]['messages']]
            if entries:
                offers.append((args.locale, entries))
        for args.locale, entries in offers:
            stage(args, entries)
        if not offers:
            print('No missing translations; no offer staged.')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, KeyError, TypeError, IndexError, OSError, subprocess.CalledProcessError, http.client.HTTPException) as error:
        raise SystemExit(f'build-locales: {error}') from None
