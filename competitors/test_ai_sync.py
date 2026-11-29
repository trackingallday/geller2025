"""Tests for the Geller AI sync of competitor products (competitors/ai_sync.py)."""
import base64
from unittest import mock

import requests
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from rest_framework.authtoken.models import Token

from chemsapp.models import Product

from .ai_sync import DETAIL_FIELDS, competitor_detail, competitor_documents
from .models import CompetitorBrand, CompetitorDocument, CompetitorProduct


def ai_response(data=None):
    response = mock.Mock()
    response.raise_for_status.return_value = None
    response.json.return_value = data or {'ok': True, 'chunks_written': 3, 'warnings': []}
    return response


class CompetitorAiSyncTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user('staff', password='pw', is_staff=True)
        token, _ = Token.objects.get_or_create(user=self.staff)
        self.auth = {'HTTP_AUTHORIZATION': f'Token {token.key}', 'HTTP_ACCEPT': 'application/json'}
        self.geller = Product.objects.create(
            name='Gleam Glass Cleaner', brand='Geller', productCode='GL5')
        self.step_up = Product.objects.create(
            name='OneDose SC6', brand='Geller', productCode='SC6')
        brand = CompetitorBrand.objects.create(name='Kemsol')
        self.product = CompetitorProduct.objects.create(
            brand=brand, name='Blick 5L', tier2_type='Glass Cleaner',
            status=CompetitorProduct.OUTSIDE_CORE,
            geller_match=self.geller, geller_step_up=self.step_up,
            geller_match_text='Gleam', match_reason='Same use')
        self.sds = CompetitorDocument.objects.create(
            product=self.product, kind='sds', file_name='blick-sds.pdf',
            file=SimpleUploadedFile('blick-sds.pdf', b'%PDF-sds'))
        self.old_pi = CompetitorDocument.objects.create(
            product=self.product, kind='pi', file_name='blick-old.pdf', is_latest=False,
            file=SimpleUploadedFile('blick-old.pdf', b'%PDF-old'))

    def url(self, pk=None):
        return f'/competitors/api/products/{pk or self.product.pk}/sync-geller-ai/'

    def test_detail_has_only_allowlisted_fields(self):
        detail = competitor_detail(self.product)
        allowed = set(DETAIL_FIELDS) | {'id', 'brand', 'geller_match', 'geller_step_up'}
        self.assertEqual(set(detail), allowed)
        self.assertEqual(detail['brand'], 'Kemsol')
        self.assertEqual(detail['status'], 'Outside Geller core market')
        self.assertEqual(detail['geller_match'], {'name': 'Gleam Glass Cleaner', 'productCode': 'GL5'})
        self.assertEqual(detail['geller_step_up'], {'name': 'OneDose SC6', 'productCode': 'SC6'})

    def test_detail_without_a_match(self):
        self.product.geller_match = None
        self.product.geller_step_up = None
        detail = competitor_detail(self.product)
        self.assertIsNone(detail['geller_match'])
        self.assertEqual(detail['geller_match_text'], 'Gleam')

    def test_documents_are_the_latest_only(self):
        documents, warnings = competitor_documents(self.product)
        self.assertEqual(warnings, [])
        self.assertEqual([d['file_name'] for d in documents], ['blick-sds.pdf'])
        self.assertEqual(base64.b64decode(documents[0]['b64']), b'%PDF-sds')

    def test_a_missing_file_gives_a_warning(self):
        self.sds.file.storage.delete(self.sds.file.name)
        documents, warnings = competitor_documents(self.product)
        self.assertEqual(documents, [])
        self.assertIn('blick-sds.pdf', warnings[0])

    @mock.patch('competitors.ai_sync.requests.post', return_value=ai_response())
    def test_endpoint_sends_detail_and_documents(self, post):
        response = self.client.post(self.url(), **self.auth)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()['data']['chunks_written'], 3)
        url = post.call_args.args[0]
        payload = post.call_args.kwargs['json']
        self.assertTrue(url.endswith(f'/ingest/competitor/{self.product.pk}'))
        self.assertTrue(payload['include_pdfs'])
        self.assertEqual(len(payload['documents']), 1)
        self.assertEqual(payload['detail']['id'], self.product.pk)

    @mock.patch('competitors.ai_sync.requests.post', return_value=ai_response())
    def test_endpoint_without_pdfs(self, post):
        self.client.post(self.url(), {'include_pdfs': 'false'}, **self.auth)
        payload = post.call_args.kwargs['json']
        self.assertFalse(payload['include_pdfs'])
        self.assertNotIn('documents', payload)

    @mock.patch('competitors.ai_sync.requests.post', side_effect=requests.Timeout())
    def test_endpoint_timeout(self, _post):
        response = self.client.post(self.url(), **self.auth)
        self.assertEqual(response.status_code, 504)
        self.assertFalse(response.json()['ok'])

    @mock.patch('competitors.ai_sync.requests.post', side_effect=requests.ConnectionError())
    def test_endpoint_ai_down(self, _post):
        response = self.client.post(self.url(), **self.auth)
        self.assertEqual(response.status_code, 502)

    @mock.patch('competitors.ai_sync.requests.post')
    def test_endpoint_ai_refuses(self, post):
        refused = mock.Mock(status_code=401)
        post.return_value.raise_for_status.side_effect = requests.HTTPError(response=refused)
        response = self.client.post(self.url(), **self.auth)
        self.assertEqual(response.status_code, 502)
        self.assertIn('HTTP 401', response.json()['detail'])

    def test_endpoint_needs_staff(self):
        user = User.objects.create_user('rep', password='pw')
        token, _ = Token.objects.get_or_create(user=user)
        response = self.client.post(
            self.url(), HTTP_AUTHORIZATION=f'Token {token.key}', HTTP_ACCEPT='application/json')
        self.assertIn(response.status_code, (401, 403))

    def test_endpoint_unknown_product(self):
        response = self.client.post(self.url(pk=999999), **self.auth)
        self.assertEqual(response.status_code, 404)
