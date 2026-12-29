#!/usr/bin/env python3
"""Register trusted source snapshots or drain a bounded batch of Rook Babel jobs."""
import argparse
import http.client
import base64
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
from urllib.parse import urlsplit

catalogs = runpy.run_path(str(Path(__file__).with_name('build-locales.py')))
encode, load = catalogs['encode'], catalogs['load']


class Queue:
    def __init__(self, base):
        url = urlsplit(base)
        if (not url.hostname or url.username or url.password or url.path not in ('', '/') or url.query or url.fragment
                or not (url.scheme == 'https' or (url.scheme == 'http' and url.hostname in ('localhost', '127.0.0.1', '::1')))):
            raise ValueError('expected an HTTPS Worker origin (HTTP only on loopback)')
        self.url = url
        self.token = os.environ.get('BABEL_TOKEN', '')
        if len(self.token) < 32:
            raise ValueError('set a random BABEL_TOKEN of at least 32 characters')

    def post(self, action, data):
        cls = http.client.HTTPSConnection if self.url.scheme == 'https' else http.client.HTTPConnection
        connection = cls(self.url.hostname, self.url.port, timeout=30)
        try:
            connection.request('POST', '/v1/' + action, encode(data),
                               {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + self.token})
            response = connection.getresponse()
            if response.status == 204:
                return None
            if action == 'claim' and response.status == 200:
                return load(response.read(2048))
            raise ValueError(f'{action}: HTTP {response.status}')
        finally:
            connection.close()


def targets(args):
    natural = set(json.loads(subprocess.check_output(['dotnet', args.tool, 'locales'])))
    experimental = load(args.policy.read_bytes()).get('experimentalLocales', [])
    if not isinstance(experimental, list) or any(not re.fullmatch(r'[a-z]{2,3}(?:-[a-zA-Z0-9]{2,8})+', tag)
                                                 or tag == 'en-XA' for tag in experimental):
        raise ValueError('invalid experimental locale policy')
    return natural.union(experimental)


def sources(args):
    result = {}
    for directory in args.catalogs:
        owner = load((directory / 'owner.json').read_bytes())
        source = directory / 'en.json'
        size = source.stat().st_size
        if not 0 < size <= 1024 * 1024:
            raise ValueError(f'{directory}: source exceeds the Babel size limit')
        # The CLI computes the canonical hash and checks all source messages before registration.
        report = catalogs['gaps'](args.tool, source, 'und')
        if (set(owner) != {'id', 'version'} or not re.fullmatch(r'[a-zA-Z][a-zA-Z0-9_.-]{0,63}', owner['id'])
                or not catalogs['VERSION'].fullmatch(owner['version']) or load(source.read_bytes()).get('locale') != 'en'
                or not report['messages'] or any(not k.startswith(owner['id'] + '.') for k in report['messages'])):
            raise ValueError(f'{directory}: expected namespaced English catalog and valid owner')
        key = owner['id'], owner['version'], report['sourceHash']
        if key in result:
            raise ValueError(f'{directory}: duplicate catalog')
        result[key] = (directory, size)
    return result


def publish(args, job, allowed, inventory):
    # Never use an identifier from the network as a path or a source of translatable text.
    args.locale = job['locale']
    key = job['id'], job['version'], job['sourceHash']
    if args.locale not in allowed or key not in inventory:
        raise ValueError('job is outside the configured language or catalog policy')
    directory, _ = inventory[key]
    plan = catalogs['plan'](argparse.Namespace(catalogs=[directory], tool=args.tool), args.locale)
    owner, report, source = next(iter(plan.values()))
    if (owner['id'], owner['version'], report['sourceHash']) != key:
        raise ValueError('source changed after registration')
    if not report['messages']:
        return {'complete': True}
    def translate(route=None, send=catalogs['deepseek']):
        return catalogs['translate'](args, owner, report, source, route, send)

    entry = args.pool.run(translate, catalogs['InvalidTranslation']) if args.pool else translate()
    if entry is None:
        return {'retryAfter': 60}
    payload = encode({'locale': args.locale, 'catalogs': [entry]})
    if len(payload) > 1024 * 1024:
        raise ValueError('generated bundle exceeds the desktop limit')
    signed = subprocess.check_output(['openssl', 'dgst', '-sha256', '-sign', args.key],
                                     input=b'rook-babel-v1\n' + payload, timeout=10)
    return {'payload': payload.decode(), 'signature': base64.b64encode(signed).decode()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['register', 'drain'])
    parser.add_argument('catalogs', type=Path, nargs='+')
    parser.add_argument('--url', required=True)
    parser.add_argument('--tool', type=Path, default=catalogs['TOOL'])
    parser.add_argument('--policy', type=Path, default=Path(__file__).with_name('locale-policy.json'))
    parser.add_argument('--key', type=Path, help='dedicated Babel P-256 private key')
    parser.add_argument('--limit', type=int, default=16)
    parser.add_argument('--model')
    parser.add_argument('--cache', type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--deepseek', action='store_true')
    mode.add_argument('--pool', type=Path, help='trusted rook-babel route configuration; run via drain.sh')
    mode.add_argument('--responses', type=Path)
    args = parser.parse_args()
    queue = Queue(args.url)
    allowed = targets(args)
    inventory = sources(args)
    if args.action == 'register':
        queue.post('sources', {'locales': sorted(allowed), 'sources': [
            dict(id=i, version=v, sourceHash=h, bytes=size) for (i, v, h), (_, size) in inventory.items()]})
        print(f'Registered {len(inventory)} catalogs and {len(allowed)} locales')
        return
    if not args.key or not (args.deepseek or args.responses or args.pool) or not 1 <= args.limit <= 64:
        parser.error('drain requires --key, one of --pool/--deepseek/--responses and --limit 1..64')
    if args.deepseek and (not args.cache or not os.environ.get('DEEPSEEK_API_KEY')):
        parser.error('--deepseek requires --cache and DEEPSEEK_API_KEY')
    if args.pool:
        if not args.cache or args.model:
            parser.error('--pool requires --cache and defines its own models')
        try:
            from babel_pool import Pool
        except ModuleNotFoundError:
            parser.error('run the pool through rook-babel/drain.sh')
        args.pool = Pool(load(args.pool.read_bytes()), args.cache)
    public = subprocess.check_output(['openssl', 'pkey', '-in', args.key, '-pubout', '-text_pub', '-noout'], timeout=10)
    if b'prime256v1' not in public:
        parser.error('expected a dedicated P-256 signing key')
    failed = False
    for _ in range(args.limit):
        if args.pool and not args.pool.available():
            print('Babel: providers cooling down or daily budgets spent; no new claim', file=sys.stderr)
            break
        job = queue.post('claim', {})
        if job is None:
            break
        try:
            result = publish(args, job, allowed, inventory)
        except (ValueError, KeyError, TypeError, IndexError, OSError, subprocess.SubprocessError, http.client.HTTPException) as error:
            print(f'Babel job rejected: {error}', file=sys.stderr)
            result = {'failed': True}
            failed = True
        queue.post('finish', dict(lease=job['lease'], **result))
        if 'retryAfter' in result:
            print('Babel: no valid provider response; stopping this drain', file=sys.stderr)
            failed = True
            break
    if failed:
        raise SystemExit(1)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError, http.client.HTTPException) as error:
        raise SystemExit(f'babel: {error}') from None
