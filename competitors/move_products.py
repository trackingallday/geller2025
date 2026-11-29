"""Move the non-Geller products from ``chemsapp.Product`` to the competitor products.

The client asked for this on 2026-11-29. The rules:

- The products of the brands in ``KEEP_BRANDS`` stay where they are.
- A public product stays where it is (for example the Hydrion test strips).
- The products of the brands in ``DELETE_BRANDS`` are test rows. They are deleted.
- All other products move. A product moves into the competitor product with
  the same brand and name, if there is one. Then an empty field on one side
  gets the value of the other side. A field with a value is not changed.
- The SDS and info sheets become competitor documents. The first image
  becomes the competitor image, if the competitor product has no image.
- A competitor product with a moved product as its Geller match (or step-up)
  loses that link. The old product name goes into ``geller_match_text``
  (or ``geller_step_up_text``), if that field is empty.
- At the end, the old product rows are deleted.

``build_backup`` writes a zip of the rows and files before the move.
"""
import json
import logging
import os
import zipfile

from django.core import serializers
from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

from chemsapp.models import Product, ProductDocument
from chemsapp.views import downscale_image

from .importer.naming import norm
from .models import CompetitorBrand, CompetitorDocument, CompetitorProduct

logger = logging.getLogger(__name__)

KEEP_BRANDS = {'Geller', 'Equipment', 'Other', 'HD'}
DELETE_BRANDS = {'asfasfd'}
CONFIRM_WORD = 'MOVE'

# Product field -> competitor field. An empty competitor field gets the value.
FIELD_MAP = [
    ('description', 'description'),
    ('product_range', 'product_range'),
    ('amountDesc', 'dilution'),
    ('properties', 'format'),
]
PRODUCT_DOC_KIND = {ProductDocument.SDS: CompetitorDocument.SDS,
                    ProductDocument.INFO: CompetitorDocument.PI}


def products_to_move():
    return (Product.objects.exclude(brand__in=KEEP_BRANDS | DELETE_BRANDS)
            .exclude(brand__isnull=True).exclude(public=True).order_by('brand', 'name', 'pk'))


def public_kept():
    """The public non-Geller products. They stay, so they are not in products_to_move."""
    return (Product.objects.exclude(brand__in=KEEP_BRANDS | DELETE_BRANDS)
            .exclude(brand__isnull=True).filter(public=True).order_by('brand', 'name', 'pk'))


def products_to_delete():
    return Product.objects.filter(brand__in=DELETE_BRANDS).order_by('pk')


def _text(value):
    return (value or '').strip()


def _detail_text(product):
    """The competitor ``detail`` text: the product code, the use and the directions."""
    parts = []
    codes = ', '.join(c for c in [_text(product.productCode), _text(product.productCodes)] if c)
    if codes:
        parts.append(f'Product code: {codes}')
    for label, value in [('Subheading', product.subheading), ('Use', product.usageType),
                         ('Application', product.application),
                         ('Directions', product.directions), ('Procedure', product.procedure)]:
        if _text(value):
            parts.append(f'{label}: {_text(value)}')
    return '\n\n'.join(parts)


def _find_target(product):
    """The competitor product with the same brand and name, or None."""
    brand = CompetitorBrand.objects.filter(name__iexact=_text(product.brand)).first()
    if not brand:
        return None
    key = norm(product.name)
    for candidate in CompetitorProduct.objects.filter(brand=brand):
        if norm(candidate.name) == key:
            return candidate
    return None


def _documents_of(product):
    """(competitor kind, source FieldFile, version, issued_on) of each file of the product."""
    out = []
    for doc in ProductDocument.objects.filter(product=product).order_by('-uploaded_at', '-pk'):
        if doc.file and doc.kind in PRODUCT_DOC_KIND:
            out.append((PRODUCT_DOC_KIND[doc.kind], doc.file, doc.version or '', doc.issued_on))
    kinds = {kind for kind, *_ in out}
    if product.sdsSheet and CompetitorDocument.SDS not in kinds:
        out.append((CompetitorDocument.SDS, product.sdsSheet, '', None))
    if product.infoSheet and CompetitorDocument.PI not in kinds:
        out.append((CompetitorDocument.PI, product.infoSheet, '', None))
    return out


def _image_of(product):
    for field in (product.primaryImageLink, product.secondaryImageLink):
        if field:
            return field
    return None


def _matches_of(products):
    ids = [p.pk for p in products]
    return (CompetitorProduct.objects.filter(geller_match_id__in=ids).count(),
            CompetitorProduct.objects.filter(geller_step_up_id__in=ids).count())


def plan():
    """What the move will do, with no change to the database."""
    rows, merge, new = [], 0, 0
    products = list(products_to_move())
    for p in products:
        target = _find_target(p)
        merge += bool(target)
        new += not target
        rows.append({
            'id': p.pk, 'brand': p.brand, 'name': p.name, 'code': p.productCode,
            'action': 'merge' if target else 'new',
            'target_id': target.pk if target else None,
            'documents': len(_documents_of(p)),
        })
    match_links, step_up_links = _matches_of(products)
    deleted = list(products_to_delete().values('id', 'brand', 'name'))
    return {
        'move': len(products), 'merge': merge, 'new': new,
        'public_kept': list(public_kept().values('id', 'brand', 'name')),
        'new_brands': sorted({_text(p.brand) for p in products
                              if not CompetitorBrand.objects.filter(name__iexact=_text(p.brand)).exists()}),
        'documents': sum(r['documents'] for r in rows),
        'geller_match_links_cleared': match_links,
        'geller_step_up_links_cleared': step_up_links,
        'delete_test_rows': deleted,
        'keep_brands': sorted(KEEP_BRANDS),
        'products': rows,
    }


def _file_entries(product):
    seen = set()
    for field in [product.infoSheet, product.sdsSheet, product.primaryImageLink,
                  product.secondaryImageLink, product.mpi_approval_sheet,
                  product.application_sheet]:
        if field and field.name not in seen:
            seen.add(field.name)
            yield field
    for doc in ProductDocument.objects.filter(product=product):
        if doc.file and doc.file.name not in seen:
            seen.add(doc.file.name)
            yield doc.file


def build_backup(out):
    """Write a zip of every product that the move changes or deletes, to the file object ``out``.

    The zip has ``products.json`` (Django serializer format, with the M2M
    links), ``documents.json`` (the ProductDocument rows),
    ``competitor_links.json`` (the competitor products that point to these
    products) and the files under ``files/``. Returns a summary dict.
    """
    products = list(products_to_move()) + list(products_to_delete())
    ids = [p.pk for p in products]
    documents = ProductDocument.objects.filter(product_id__in=ids)
    links = list(CompetitorProduct.objects.filter(geller_match_id__in=ids).values(
        'id', 'brand__name', 'name', 'geller_match_id', 'geller_match_text'))
    links += list(CompetitorProduct.objects.filter(geller_step_up_id__in=ids).values(
        'id', 'brand__name', 'name', 'geller_step_up_id', 'geller_step_up_text'))
    files, missing = 0, []
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('products.json', serializers.serialize('json', products, indent=1))
        zf.writestr('documents.json', serializers.serialize('json', documents, indent=1))
        zf.writestr('competitor_links.json', json.dumps(links, indent=1))
        for product in products:
            for field in _file_entries(product):
                try:
                    with field.open('rb') as f:
                        zf.writestr(f'files/{field.name}', f.read())
                    files += 1
                except (FileNotFoundError, OSError, ValueError):
                    missing.append(field.name)
        summary = {'made_at': timezone.now().isoformat(), 'products': len(products),
                   'documents': documents.count(), 'competitor_links': len(links),
                   'files': files, 'missing_files': missing}
        zf.writestr('summary.json', json.dumps(summary, indent=1))
    return summary


def _read(field):
    with field.open('rb') as f:
        return f.read()


def _move_one(product, report):
    target = _find_target(product)
    if target:
        report['merged'] += 1
    else:
        brand = CompetitorBrand.objects.filter(name__iexact=_text(product.brand)).first()
        if not brand:
            brand = CompetitorBrand.objects.create(name=_text(product.brand))
            report['brands_created'].append(brand.name)
        target = CompetitorProduct(brand=brand, name=_text(product.name)[:255])
        report['created'] += 1

    for source, dest in FIELD_MAP:
        if not _text(getattr(target, dest)) and _text(getattr(product, source)):
            setattr(target, dest, _text(getattr(product, source)))
    detail = _detail_text(product)
    if detail and not _text(target.detail):
        target.detail = detail
    elif detail and _text(product.productCode) and product.productCode not in target.detail:
        target.detail = f'{target.detail}\n\nProduct code: {_text(product.productCode)}'
    if not _text(target.confirmed_use) and _text(product.application):
        target.confirmed_use = _text(product.application)
    if not target.mpi_status and product.mpi_approval:
        target.mpi_status = 'MPI approved'
    target.save()

    image = _image_of(product)
    if image and not target.image:
        try:
            target.image.save(os.path.basename(image.name), ContentFile(_read(image)), save=False)
            target.image_file_name = os.path.basename(image.name)
            target.save(update_fields=['image', 'image_file_name', 'updated_at'])
            try:
                downscale_image(target.image.path)
            except NotImplementedError:
                pass  # A storage with no local path: keep the image as it is.
            report['images'] += 1
        except (FileNotFoundError, OSError, ValueError):
            report['missing_files'].append(image.name)

    names = set(target.documents.values_list('file_name', flat=True))
    has_latest_sds = target.documents.filter(kind=CompetitorDocument.SDS, is_latest=True).exists()
    for kind, field, version, issued_on in _documents_of(product):
        file_name = os.path.basename(field.name)
        if file_name in names:
            report['documents_skipped'] += 1
            continue
        try:
            content = _read(field)
        except (FileNotFoundError, OSError, ValueError):
            report['missing_files'].append(field.name)
            continue
        latest = not (kind == CompetitorDocument.SDS and has_latest_sds)
        document = CompetitorDocument(product=target, kind=kind, file_name=file_name,
                                      version=version, issued_on=issued_on, is_latest=latest)
        document.file.save(file_name, ContentFile(content), save=False)
        document.save()
        names.add(file_name)
        has_latest_sds = has_latest_sds or kind == CompetitorDocument.SDS
        report['documents'] += 1

    for fk, text_field in [('geller_match', 'geller_match_text'),
                           ('geller_step_up', 'geller_step_up_text')]:
        for linked in CompetitorProduct.objects.filter(**{f'{fk}_id': product.pk}):
            if not _text(getattr(linked, text_field)):
                setattr(linked, text_field, _text(product.name)[:255])
            setattr(linked, fk, None)
            linked.save(update_fields=[fk, text_field, 'updated_at'])
            report[f'{fk}_links_cleared'] += 1
    return target


@transaction.atomic
def apply_move():
    """Do the move. Returns a report dict. A database error undoes all rows.

    The new files stay on the volume if the database work is undone. They
    are not linked to a row then.
    """
    report = {'merged': 0, 'created': 0, 'brands_created': [], 'documents': 0,
              'documents_skipped': 0, 'images': 0, 'geller_match_links_cleared': 0,
              'geller_step_up_links_cleared': 0, 'products_deleted': 0,
              'test_rows_deleted': 0, 'missing_files': []}
    products = list(products_to_move())
    for product in products:
        _move_one(product, report)
    report['products_deleted'] = Product.objects.filter(pk__in=[p.pk for p in products]).delete()[1].get(
        'chemsapp.Product', 0)
    report['test_rows_deleted'] = products_to_delete().delete()[1].get('chemsapp.Product', 0)
    logger.info('Moved non-Geller products: %s', {k: v for k, v in report.items()
                                                   if k != 'missing_files'})
    return report
