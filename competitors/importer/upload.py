"""Upload the competitor manifest and its files to the import API.

This script has no Django import. It uses ``requests`` only, so it can run
against the local server or production.

Run:
    .venv/bin/python -m competitors.importer.upload \
        --base-url http://127.0.0.1:8912 --username uitest --password ...

The password can also come from the ``COMPETITORS_PASSWORD`` env variable.
The script asks the status endpoint once for the files on the server. Then
it sends each product with only the files that the server does not have.
"""
import argparse
import csv
import json
import os
import sys
import time
from contextlib import ExitStack
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
DEFAULT_MANIFEST = HERE / 'out' / 'manifest.json'
DEFAULT_LOG = HERE / 'out' / 'upload_log.csv'
RETRIES = 3
RETRY_WAIT = 2  # seconds, multiplied by the attempt number
LOG_FIELDS = ['time', 'brand', 'name', 'http', 'result', 'files', 'detail']


def status_key(brand, name, file_name):
    """Return the same key as ``competitors.views.status_key``."""
    return f'{brand}|{name}|{file_name}'


def files_to_send(entry, on_server):
    """Return a list of (form field, relative path) for the files to send.

    ``on_server`` is a set of status keys. A file is sent only when its key
    is not in this set.
    """
    brand, name = entry['brand'], entry['name']
    out = []
    image = entry.get('image')
    if image and status_key(brand, name, os.path.basename(image)) not in on_server:
        out.append(('image', image))
    sds = entry.get('sds')
    if sds and status_key(brand, name, sds['file_name']) not in on_server:
        out.append(('sds', sds['path']))
    for i, meta in enumerate(entry.get('pi') or []):
        if status_key(brand, name, meta['file_name']) not in on_server:
            out.append((f'pi_{i}', meta['path']))
    return out


def request_with_retry(session, method, url, wait=RETRY_WAIT, **kwargs):
    """Send a request. Retry on a 5xx response or a connection error.

    ``kwargs`` can hold ``files_factory``: a function that returns a fresh
    ``files`` dict for each attempt, because an open file is read once.
    """
    files_factory = kwargs.pop('files_factory', None)
    last_error = None
    for attempt in range(1, RETRIES + 1):
        try:
            with ExitStack() as stack:
                if files_factory:
                    kwargs['files'] = files_factory(stack)
                response = session.request(method, url, timeout=120, **kwargs)
            if response.status_code < 500:
                return response
            last_error = f'HTTP {response.status_code}'
        except requests.ConnectionError as exc:
            last_error = f'connection error: {exc}'
        if attempt < RETRIES:
            time.sleep(wait * attempt)
    raise RuntimeError(f'{method} {url} failed {RETRIES} times ({last_error})')


def get_token(session, base_url, username, password):
    """Get an auth token from ``/get_auth_token/``."""
    response = request_with_retry(
        session, 'POST', f'{base_url}/get_auth_token/',
        json={'username': username, 'password': password})
    response.raise_for_status()
    return response.json()['token']


def get_on_server(session, base_url):
    """Return the set of status keys for the files on the server."""
    response = request_with_retry(session, 'GET', f'{base_url}/competitors/api/import/status/')
    response.raise_for_status()
    body = response.json()
    return set(body['documents']) | set(body['images']), body['counts']


def upload_entry(session, base_url, source, entry, on_server):
    """Send one product. Return (http status, body dict, list of sent fields)."""
    send = files_to_send(entry, on_server)

    def files_factory(stack):
        return {field: (os.path.basename(path), stack.enter_context(open(source / path, 'rb')))
                for field, path in send}

    response = request_with_retry(
        session, 'POST', f'{base_url}/competitors/api/import/',
        data={'data': json.dumps(entry)}, files_factory=files_factory)
    try:
        body = response.json()
    except ValueError:
        body = {'ok': False, 'detail': response.text[:200]}
    return response.status_code, body, [field for field, _ in send]


def select_entries(products, brand=None, limit=None):
    """Filter the manifest products by brand, then cut to ``limit``."""
    if brand:
        products = [p for p in products if p['brand'].lower() == brand.lower()]
    if limit:
        products = products[:limit]
    return products


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--base-url', required=True)
    parser.add_argument('--username', default=os.environ.get('COMPETITORS_USERNAME'))
    parser.add_argument('--password', default=os.environ.get('COMPETITORS_PASSWORD'))
    parser.add_argument('--manifest', type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument('--source', type=Path, help='The data folder (default: from the manifest).')
    parser.add_argument('--brand')
    parser.add_argument('--limit', type=int)
    parser.add_argument('--log', type=Path, default=DEFAULT_LOG)
    args = parser.parse_args(argv)
    if not args.username or not args.password:
        parser.error('Give --username and --password (or the env variables).')

    base_url = args.base_url.rstrip('/')
    manifest = json.loads(args.manifest.read_text())
    source = (args.source or Path(manifest['source'])).expanduser()
    entries = select_entries(manifest['products'], args.brand, args.limit)

    session = requests.Session()
    token = get_token(session, base_url, args.username, args.password)
    session.headers['Authorization'] = f'Token {token}'
    on_server, counts = get_on_server(session, base_url)
    print(f'Server before: {counts}. Products to send: {len(entries)}.')

    totals = {'written': 0, 'skipped': 0, 'missing': 0, 'failed': 0}
    new_log = not args.log.exists()
    with open(args.log, 'a', newline='') as log_file:
        log = csv.DictWriter(log_file, fieldnames=LOG_FIELDS)
        if new_log:
            log.writeheader()
        for n, entry in enumerate(entries, 1):
            row = {'time': time.strftime('%Y-%m-%d %H:%M:%S'),
                   'brand': entry['brand'], 'name': entry['name']}
            try:
                code, body, sent = upload_entry(session, base_url, source, entry, on_server)
            except (RuntimeError, OSError) as exc:
                totals['failed'] += 1
                log.writerow({**row, 'http': '', 'result': 'failed', 'detail': str(exc)})
                print(f'FAILED {entry["brand"]} | {entry["name"]}: {exc}', file=sys.stderr)
                continue
            results = body.get('files') or {}
            for value in results.values():
                totals[value] = totals.get(value, 0) + 1
            ok = code == 200 and body.get('ok')
            if not ok:
                totals['failed'] += 1
            log.writerow({**row, 'http': code, 'result': 'ok' if ok else 'failed',
                          'files': json.dumps(results), 'detail': body.get('detail', '')})
            if n % 100 == 0:
                print(f'{n}/{len(entries)} {totals}')

    print(f'Done. {totals}')
    _, counts = get_on_server(session, base_url)
    print(f'Server after: {counts}')
    return 1 if totals['failed'] else 0


if __name__ == '__main__':
    sys.exit(main())
