"""SDS update emails: subscribe on the website, email on a new SDS.

The website SDS form has a box "Email me when this SDS changes". If the
person ticks it, ``subscribe_from_form`` makes an ``SdsSubscription`` row.
When staff upload a new SDS for the product, a post_save signal on
``ProductDocument`` calls ``notify_subscribers`` after the commit. Each
email has a download link and an unsubscribe link.
"""
import logging

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from postmarker.core import PostmarkClient

from .models import ProductDocument, SdsSubscription
from .staff_api import error, ok, search_q, staff_api
from .workflow_api_views import _page, _when

logger = logging.getLogger(__name__)

# The site that serves /product_download/ and the unsubscribe page.
PUBLIC_API_URL = getattr(settings, 'PUBLIC_API_URL', 'https://admin.geller.co.nz').rstrip('/')
# Postmark takes 500 messages or fewer in one batch.
BATCH_SIZE = 500

# Form key -> model field. All are required when the box is ticked.
FORM_FIELDS = {
    'nameFrom': 'name',
    'emailFrom': 'email',
    'companyName': 'company',
    'phone': 'phone',
    'address': 'address',
    'businessType': 'business_type',
    'distributorName': 'distributor',
}
FIELD_LABELS = {
    'name': 'name', 'email': 'email', 'company': 'company name', 'phone': 'phone number',
    'address': 'address', 'business_type': 'business type', 'distributor': 'distributor',
}
SEARCH_FIELDS = ['name', 'email', 'company', 'phone', 'address', 'business_type',
                 'distributor', 'product__name']


def wants_subscription(data):
    """True if the form box is ticked. A ticked HTML checkbox sends "on"."""
    return str(data.get('subscribe', '')).strip().lower() in ('on', 'true', '1', 'yes')


def _url(name, *args):
    return PUBLIC_API_URL + reverse(name, args=args)


def unsubscribe_url(subscription):
    return _url('sds_unsubscribe', str(subscription.token))


def download_url(product):
    return _url('product_download', product.pk, 'sds')


def subscribe_from_form(data, product, contact=None):
    """Make or renew the subscription from the SDS form data.

    Returns ``(subscription, errors)``. If a field is missing or the email is
    not valid, the subscription is ``None`` and ``errors`` names the fields.
    """
    values = {field: str(data.get(key) or '').strip() for key, field in FORM_FIELDS.items()}
    values['email'] = values['email'].lower()
    errors = [f'Enter your {FIELD_LABELS[field]}.' for field, value in values.items() if not value]
    if values['email']:
        try:
            validate_email(values['email'])
        except ValidationError:
            errors.append('Enter a valid email address.')
    if errors:
        return None, errors

    email = values.pop('email')
    subscription, _ = SdsSubscription.objects.update_or_create(
        product=product, email=email,
        defaults={**values, 'contact': contact, 'unsubscribed_at': None},
    )
    return subscription, []


def confirmation_body(subscription):
    """The email that tells the person that the subscription is on."""
    return '\n'.join([
        f'Hi {subscription.name},',
        '',
        f'You will get an email each time a new safety data sheet (SDS) for '
        f'{subscription.product.name} is available.',
        '',
        f'Download the current SDS: {download_url(subscription.product)}',
        '',
        f'To stop these emails, open this link: {unsubscribe_url(subscription)}',
        '',
        'Geller Chemicals',
    ])


def _update_body(subscription, document):
    version = f' (version {document.version})' if document.version else ''
    issued = f'\nDate of issue: {document.issued_on:%d %B %Y}' if document.issued_on else ''
    return '\n'.join([
        f'Hi {subscription.name},',
        '',
        f'A new safety data sheet (SDS) for {subscription.product.name} is available{version}.{issued}',
        '',
        f'Download the SDS: {download_url(subscription.product)}',
        '',
        'The link always gives the newest version.',
        '',
        'You get this email because you asked for SDS updates on geller.co.nz.',
        f'To stop these emails, open this link: {unsubscribe_url(subscription)}',
        '',
        'Geller Chemicals',
    ])


def _message(subscription, subject, body):
    link = unsubscribe_url(subscription)
    return {
        'From': 'noreply@geller.co.nz',
        'To': subscription.email,
        'Subject': subject,
        'TextBody': body,
        'ReplyTo': settings.EMAIL_ADMIN,
        # postmarker wants a dict here. It makes the Name/Value list itself.
        'Headers': {'List-Unsubscribe': f'<{link}>'},
    }


def send_confirmation(subscription):
    """Send the confirmation email. A failure goes to the log only."""
    try:
        postmark = PostmarkClient(server_token=settings.POSTMARK_SERVER_API_TOKEN)
        responses = postmark.emails.send_batch(_message(
            subscription, f'SDS updates for {subscription.product.name}',
            confirmation_body(subscription)))
    except Exception as exc:  # Postmark raises many kinds of errors.
        logger.error('SDS subscription confirmation to %s failed: %s', subscription.email, exc)
        return
    for response in responses:
        if response.get('ErrorCode', 0) != 0:
            logger.error('SDS subscription confirmation to %s refused: %s',
                         subscription.email, response.get('Message'))


def notify_subscribers(document_id):
    """Email each active subscriber of the product of this new SDS.

    Returns the number of emails that Postmark accepted. The function does
    nothing if the document is not the current SDS of the product.
    """
    document = (ProductDocument.objects.select_related('product')
                .filter(pk=document_id).first())
    if document is None or document.variant_id or document.kind != ProductDocument.SDS:
        return 0
    if not document.is_current:
        return 0
    subscriptions = list(document.product.sds_subscriptions
                         .filter(unsubscribed_at=None).select_related('product'))
    if not subscriptions:
        return 0

    subject = f'New SDS for {document.product.name}'
    postmark = PostmarkClient(server_token=settings.POSTMARK_SERVER_API_TOKEN)
    sent_ids = []
    for start in range(0, len(subscriptions), BATCH_SIZE):
        chunk = subscriptions[start:start + BATCH_SIZE]
        try:
            responses = postmark.emails.send_batch(
                *[_message(row, subject, _update_body(row, document)) for row in chunk])
        except Exception as exc:  # Postmark raises many kinds of errors.
            logger.error('SDS update emails for document %s failed: %s', document_id, exc)
            continue
        for row, response in zip(chunk, responses):
            if response.get('ErrorCode', 0) == 0:
                sent_ids.append(row.pk)
            else:
                logger.error('SDS update email to %s failed: %s', row.email, response.get('Message'))

    if sent_ids:
        from django.db.models import F
        SdsSubscription.objects.filter(pk__in=sent_ids).update(
            sent_count=F('sent_count') + 1, last_sent_at=timezone.now(),
            last_sent_document=document)
    logger.info('SDS update for document %s: %s of %s emails sent',
                document_id, len(sent_ids), len(subscriptions))
    return len(sent_ids)


# ---------------------------------------------------------------------------
# Public unsubscribe page
# ---------------------------------------------------------------------------

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>SDS updates - Geller Chemicals</title>
<style>
body{{font-family:Arial,sans-serif;background:#f4f4f4;color:#222;margin:0;padding:40px 16px}}
.box{{max-width:480px;margin:0 auto;background:#fff;padding:32px;border-radius:6px}}
button{{background:#0b5394;color:#fff;border:0;padding:10px 18px;border-radius:4px;
font-size:15px;cursor:pointer;margin:6px 6px 0 0}}
button.alt{{background:#666}}
</style></head><body><div class="box">{content}</div></body></html>"""


@csrf_exempt
@require_http_methods(['GET', 'POST'])
def unsubscribe(request, token):
    """GET: ask the person to confirm. POST: stop the emails.

    The GET makes no change, because some email programs open each link in
    a message to scan it.
    """
    try:
        subscription = get_object_or_404(SdsSubscription.objects.select_related('product'), token=token)
    except ValidationError:
        raise Http404('Unknown link.')
    product_name = escape(subscription.product.name)

    if request.method == 'POST':
        now = timezone.now()
        if request.POST.get('scope') == 'all':
            count = (SdsSubscription.objects
                     .filter(email=subscription.email, unsubscribed_at=None)
                     .update(unsubscribed_at=now))
            message = f'You will get no more SDS update emails ({count} products).'
        else:
            if subscription.unsubscribed_at is None:
                subscription.unsubscribed_at = now
                subscription.save(update_fields=['unsubscribed_at', 'updated_at'])
            message = f'You will get no more SDS update emails for {product_name}.'
        return HttpResponse(PAGE.format(content=f'<h2>Unsubscribed</h2><p>{message}</p>'))

    others = (SdsSubscription.objects
              .filter(email=subscription.email, unsubscribed_at=None)
              .exclude(pk=subscription.pk).count())
    if subscription.unsubscribed_at is not None and not others:
        return HttpResponse(PAGE.format(
            content=f'<h2>Unsubscribed</h2><p>You get no SDS update emails for {product_name}.</p>'))
    all_button = ('<button class="alt" name="scope" value="all">Stop emails for all products</button>'
                  if others else '')
    this_button = ('' if subscription.unsubscribed_at is not None else
                   f'<button name="scope" value="one">Stop emails for {product_name}</button>')
    content = (f'<h2>Stop SDS update emails</h2>'
               f'<p>Email: {escape(subscription.email)}</p>'
               f'<form method="post">{this_button}{all_button}</form>')
    return HttpResponse(PAGE.format(content=content))


# ---------------------------------------------------------------------------
# Staff API for the admin app
# ---------------------------------------------------------------------------

def _serialize(row, other_products):
    document = row.last_sent_document
    return {
        'id': row.pk,
        'product_id': row.product_id,
        'product_name': row.product.name,
        'name': row.name,
        'email': row.email,
        'company': row.company,
        'phone': row.phone,
        'address': row.address,
        'business_type': row.business_type,
        'distributor': row.distributor,
        'active': row.is_active,
        'created_at': _when(row.created_at),
        'unsubscribed_at': _when(row.unsubscribed_at),
        'sent_count': row.sent_count,
        'last_sent_at': _when(row.last_sent_at),
        'last_sent_version': document.version if document else '',
        'other_products': other_products,
    }


def _other_products(rows):
    """For each email, the other products that it has an active subscription for."""
    emails = {row.email for row in rows}
    by_email = {}
    active = (SdsSubscription.objects.filter(email__in=emails, unsubscribed_at=None)
              .select_related('product').order_by('product__name'))
    for other in active:
        by_email.setdefault(other.email, []).append(other)
    return {
        row.pk: [{'id': other.product_id, 'name': other.product.name}
                 for other in by_email.get(row.email, []) if other.pk != row.pk]
        for row in rows
    }


@staff_api
@require_http_methods(['GET'])
def subscription_list(request):
    """GET: one page of SDS subscriptions, newest first.

    Filters: ``product`` (id), ``q`` (search) and ``status``
    (``active`` by default, ``unsubscribed`` or ``all``).
    """
    queryset = SdsSubscription.objects.select_related('product', 'last_sent_document')
    product_id = request.GET.get('product', '')
    if product_id.isdigit():
        queryset = queryset.filter(product_id=int(product_id))
    search = request.GET.get('q', '').strip()
    if search:
        queryset = queryset.filter(search_q(search, SEARCH_FIELDS))
    status = request.GET.get('status', 'active')
    if status == 'active':
        queryset = queryset.filter(unsubscribed_at=None)
    elif status == 'unsubscribed':
        queryset = queryset.exclude(unsubscribed_at=None)

    rows, pager = _page(queryset, request)
    rows = list(rows)
    others = _other_products(rows)
    return ok({'subscriptions': [_serialize(row, others[row.pk]) for row in rows], **pager})


@staff_api
@require_http_methods(['DELETE'])
def subscription_detail(request, subscription_id):
    """DELETE: remove the subscription. The person gets no more emails."""
    subscription = SdsSubscription.objects.filter(pk=subscription_id).first()
    if subscription is None:
        return error('This subscription does not exist.', status=404)
    subscription.delete()
    return ok({'id': subscription_id})
