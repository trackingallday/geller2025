"""Staff-only import API for the competitor data.

The local script competitors/importer/upload.py sends one product for each
POST. The view does an upsert, so a second run of the script is safe. A file
that is already on the row with the same file name is not written again.
"""
import datetime
import json
import os

from django.db import transaction
from django.http import JsonResponse
from django.views.decorators.http import require_GET, require_POST

from chemsapp.models import Product
from chemsapp.staff_api import staff_api
from chemsapp.views import downscale_image

from .importer.naming import norm
from .models import CompetitorBrand, CompetitorDocument, CompetitorProduct

# The manifest keys that go directly into CompetitorProduct fields.
PRODUCT_FIELDS = [
    'base_name', 'product_range', 'status', 'status_note',
    'tier1_segment', 'tier1_positioning', 'ladder_rank', 'tier2_type', 'tier2_subtype',
    'description', 'detail', 'format', 'dilution', 'confirmed_use', 'chemistry',
    'claims', 'sds_recommended_use',
    'mpi_id', 'mpi_codes_non_dairy', 'mpi_codes_dairy', 'mpi_status',
    'geller_match_text', 'geller_step_up_text', 'hierarchy_vs_geller',
    'match_reason', 'confidence', 'source_row',
]
BRAND_FIELDS = ['segment', 'positioning', 'website']


def status_key(brand, name, file_name):
    """Return the key of one file on one product, for the status endpoint.

    The key holds the brand and the product name, because two products
    can use the same file.
    """
    return f'{brand}|{name}|{file_name}'


def resolve_geller(text):
    """Return the Geller Product for a name from the spreadsheet, or None.

    The first try is the exact name (case is ignored). The second try compares
    the normalized name with the normalized Product name, with and without
    the brand prefix.
    """
    if not text:
        return None
    exact = Product.objects.filter(name__iexact=text.strip()).first()
    if exact:
        return exact
    key = norm(text)
    if not key:
        return None
    for product in Product.objects.only('id', 'name', 'brand'):
        name_key = norm(product.name)
        if name_key == key:
            return product
        brand_key = norm(product.brand)
        if brand_key and name_key.startswith(brand_key) and name_key[len(brand_key):] == key:
            return product
    return None


def _parse_date(value):
    """Return a date from an ISO date text, or None."""
    if not value:
        return None
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        return None


def _save_document(product, kind, meta, upload):
    """Upsert one document row. Return 'written', 'skipped' or 'missing'.

    The file is written only when it is sent and the row has no file yet.
    The metadata is always brought up to date.
    """
    file_name = meta['file_name']
    doc = CompetitorDocument.objects.filter(product=product, file_name=file_name).first()
    if doc is None and upload is None:
        return 'missing'
    if doc is None:
        doc = CompetitorDocument(product=product, file_name=file_name)
    doc.kind = kind
    doc.version = meta.get('version') or ''
    doc.issued_on = _parse_date(meta.get('date'))
    doc.is_latest = True
    if doc.file:
        doc.save()
        return 'skipped'
    doc.file.save(file_name, upload, save=False)
    doc.save()
    return 'written'


def _save_image(product, image_path, upload):
    """Write the product image when it is new. Return the result word."""
    file_name = os.path.basename(image_path)
    if product.image and product.image_file_name == file_name:
        return 'skipped'
    if upload is None:
        return 'missing'
    product.image.save(file_name, upload, save=False)
    product.image_file_name = file_name
    try:
        downscale_image(product.image.path)
    except NotImplementedError:
        # The storage has no local path (for example, a remote storage).
        pass
    return 'written'


@staff_api
@require_POST
def import_product(request):
    """Upsert one competitor product, its brand and its documents.

    The body is multipart: ``data`` is the JSON of one manifest entry. The
    optional files are ``image``, ``sds`` and ``pi_0`` .. ``pi_n`` (in the
    order of ``data['pi']``).
    """
    try:
        data = json.loads(request.POST.get('data', ''))
    except json.JSONDecodeError:
        return JsonResponse({'ok': False, 'detail': 'The data field is not valid JSON.'}, status=400)
    if not isinstance(data, dict) or not data.get('brand') or not data.get('name'):
        return JsonResponse({'ok': False, 'detail': 'The data needs a brand and a name.'}, status=400)

    files = {}
    with transaction.atomic():
        brand_fields = data.get('brand_fields') or {}
        brand, _ = CompetitorBrand.objects.update_or_create(
            name=data['brand'],
            defaults={k: brand_fields[k] for k in BRAND_FIELDS if brand_fields.get(k)})

        defaults = {k: data[k] for k in PRODUCT_FIELDS if k in data and data[k] is not None}
        defaults['geller_match'] = resolve_geller(data.get('geller_match_text'))
        defaults['geller_step_up'] = resolve_geller(data.get('geller_step_up_text'))
        product, created = CompetitorProduct.objects.update_or_create(
            brand=brand, name=data['name'], defaults=defaults)

        if data.get('image'):
            files['image'] = _save_image(product, data['image'], request.FILES.get('image'))
            product.save()
        if data.get('sds'):
            files['sds'] = _save_document(
                product, CompetitorDocument.SDS, data['sds'], request.FILES.get('sds'))
        for i, meta in enumerate(data.get('pi') or []):
            files[f'pi_{i}'] = _save_document(
                product, CompetitorDocument.PI, meta, request.FILES.get(f'pi_{i}'))

    return JsonResponse({
        'ok': True,
        'id': product.id,
        'created': created,
        'geller_match': product.geller_match_id,
        'geller_step_up': product.geller_step_up_id,
        'files': files,
    })


@staff_api
@require_GET
def import_status(request):
    """Return the row counts and the files that are on the server.

    Each item in ``documents`` and ``images`` is a ``status_key``. The upload
    script uses these keys to skip the files that it sent before.
    """
    docs = (CompetitorDocument.objects.exclude(file='')
            .values_list('product__brand__name', 'product__name', 'file_name'))
    images = (CompetitorProduct.objects.exclude(image='').exclude(image__isnull=True)
              .values_list('brand__name', 'name', 'image_file_name'))
    return JsonResponse({
        'ok': True,
        'counts': {
            'brands': CompetitorBrand.objects.count(),
            'products': CompetitorProduct.objects.count(),
            'sds': CompetitorDocument.objects.filter(kind=CompetitorDocument.SDS).count(),
            'pi': CompetitorDocument.objects.filter(kind=CompetitorDocument.PI).count(),
            'images': images.count(),
        },
        'documents': sorted(status_key(*row) for row in docs),
        'images': sorted(status_key(*row) for row in images),
    })
