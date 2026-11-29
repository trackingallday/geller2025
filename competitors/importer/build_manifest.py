"""Build manifest.json and unmatched.csv from the competitor data folder.

This script reads the spreadsheets and the file tree only. It does not
import Django and it does not use the network.

    .venv/bin/python -m competitors.importer.build_manifest \\
        --source ~/Documents/GitHub/geller-files-competitor-data/Competitors \\
        --out competitors/importer/out
"""

import argparse
import csv
import datetime
import glob
import json
import os
from collections import Counter, defaultdict

import openpyxl

from competitors.importer.naming import (
    kind_for, norm, parse_file_name, strip_size)

SKIP_DIRS = {'_To Delete', '1.Web Ready Data'}
OTHER_BRANDS = 'Other Brands'

# Sheet header -> CompetitorProduct field.
PRODUCT_COLUMNS = {
    'Range': 'product_range',
    'Product': 'name',
    'Base product (size stripped)': 'base_name',
    'Tier 1 Segment': 'tier1_segment',
    'Tier 1 Positioning': 'tier1_positioning',
    'Ladder rank': 'ladder_rank',
    'Tier 2 Type (Geller category)': 'tier2_type',
    'Tier 2 Sub-type': 'tier2_subtype',
    'SDS recommended use': 'sds_recommended_use',
    'Geller like-for-like': 'geller_match_text',
    'Hierarchy vs Geller': 'hierarchy_vs_geller',
    'Geller step-up': 'geller_step_up_text',
    'Product description (from SDS / PI / web)': 'description',
    'Tier 3 – Detail (use · form · chemistry · claims)': 'detail',
    'Format': 'format',
    'Dilution': 'dilution',
    'Confirmed use': 'confirmed_use',
    'Chemistry / active': 'chemistry',
    'Claims': 'claims',
    'Confidence': 'confidence',
    'Why this match': 'match_reason',
    'MPI ID': 'mpi_id',
    'MPI non-dairy approval codes': 'mpi_codes_non_dairy',
    'MPI dairy approval codes': 'mpi_codes_dairy',
    'MPI status / expiry': 'mpi_status',
}

# The max_length of the CharFields, to report values that are too long.
MAX_LENGTHS = {
    'name': 255, 'base_name': 255, 'product_range': 255, 'status_note': 500,
    'tier1_segment': 255, 'tier1_positioning': 255, 'tier2_type': 255,
    'tier2_subtype': 255, 'format': 255, 'dilution': 500, 'mpi_id': 50,
    'mpi_codes_non_dairy': 255, 'mpi_codes_dairy': 255, 'mpi_status': 255,
    'geller_match_text': 255, 'geller_step_up_text': 255,
    'hierarchy_vs_geller': 255, 'confidence': 20,
}


def _text(value):
    if value is None:
        return ''
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def _date(value):
    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.strftime('%Y-%m-%d')
    return _text(value)


def _latest_file(pattern, source):
    files = sorted(glob.glob(os.path.join(source, pattern)))
    if not files:
        raise SystemExit('No file matches %s in %s' % (pattern, source))
    return files[-1]


def read_products(path):
    """Return (products, skipped) from the 'Competitor Products' sheet."""
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb['Competitor Products']
    rows = ws.iter_rows(values_only=True)
    header = [_text(h) for h in next(rows)]
    col = {h: i for i, h in enumerate(header)}

    products, skipped = [], Counter()
    for row_number, row in enumerate(rows, start=2):
        brand = _text(row[col['Brand']])
        name = _text(row[col['Product']])
        if not brand or not name:
            skipped['blank'] += 1
            continue
        note = _text(row[col['Column1']])
        if note.lower().startswith('delete'):
            skipped['delete'] += 1
            continue
        item = {'brand': brand, 'source_row': row_number,
                'status': 'active', 'status_note': note}
        if note.lower().startswith('outside geller core market'):
            item['status'] = 'outside_core'
        for header_name, field in PRODUCT_COLUMNS.items():
            value = _text(row[col[header_name]])
            if field == 'ladder_rank':
                try:
                    value = int(float(value)) if value else None
                except ValueError:
                    value = None
            item[field] = value
        if not item['base_name']:
            item['base_name'] = item['name']
        products.append(item)
    return products, skipped


def read_brands(path):
    """Return {brand name: {segment, positioning}} from the brand map."""
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb['Brand Positioning Map']
    brands = {}
    for row in ws.iter_rows(min_row=2, values_only=True):
        name, prange, segment, positioning = (_text(v) for v in row[:4])
        if not name:
            continue
        if prange == '(brand default)' or name not in brands:
            brands[name] = {'segment': segment, 'positioning': positioning}
    return brands


def read_sds_register(path):
    """Return {norm(file name): register row} for the latest copies only,
    and the set of norm(file name) for the old copies."""
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb['SDS Register']
    rows = ws.iter_rows(values_only=True)
    header = [_text(h) for h in next(rows)]
    col = {h: i for i, h in enumerate(header)}
    latest, old = {}, set()
    for row in rows:
        file_name = _text(row[col['File Name']])
        if not file_name:
            continue
        key = norm(file_name)
        if _text(row[col['Latest Copy']]).lower() != 'yes':
            old.add(key)
            continue
        latest[key] = {
            'brand': _text(row[col['Brand']]),
            'product': _text(row[col['Product Name']]),
            'version': _text(row[col['Version']]),
            'date': _date(row[col['Date']]),
        }
    return latest, old


def walk_files(source):
    """Yield (relative path, folder brand, kind) for each data file."""
    for brand_dir in sorted(os.listdir(source)):
        brand_path = os.path.join(source, brand_dir)
        if brand_dir in SKIP_DIRS or not os.path.isdir(brand_path):
            continue
        for dirpath, dirnames, filenames in os.walk(brand_path):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            rel_dir = os.path.relpath(dirpath, brand_path)
            folder = '' if rel_dir == '.' else rel_dir.split(os.sep)[0]
            for file_name in sorted(filenames):
                if file_name.startswith('.') or file_name.endswith('.xlsx'):
                    continue
                if folder == '' and brand_dir != OTHER_BRANDS:
                    continue
                kind = kind_for(folder, file_name)
                rel = os.path.relpath(os.path.join(dirpath, file_name), source)
                yield rel, brand_dir, kind


class Matcher:
    """Find the sheet product for a (brand, product name) pair."""

    def __init__(self, products):
        self.exact = {}
        self.base = {}
        self.by_name = defaultdict(list)
        for index, item in enumerate(products):
            b = norm(item['brand'])
            for name in (item['name'], strip_size(item['name'])):
                self.exact.setdefault((b, norm(name)), index)
            for name in (item['base_name'], strip_size(item['base_name'])):
                self.base.setdefault((b, norm(name)), index)
            self.by_name[norm(item['name'])].append(index)
            self.by_name[norm(item['base_name'])].append(index)

    def find(self, brands, product):
        """Return (index, method) or (None, None)."""
        candidates = [product, strip_size(product)]
        for brand in brands:
            b = norm(brand)
            if not b:
                continue
            for method, table in (('exact', self.exact), ('base', self.base)):
                for name in candidates:
                    index = table.get((b, norm(name)))
                    if index is not None:
                        return index, method
        # No brand, or the brand is wrong: accept a unique name only.
        for name in candidates:
            hits = set(self.by_name.get(norm(name), []))
            if len(hits) == 1:
                return hits.pop(), 'name_only'
        return None, None


def build(source):
    """Return (manifest, unmatched rows, report dict)."""
    sheet_path = _latest_file('Competitor Product Categorisation - *.xlsx', source)
    register_path = _latest_file('SDS Register - *.xlsx', source)

    products, skipped_rows = read_products(sheet_path)
    brands = read_brands(sheet_path)
    register, register_old = read_sds_register(register_path)
    matcher = Matcher(products)

    sds = defaultdict(list)       # product index -> [doc]
    pis = defaultdict(list)
    images = defaultdict(list)
    unmatched = []
    stats = Counter()

    for rel, folder_brand, kind in walk_files(source):
        file_name = os.path.basename(rel)
        if kind is None:
            stats['skipped_kind'] += 1
            continue
        parsed = parse_file_name(file_name, folder_brand)
        key = norm(file_name)
        doc = {'path': rel, 'file_name': file_name,
               'version': parsed['version'], 'date': parsed['date']}

        if kind == 'sds' and key in register_old:
            stats['sds_old_copy'] += 1
            continue

        index, method = None, None
        if kind == 'sds' and key in register:
            reg = register[key]
            doc['version'] = reg['version'] or doc['version']
            doc['date'] = reg['date'] or doc['date']
            doc['register'] = True
            index, method = matcher.find(
                [reg['brand'], folder_brand], reg['product'])
            if index is not None:
                method = 'register_' + method
        if index is None:
            brand_options = [folder_brand, parsed['brand']]
            if folder_brand == OTHER_BRANDS:
                brand_options = [parsed['brand']]
            index, method = matcher.find(brand_options, parsed['product'])

        if index is None:
            stats['unmatched_' + kind] += 1
            unmatched.append({'kind': kind, 'path': rel,
                              'brand': parsed['brand'] or folder_brand,
                              'product': parsed['product']})
            continue
        stats['matched_%s_%s' % (kind, method)] += 1
        target = {'sds': sds, 'pi': pis, 'image': images}[kind]
        target[index].append(doc)

    manifest = []
    extra_images, extra_sds = [], []
    for index, item in enumerate(products):
        entry = dict(item)
        entry['brand_fields'] = brands.get(item['brand'], {})

        # The latest SDS only. Prefer a register file, then the latest date.
        docs = sorted(sds.get(index, []),
                      key=lambda d: (bool(d.get('register')), d['date'],
                                     d['file_name']))
        entry['sds'] = docs[-1] if docs else None
        extra_sds += [(item, d) for d in docs[:-1]]

        entry['pi'] = sorted(pis.get(index, []), key=lambda d: d['file_name'])

        imgs = sorted(images.get(index, []), key=lambda d: d['file_name'])
        chosen = None
        for img in imgs:
            parsed = parse_file_name(img['file_name'])
            if norm(parsed['product']) == norm(item['name']):
                chosen = img
                break
        if chosen is None and imgs:
            chosen = imgs[0]
        entry['image'] = chosen['path'] if chosen else None
        extra_images += [(item, i) for i in imgs if i is not chosen]
        manifest.append(entry)

    names = Counter((norm(p['brand']), norm(p['name'])) for p in products)
    duplicates = sorted('%s / %s' % (p['brand'], p['name']) for p in products
                        if names[(norm(p['brand']), norm(p['name']))] > 1)
    too_long = []
    for item in products:
        for field, limit in MAX_LENGTHS.items():
            value = item.get(field) or ''
            if len(str(value)) > limit:
                too_long.append('row %s %s (%s > %s)' % (
                    item['source_row'], field, len(str(value)), limit))

    report = {
        'sheet': os.path.basename(sheet_path),
        'register': os.path.basename(register_path),
        'products': len(products),
        'outside_core': sum(p['status'] == 'outside_core' for p in products),
        'skipped_rows': dict(skipped_rows),
        'brands': len({p['brand'] for p in products}),
        'brands_missing_fields': sorted(
            {p['brand'] for p in products} - set(brands)),
        'register_latest': len(register),
        'with_sds': sum(1 for e in manifest if e['sds']),
        'with_image': sum(1 for e in manifest if e['image']),
        'with_pi': sum(1 for e in manifest if e['pi']),
        'files': dict(sorted(stats.items())),
        'extra_sds_not_latest': len(extra_sds),
        'extra_images': len(extra_images),
        'duplicate_names': duplicates,
        'too_long': too_long,
    }
    return manifest, unmatched, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True)
    parser.add_argument('--out', default='competitors/importer/out')
    args = parser.parse_args()

    source = os.path.expanduser(args.source)
    os.makedirs(args.out, exist_ok=True)
    manifest, unmatched, report = build(source)

    with open(os.path.join(args.out, 'manifest.json'), 'w') as fh:
        json.dump({'source': source, 'report': report, 'products': manifest},
                  fh, indent=1, ensure_ascii=False)
    with open(os.path.join(args.out, 'unmatched.csv'), 'w', newline='') as fh:
        writer = csv.DictWriter(fh, ['kind', 'brand', 'product', 'path'])
        writer.writeheader()
        writer.writerows(sorted(unmatched, key=lambda r: (r['kind'], r['path'])))
    with open(os.path.join(args.out, 'report.json'), 'w') as fh:
        json.dump(report, fh, indent=1, ensure_ascii=False)

    short = {k: v for k, v in report.items()
             if k not in ('duplicate_names', 'too_long')}
    short['duplicate_names'] = len(report['duplicate_names'])
    short['too_long'] = report['too_long'][:10]
    print(json.dumps(short, indent=1))


if __name__ == '__main__':
    main()
