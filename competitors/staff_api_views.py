"""Staff JSON API for the competitor screen of the admin app.

The admin app reads and edits the competitor brands, products and documents
through these views. The importer uses its own views in ``views.py``.

Every view needs a staff token or a staff session (``@staff_api``).
"""
import json
import logging
import os
import tempfile

import requests
from django import forms
from django.db.models import Count, Q
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from chemsapp.staff_api import (
    error, form_data, form_errors_response, json_body, ok, search_q, staff_api)
from chemsapp.views import downscale_image

from . import move_products as mover
from .ai_sync import sync_competitor_to_geller_ai
from .models import CompetitorBrand, CompetitorDocument, CompetitorProduct

logger = logging.getLogger(__name__)

PAGE_SIZE = 50
SEARCH_FIELDS = [
    'name', 'brand__name', 'product_range', 'tier2_type', 'tier2_subtype',
    'description', 'geller_match_text', 'geller_match__name', 'mpi_id',
]
SORTS = {
    'name': ['brand__name', 'name'],
    'brand': ['brand__name', 'name'],
    'updated': ['-updated_at', 'pk'],
    'type': ['tier2_type', 'tier2_subtype', 'name'],
}

PRODUCT_FIELDS = [
    'brand', 'name', 'base_name', 'product_range', 'status', 'status_note',
    'tier1_segment', 'tier1_positioning', 'ladder_rank', 'tier2_type', 'tier2_subtype',
    'description', 'detail', 'format', 'dilution', 'confirmed_use', 'chemistry',
    'claims', 'sds_recommended_use',
    'mpi_id', 'mpi_codes_non_dairy', 'mpi_codes_dairy', 'mpi_status',
    'geller_match', 'geller_step_up', 'geller_match_text', 'geller_step_up_text',
    'hierarchy_vs_geller', 'match_reason', 'confidence', 'image',
]


class ProductForm(forms.ModelForm):
    class Meta:
        model = CompetitorProduct
        fields = PRODUCT_FIELDS


class DocumentForm(forms.ModelForm):
    class Meta:
        model = CompetitorDocument
        fields = ['kind', 'file', 'version', 'issued_on', 'is_latest']


class BrandForm(forms.ModelForm):
    class Meta:
        model = CompetitorBrand
        fields = ['name', 'segment', 'positioning', 'website']


def _url(request, field_file):
    """The absolute URL of a stored file, or None."""
    if not field_file:
        return None
    return request.build_absolute_uri(field_file.url)


def _file_size(field_file):
    """The size of a stored file in bytes, or None when the file is gone."""
    try:
        return field_file.size
    except (OSError, ValueError):
        return None


def _ref(product):
    """A Geller product as ``{id, name}``, or None."""
    return {'id': product.pk, 'name': product.name} if product else None


def _brand(brand, product_count=None):
    row = {
        'id': brand.pk,
        'name': brand.name,
        'segment': brand.segment,
        'positioning': brand.positioning,
        'website': brand.website,
    }
    if product_count is not None:
        row['product_count'] = product_count
    return row


def _document(request, document):
    return {
        'id': document.pk,
        'kind': document.kind,
        'file_name': document.file_name,
        'url': _url(request, document.file),
        'size': _file_size(document.file),
        'version': document.version,
        'issued_on': document.issued_on.isoformat() if document.issued_on else None,
        'is_latest': document.is_latest,
        'uploaded_at': document.uploaded_at.isoformat() if document.uploaded_at else None,
    }


def _list_row(request, product):
    """One product for the list. The counts come from the annotated queryset."""
    return {
        'id': product.pk,
        'brand': {'id': product.brand_id, 'name': product.brand.name},
        'name': product.name,
        'product_range': product.product_range,
        'status': product.status,
        'tier1_segment': product.tier1_segment,
        'tier2_type': product.tier2_type,
        'tier2_subtype': product.tier2_subtype,
        'format': product.format,
        'image_url': _url(request, product.image),
        'sds_count': product.sds_count,
        'pi_count': product.pi_count,
        'geller_match': _ref(product.geller_match),
        'geller_match_text': product.geller_match_text,
    }


def _detail(request, product):
    row = {field: getattr(product, field) for field in PRODUCT_FIELDS
           if field not in ('brand', 'geller_match', 'geller_step_up', 'image')}
    row.update({
        'id': product.pk,
        'slug': product.slug,
        'brand': _brand(product.brand),
        'geller_match': _ref(product.geller_match),
        'geller_step_up': _ref(product.geller_step_up),
        'image_url': _url(request, product.image),
        'image_file_name': product.image_file_name,
        'source_row': product.source_row,
        'updated_at': product.updated_at.isoformat() if product.updated_at else None,
        'documents': [_document(request, d) for d in product.documents.all()],
    })
    return row


def _product_queryset():
    return CompetitorProduct.objects.select_related('brand', 'geller_match', 'geller_step_up')


def _filtered(request):
    """The product queryset with the list filters of ``request.GET``."""
    queryset = _product_queryset().annotate(
        sds_count=Count('documents', filter=Q(documents__kind=CompetitorDocument.SDS)),
        pi_count=Count('documents', filter=Q(documents__kind=CompetitorDocument.PI)),
    )
    params = request.GET
    search = params.get('q', '').strip()
    if search:
        queryset = queryset.filter(search_q(search, SEARCH_FIELDS))
    if params.get('brand', '').isdigit():
        queryset = queryset.filter(brand_id=int(params['brand']))
    if params.get('status') in (CompetitorProduct.ACTIVE, CompetitorProduct.OUTSIDE_CORE):
        queryset = queryset.filter(status=params['status'])
    if params.get('segment'):
        queryset = queryset.filter(tier1_segment=params['segment'])
    if params.get('type'):
        queryset = queryset.filter(tier2_type=params['type'])
    has = {'1': True, '0': False}
    if params.get('sds') in has:
        queryset = queryset.filter(sds_count__gt=0) if has[params['sds']] else queryset.filter(sds_count=0)
    if params.get('pi') in has:
        queryset = queryset.filter(pi_count__gt=0) if has[params['pi']] else queryset.filter(pi_count=0)
    if params.get('image') in has:
        no_image = Q(image__isnull=True) | Q(image='')
        queryset = queryset.exclude(no_image) if has[params['image']] else queryset.filter(no_image)
    match = params.get('match')
    if match == 'matched':
        queryset = queryset.filter(geller_match__isnull=False)
    elif match == 'unresolved':
        # The sheet names a Geller product, but no Geller row matched it.
        queryset = queryset.filter(geller_match__isnull=True).exclude(geller_match_text='')
    elif match == 'none':
        queryset = queryset.filter(geller_match__isnull=True, geller_match_text='')
    return queryset.order_by(*SORTS.get(params.get('sort'), SORTS['name']))


@staff_api
@require_http_methods(['GET', 'POST'])
def product_list(request):
    """GET: one page of competitor products. POST: make a product (multipart or JSON).

    Filters: ``q``, ``brand`` (id), ``status``, ``segment``, ``type``,
    ``sds``/``pi``/``image`` (``0`` or ``1``), ``match``
    (``matched``, ``unresolved`` or ``none``), ``sort``
    (``name``, ``brand``, ``updated`` or ``type``) and ``page``.
    """
    if request.method == 'POST':
        form = ProductForm(form_data(request), request.FILES)
        if not form.is_valid():
            return form_errors_response(form)
        product = form.save()
        _after_image_save(product, 'image' in request.FILES)
        return ok(_detail(request, _product_queryset().get(pk=product.pk)))

    queryset = _filtered(request)
    total = queryset.count()
    try:
        page = max(1, int(request.GET.get('page', '1')))
    except ValueError:
        page = 1
    start = (page - 1) * PAGE_SIZE
    rows = queryset[start:start + PAGE_SIZE]
    return ok({
        'products': [_list_row(request, row) for row in rows],
        'total': total,
        'page': page,
        'page_size': PAGE_SIZE,
        'has_more': start + PAGE_SIZE < total,
    })


def _after_image_save(product, new_image):
    """Shrink a new image, and keep its original name for the importer."""
    if not new_image or not product.image:
        if not product.image and product.image_file_name:
            product.image_file_name = ''
            product.save(update_fields=['image_file_name', 'updated_at'])
        return
    downscale_image(product.image.path)
    product.image_file_name = os.path.basename(product.image.name)
    product.save(update_fields=['image_file_name', 'updated_at'])


@staff_api
@require_http_methods(['GET', 'PATCH', 'POST', 'DELETE'])
def product_detail(request, product_id):
    """GET: one product with its documents. PATCH or POST: change it. DELETE: remove it.

    A change sends only the fields that change. A file needs a multipart
    POST, because Django reads ``request.FILES`` only on a POST.
    ``image-clear=on`` removes the image.
    """
    product = get_object_or_404(_product_queryset(), pk=product_id)
    if request.method == 'DELETE':
        for document in product.documents.all():
            document.file.delete(save=False)
        if product.image:
            product.image.delete(save=False)
        product.delete()
        return ok({'deleted': product_id})

    if request.method in ('PATCH', 'POST'):
        data = form_data(request) if request.method == 'POST' else json_body(request)
        merged = _merged(ProductForm, product, data, skip=('image',))
        old_image = product.image.name if product.image else None
        form = ProductForm(merged, request.FILES, instance=product)
        if not form.is_valid():
            return form_errors_response(form)
        product = form.save()
        new_image = 'image' in request.FILES
        if old_image and (new_image or not product.image):
            product.image.storage.delete(old_image)
        _after_image_save(product, new_image)
        product = _product_queryset().get(pk=product.pk)
    return ok(_detail(request, product))


def _merged(form_class, instance, data, skip=()):
    """The stored values of ``instance``, with the sent ``data`` on top.

    A change sends only the fields that change. This fills the other fields
    from the stored row, so the form does not empty them. A ``None`` value
    becomes an empty string, which Django reads as "no value".
    """
    sent = data.dict() if hasattr(data, 'dict') else dict(data)
    stored = {k: v for k, v in form_class(instance=instance).initial.items() if k not in skip}
    return {k: ('' if v is None else v) for k, v in {**stored, **sent}.items()}


@staff_api
@require_http_methods(['POST'])
def document_create(request, product_id):
    """POST (multipart): add an SDS or a PI sheet to a product.

    Fields: ``kind``, ``file``, and optional ``version``, ``issued_on``
    and ``is_latest``. A new latest SDS makes the other SDS rows not latest.
    """
    product = get_object_or_404(CompetitorProduct, pk=product_id)
    data = _merged(DocumentForm, CompetitorDocument(), form_data(request), skip=('file',))
    data.setdefault('is_latest', 'true')
    form = DocumentForm(data, request.FILES)
    upload = request.FILES.get('file')
    if upload and product.documents.filter(file_name=upload.name).exists():
        return error(f'This product already has a file called "{upload.name}".')
    if not form.is_valid():
        return form_errors_response(form)
    document = form.save(commit=False)
    document.product = product
    document.file_name = upload.name
    document.save()
    _keep_one_latest(document)
    return ok(_document(request, document))


def _keep_one_latest(document):
    """Only one SDS of a product is the latest copy."""
    if document.kind == CompetitorDocument.SDS and document.is_latest:
        (CompetitorDocument.objects
         .filter(product_id=document.product_id, kind=CompetitorDocument.SDS)
         .exclude(pk=document.pk).update(is_latest=False))


@staff_api
@require_http_methods(['PATCH', 'POST', 'DELETE'])
def document_detail(request, document_id):
    """PATCH: change ``kind``, ``version``, ``issued_on`` or ``is_latest``.

    POST (multipart) with ``file`` replaces the file. DELETE removes the row
    and its file.
    """
    document = get_object_or_404(CompetitorDocument, pk=document_id)
    if request.method == 'DELETE':
        document.file.delete(save=False)
        document.delete()
        return ok({'deleted': document_id})

    data = form_data(request) if request.method == 'POST' else json_body(request)
    merged = _merged(DocumentForm, document, data, skip=('file',))
    old_file = document.file.name
    form = DocumentForm(merged, request.FILES, instance=document)
    if not form.is_valid():
        return form_errors_response(form)
    document = form.save(commit=False)
    upload = request.FILES.get('file')
    if upload:
        document.file_name = upload.name
    document.save()
    if upload and old_file:
        document.file.storage.delete(old_file)
    _keep_one_latest(document)
    return ok(_document(request, document))


@staff_api
@require_http_methods(['GET'])
def document_download(request, document_id):
    """GET: the file as an attachment, with its original file name."""
    document = get_object_or_404(CompetitorDocument, pk=document_id)
    try:
        handle = document.file.open('rb')
    except (OSError, ValueError):
        return error('The file is not on the server.', status=404)
    return FileResponse(handle, as_attachment=True, filename=document.file_name)


@staff_api
@require_http_methods(['GET'])
def options(request):
    """GET: the values for the filters: brands with counts, segments and types."""
    brands = CompetitorBrand.objects.annotate(product_count=Count('products')).order_by('name')
    products = CompetitorProduct.objects
    segments = (products.exclude(tier1_segment='').values_list('tier1_segment', flat=True)
                .distinct().order_by('tier1_segment'))
    types = (products.exclude(tier2_type='').values_list('tier2_type', flat=True)
             .distinct().order_by('tier2_type'))
    return ok({
        'brands': [_brand(b, b.product_count) for b in brands],
        'segments': list(segments),
        'types': list(types),
        'statuses': [{'value': v, 'label': l} for v, l in CompetitorProduct.STATUS_CHOICES],
    })


@staff_api
@require_http_methods(['PATCH'])
def brand_detail(request, brand_id):
    """PATCH: change a brand's name, segment, positioning or website."""
    brand = get_object_or_404(CompetitorBrand, pk=brand_id)
    merged = _merged(BrandForm, brand, json_body(request))
    form = BrandForm(merged, instance=brand)
    if not form.is_valid():
        return form_errors_response(form)
    brand = form.save()
    return ok(_brand(brand, brand.products.count()))


@staff_api
@require_http_methods(['POST'])
def product_sync_geller_ai(request, product_id):
    """Push one competitor product into the Geller AI search index.

    ``include_pdfs`` (default true) also sends the latest SDS and PI files.
    """
    product = get_object_or_404(
        CompetitorProduct.objects.select_related('brand', 'geller_match', 'geller_step_up'),
        pk=product_id)
    include_pdfs = str(form_data(request).get('include_pdfs', 'true')).lower() == 'true'
    try:
        data = sync_competitor_to_geller_ai(product, request.user, include_pdfs)
    except requests.Timeout:
        logger.warning('Geller AI sync timed out for competitor product %s', product.pk)
        return error('Geller AI timed out. Try again.', status=504)
    except requests.HTTPError as e:
        code = e.response.status_code if e.response is not None else '?'
        logger.warning('Geller AI refused competitor product %s: %s', product.pk, e)
        return error(f'Geller AI refused the sync (HTTP {code}).', status=502)
    except requests.RequestException as e:
        logger.warning('Geller AI sync failed for competitor product %s: %s', product.pk, e)
        return error('Could not reach Geller AI.', status=502)
    return ok(data)


@staff_api
@require_http_methods(['GET', 'POST'])
def move_products(request):
    """Move the non-Geller products to the competitor products (see move_products.py).

    GET gives the plan and changes nothing. POST needs ``confirm: "MOVE"``.
    Download the backup (``move_products_backup``) before the POST.
    """
    if request.method == 'GET':
        return ok(mover.plan())
    if json_body(request).get('confirm') != mover.CONFIRM_WORD:
        return error(f'Send confirm: "{mover.CONFIRM_WORD}" to move the products.', 400)
    return ok(mover.apply_move())


@staff_api
@require_http_methods(['GET'])
def move_products_backup(request):
    """A zip of the rows and files that the move changes or deletes."""
    tmp = tempfile.TemporaryFile()
    summary = mover.build_backup(tmp)
    tmp.seek(0)
    stamp = timezone.now().strftime('%Y%m%d-%H%M%S')
    response = FileResponse(tmp, as_attachment=True, filename=f'products-backup-{stamp}.zip',
                            content_type='application/zip')
    response['X-Backup-Summary'] = json.dumps({k: v for k, v in summary.items()
                                               if k != 'missing_files'}
                                              | {'missing_files': len(summary['missing_files'])})
    return response
