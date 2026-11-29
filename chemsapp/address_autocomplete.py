"""Address suggestions for the website forms, from Google Places.

The website does not call Google. It calls this view, and this view calls
the Places API (New) with ``settings.GOOGLE_API_KEY``. The key stays on the
server, and the call has no browser referer.

Each IP address can make ``RATE_LIMIT`` calls a minute, so that other sites
cannot use the view to spend the Google quota.
"""
import logging
import re

import requests
from django.conf import settings
from django.core.cache import cache
from django.http import JsonResponse
from django.views.decorators.http import require_GET

logger = logging.getLogger(__name__)

PLACES_URL = 'https://places.googleapis.com/v1/places:autocomplete'
MIN_LENGTH = 3
MAX_LENGTH = 200
RATE_LIMIT = 60
TIMEOUT_SECONDS = 5
# Google accepts a session token of URL-safe characters, 36 or fewer.
TOKEN_PATTERN = re.compile(r'^[A-Za-z0-9_-]{1,36}$')


def _client_ip(request):
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if forwarded:
        return forwarded.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR', '')


def _over_limit(request):
    """Count this call. True if the IP made too many calls this minute."""
    key = f'address-autocomplete:{_client_ip(request)}'
    if cache.add(key, 1, timeout=60):
        return False
    try:
        return cache.incr(key) > RATE_LIMIT
    except ValueError:  # The entry expired between add and incr.
        cache.add(key, 1, timeout=60)
        return False


@require_GET
def address_autocomplete(request):
    """GET ``?q=<text>&session=<token>``: up to 5 New Zealand addresses.

    The answer is ``{"suggestions": ["1 Queen Street, Auckland ...", ...]}``.
    Text shorter than 3 characters gets an empty list and no Google call.
    """
    text = request.GET.get('q', '').strip()[:MAX_LENGTH]
    if len(text) < MIN_LENGTH:
        return JsonResponse({'suggestions': []})
    if not getattr(settings, 'GOOGLE_API_KEY', ''):
        return JsonResponse({'suggestions': [], 'detail': 'Address search is not set up.'}, status=503)
    if _over_limit(request):
        return JsonResponse({'suggestions': [], 'detail': 'Too many requests.'}, status=429)

    body = {'input': text, 'includedRegionCodes': ['nz']}
    session = request.GET.get('session', '')
    if TOKEN_PATTERN.match(session):
        body['sessionToken'] = session
    try:
        response = requests.post(
            PLACES_URL, json=body, timeout=TIMEOUT_SECONDS,
            headers={'X-Goog-Api-Key': settings.GOOGLE_API_KEY,
                     'X-Goog-FieldMask': 'suggestions.placePrediction.text.text'})
        data = response.json()
    except (requests.RequestException, ValueError) as exc:
        logger.error('Places autocomplete failed: %s', exc)
        return JsonResponse({'suggestions': []}, status=502)
    if response.status_code != 200:
        logger.error('Places autocomplete returned %s: %s', response.status_code,
                     str(data.get('error', data))[:500])
        return JsonResponse({'suggestions': []}, status=502)

    suggestions = []
    for item in data.get('suggestions', []):
        prediction = item.get('placePrediction') or {}
        value = (prediction.get('text') or {}).get('text')
        if value:
            suggestions.append(value)
    return JsonResponse({'suggestions': suggestions[:5]})
