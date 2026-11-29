"""Move the non-Geller products to the competitor products, through the staff API.

The script always downloads the backup zip first and checks it. Then it shows
the plan. With --apply, it does the move.

  .venv/bin/python -m competitors.importer.move_products --base-url http://localhost:8000
  .venv/bin/python -m competitors.importer.move_products --base-url ... --apply

The login comes from COMPETITORS_USERNAME and COMPETITORS_PASSWORD (a staff account).
"""
import argparse
import json
import os
import sys
import zipfile
from collections import Counter
from urllib.parse import urlparse

import requests

OUT_DIR = os.path.join(os.path.dirname(__file__), 'out')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--base-url', required=True)
    parser.add_argument('--username', default=os.environ.get('COMPETITORS_USERNAME'))
    parser.add_argument('--password', default=os.environ.get('COMPETITORS_PASSWORD'))
    parser.add_argument('--apply', action='store_true', help='Do the move after the backup.')
    args = parser.parse_args(argv)
    base = args.base_url.rstrip('/')
    if not args.username or not args.password:
        parser.error('Give the login in COMPETITORS_USERNAME and COMPETITORS_PASSWORD.')

    session = requests.Session()
    r = session.post(f'{base}/get_auth_token/',
                     json={'username': args.username, 'password': args.password}, timeout=60)
    r.raise_for_status()
    session.headers['Authorization'] = f"Token {r.json()['token']}"

    # 1. The backup. Stop if it is not a good zip.
    os.makedirs(OUT_DIR, exist_ok=True)
    r = session.get(f'{base}/competitors/api/move-products/backup/', stream=True, timeout=1800)
    r.raise_for_status()
    name = r.headers.get('Content-Disposition', '').split('filename=')[-1].strip('"') or 'backup.zip'
    path = os.path.join(OUT_DIR, f'{urlparse(base).hostname}-{name}')
    with open(path, 'wb') as f:
        for chunk in r.iter_content(1 << 20):
            f.write(chunk)
    with zipfile.ZipFile(path) as zf:
        bad = zf.testzip()
        if bad:
            sys.exit(f'The backup zip is damaged at {bad}. Nothing was moved.')
        summary = json.loads(zf.read('summary.json'))
        rows = len(json.loads(zf.read('products.json')))
    if rows != summary['products']:
        sys.exit('The backup has the wrong number of products. Nothing was moved.')
    print(f'Backup: {path} ({os.path.getsize(path) / 1e6:.1f} MB)')
    print(f"  {summary['products']} products, {summary['documents']} documents, "
          f"{summary['files']} files, {len(summary['missing_files'])} files not found")

    # 2. The plan.
    r = session.get(f'{base}/competitors/api/move-products/', timeout=300)
    r.raise_for_status()
    plan = r.json()['data']
    by_brand = Counter((p['brand'], p['action']) for p in plan['products'])
    print(f"Plan: move {plan['move']} ({plan['merge']} merge, {plan['new']} new), "
          f"{plan['documents']} documents, new brands {plan['new_brands']}")
    if plan['public']:
        print(f"  CAUTION: {plan['public']} of these products are public.")
    print(f"  Geller match links cleared: {plan['geller_match_links_cleared']}, "
          f"step-up links cleared: {plan['geller_step_up_links_cleared']}")
    print(f"  Test rows deleted: {plan['delete_test_rows']}. Kept brands: {plan['keep_brands']}")
    for (brand, action), n in sorted(by_brand.items()):
        print(f'    {brand}: {n} {action}')
    if not args.apply:
        print('Dry run. Give --apply to move.')
        return

    # 3. The move.
    r = session.post(f'{base}/competitors/api/move-products/', json={'confirm': 'MOVE'},
                     timeout=1800)
    print(r.status_code, json.dumps(r.json(), indent=1))
    r.raise_for_status()


if __name__ == '__main__':
    main()
