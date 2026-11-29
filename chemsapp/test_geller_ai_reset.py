"""Tests for "Reset Geller AI" (product_dashboard_views.reset_geller_ai)."""
import datetime
from unittest import mock

import requests
from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from rest_framework.authtoken.models import Token

from competitors.models import CompetitorBrand, CompetitorProduct

from . import product_dashboard_views as views
from .models import GellerAISyncRun, Product

URL = '/product-dashboard/reset-geller-ai/'


def ok_response(data=None):
    response = mock.Mock()
    response.raise_for_status.return_value = None
    response.json.return_value = data or {'ok': True}
    return response


def paths(post):
    """The AI paths that requests.post was called with, without the host."""
    return [c.args[0].split('/', 3)[3] for c in post.call_args_list]


class ResetGellerAiTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user('staff', password='pw', is_staff=True)
        token, _ = Token.objects.get_or_create(user=self.staff)
        self.auth = {'HTTP_AUTHORIZATION': f'Token {token.key}', 'HTTP_ACCEPT': 'application/json'}
        self.geller = Product.objects.create(name='Gleam', brand='Geller', productCode='GL5')
        self.old_competitor = Product.objects.create(name='Blick', brand='Kemsol', productCode='KB5')
        brand = CompetitorBrand.objects.create(name='Kemsol')
        self.competitor = CompetitorProduct.objects.create(brand=brand, name='Blick 5L')

    def start(self, body=None):
        """POST the reset without a real thread. Returns (response, thread mock)."""
        with mock.patch.object(views.threading, 'Thread') as thread:
            response = self.client.post(
                URL, body if body is not None else {'confirm': 'RESET'}, **self.auth)
        return response, thread

    def run_reset(self):
        run = GellerAISyncRun.objects.create(
            started_by=self.staff, kind=GellerAISyncRun.RESET, include_pdfs=True)
        views._run_reset(run.pk, self.staff.pk)
        run.refresh_from_db()
        return run

    def test_needs_the_confirm_word(self):
        response, thread = self.start({})
        self.assertEqual(response.status_code, 400)
        thread.assert_not_called()
        self.assertFalse(GellerAISyncRun.objects.exists())

    def test_needs_staff(self):
        user = User.objects.create_user('rep', password='pw')
        token, _ = Token.objects.get_or_create(user=user)
        response = self.client.post(
            URL, {'confirm': 'RESET'}, HTTP_AUTHORIZATION=f'Token {token.key}',
            HTTP_ACCEPT='application/json')
        self.assertIn(response.status_code, (401, 403))

    def test_starts_a_reset_run(self):
        response, thread = self.start()
        self.assertEqual(response.status_code, 200, response.content)
        run = GellerAISyncRun.objects.get(pk=response.json()['run_id'])
        self.assertEqual(run.kind, GellerAISyncRun.RESET)
        thread.return_value.start.assert_called_once()

    def test_a_second_reset_is_refused_while_one_runs(self):
        busy = GellerAISyncRun.objects.create(kind=GellerAISyncRun.RESET)
        response, thread = self.start()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()['run_id'], str(busy.pk))
        thread.assert_not_called()

    def test_a_stale_run_does_not_block_a_reset(self):
        stale = GellerAISyncRun.objects.create(kind=GellerAISyncRun.RESET)
        GellerAISyncRun.objects.filter(pk=stale.pk).update(
            updated_at=timezone.now() - datetime.timedelta(minutes=11))
        response, _ = self.start()
        self.assertEqual(response.status_code, 200)

    @mock.patch('requests.post', return_value=ok_response())
    def test_phases_run_in_sequence(self, post):
        run = self.run_reset()
        self.assertEqual(paths(post), [
            'ingest/reset',
            'ingest/knowledge',
            f'ingest/product/{self.geller.pk}',
            f'ingest/competitor/{self.competitor.pk}',
        ])
        self.assertEqual(post.call_args_list[0].kwargs['json'], {'confirm': 'RESET'})
        self.assertTrue(post.call_args_list[2].kwargs['json']['include_pdfs'])
        self.assertEqual((run.phase, run.done), ('done', True))
        self.assertEqual((run.total, run.processed, run.succeeded, run.failed), (2, 2, 2, 0))

    @mock.patch('requests.post', side_effect=requests.ConnectionError('down'))
    def test_a_reset_failure_stops_the_run(self, post):
        run = self.run_reset()
        self.assertEqual(paths(post), ['ingest/reset'])
        self.assertEqual((run.phase, run.done, run.processed), ('failed', True, 0))
        self.assertIn('reset', run.errors[0])

    @mock.patch('requests.post')
    def test_ai_ok_false_stops_the_run(self, post):
        post.return_value = ok_response({'ok': False, 'error': 'no staff'})
        run = self.run_reset()
        self.assertEqual(run.phase, 'failed')
        self.assertIn('no staff', run.errors[0])

    @mock.patch('requests.post')
    def test_one_product_failure_does_not_stop_the_run(self, post):
        def answer(url, **kwargs):
            if '/ingest/product/' in url:
                raise requests.Timeout('slow')
            return ok_response()
        post.side_effect = answer
        run = self.run_reset()
        self.assertEqual((run.phase, run.succeeded, run.failed), ('done', 1, 1))
        self.assertIn(f'product {self.geller.pk}', run.errors[0])

    def test_status_returns_kind_and_phase(self):
        run = GellerAISyncRun.objects.create(kind=GellerAISyncRun.RESET, phase='knowledge')
        response = self.client.get(
            f'/product-dashboard/sync-all-geller-ai/{run.pk}/status/', **self.auth)
        data = response.json()
        self.assertEqual((data['kind'], data['phase']), ('reset', 'knowledge'))

    @mock.patch('requests.post', return_value=ok_response())
    def test_sync_all_sends_only_geller_products(self, post):
        run = GellerAISyncRun.objects.create(started_by=self.staff)
        views._run_bulk_sync(run.pk, self.staff.pk)
        self.assertEqual(paths(post), [f'ingest/product/{self.geller.pk}'])
