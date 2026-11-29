"""Push competitor products into the Geller AI search index.

The AI server (geller_ai) has the route POST /ingest/competitor/<pk>. It
erases the rows of that competitor product and writes new rows from this
payload. The payload is an explicit field allowlist (``DETAIL_FIELDS``).
Do not change it into a dump of all the model fields.
"""
import base64

import requests
from django.conf import settings
from rest_framework.authtoken.models import Token

from .models import CompetitorProduct


# The CompetitorProduct fields that go to the AI, as they are.
DETAIL_FIELDS = (
    'name', 'product_range', 'status', 'status_note',
    'tier1_segment', 'tier1_positioning', 'tier2_type', 'tier2_subtype',
    'description', 'detail', 'format', 'dilution', 'confirmed_use', 'chemistry',
    'claims', 'sds_recommended_use',
    'mpi_id', 'mpi_codes_non_dairy', 'mpi_codes_dairy', 'mpi_status',
    'geller_match_text', 'geller_step_up_text', 'hierarchy_vs_geller',
    'match_reason', 'confidence',
)


def _geller_product(product):
    """The name and code of a linked Geller product. No other field (no prices)."""
    if product is None:
        return None
    return {'name': product.name, 'productCode': product.productCode or ''}


def competitor_detail(product):
    """The AI payload `detail` of one competitor product."""
    detail = {field: getattr(product, field) for field in DETAIL_FIELDS}
    detail['id'] = product.pk
    detail['brand'] = product.brand.name
    detail['status'] = product.get_status_display()
    detail['geller_match'] = _geller_product(product.geller_match)
    detail['geller_step_up'] = _geller_product(product.geller_step_up)
    return detail


def competitor_documents(product):
    """The latest SDS and PI files of a product, as base64.

    A row whose file is missing from storage is skipped and gives a warning.
    """
    documents, warnings = [], []
    for doc in product.documents.filter(is_latest=True).order_by('kind', 'pk'):
        try:
            with doc.file.open('rb') as f:
                data = f.read()
        except (FileNotFoundError, OSError, ValueError) as e:
            warnings.append(f'{doc.file_name}: file missing ({e})')
            continue
        documents.append({
            'kind': doc.kind,
            'file_name': doc.file_name,
            'b64': base64.b64encode(data).decode('ascii'),
        })
    return documents, warnings


def sync_competitor_to_geller_ai(product, user, include_pdfs, timeout=None):
    """Send one competitor product to the AI. Returns the AI JSON response.

    Raises requests.Timeout or requests.RequestException on failure. The
    caller decides how to show the failure.
    """
    payload = {'detail': competitor_detail(product), 'include_pdfs': include_pdfs}
    local_warnings = []
    if include_pdfs:
        payload['documents'], local_warnings = competitor_documents(product)

    token, _ = Token.objects.get_or_create(user=user)
    response = requests.post(
        f'{settings.GELLER_AI_ENDPOINT}/ingest/competitor/{product.pk}',
        json=payload,
        headers={'Authorization': f'Token {token.key}'},
        timeout=timeout or settings.GELLER_AI_SYNC_TIMEOUT,
    )
    response.raise_for_status()
    data = response.json()
    if local_warnings:
        data['warnings'] = local_warnings + list(data.get('warnings') or [])
    return data


def competitor_queryset():
    """All competitor products, in the order the bulk sync sends them."""
    return (CompetitorProduct.objects
            .select_related('brand', 'geller_match', 'geller_step_up')
            .order_by('pk'))

