import os

from django.db import IntegrityError
from django.test import SimpleTestCase, TestCase

from chemsapp.models import Product

from .importer.build_manifest import Matcher
from .importer.naming import kind_for, norm, parse_file_name, strip_size
from .models import CompetitorBrand, CompetitorDocument, CompetitorProduct


class CompetitorModelTests(TestCase):
    def setUp(self):
        self.brand = CompetitorBrand.objects.create(name='Ecolab')

    def test_brand_slug_is_made_from_name(self):
        self.assertEqual(self.brand.slug, 'ecolab')
        self.assertEqual(str(self.brand), 'Ecolab')

    def test_product_slug_uses_brand_and_name(self):
        product = CompetitorProduct.objects.create(brand=self.brand, name='Greaselift RTU')
        self.assertEqual(product.slug, 'ecolab-greaselift-rtu')
        self.assertEqual(str(product), '(Ecolab) Greaselift RTU')

    def test_product_slug_gets_a_number_when_taken(self):
        CompetitorProduct.objects.create(brand=self.brand, name='Greaselift RTU')
        other = CompetitorProduct.objects.create(brand=self.brand, name='Greaselift  RTU')
        self.assertEqual(other.slug, 'ecolab-greaselift-rtu-2')

    def test_brand_and_name_are_unique_together(self):
        CompetitorProduct.objects.create(brand=self.brand, name='Greaselift RTU')
        with self.assertRaises(IntegrityError):
            CompetitorProduct.objects.create(brand=self.brand, name='Greaselift RTU')

    def test_document_str(self):
        product = CompetitorProduct.objects.create(brand=self.brand, name='Greaselift RTU')
        doc = CompetitorDocument.objects.create(
            product=product, kind=CompetitorDocument.SDS,
            file='competitors/docs/x.pdf', file_name='x.pdf', version='2')
        self.assertEqual(str(doc), '(Ecolab) Greaselift RTU SDS v2')


class NamingTests(SimpleTestCase):
    def test_dated_sds(self):
        p = parse_file_name('Ecochem - SDS - Sodium Bicarbonate - 2023-11-20.pdf')
        self.assertEqual((p['brand'], p['kind_token'], p['product'], p['date']),
                         ('Ecochem', 'SDS', 'Sodium Bicarbonate', '2023-11-20'))

    def test_version_and_month_date(self):
        p = parse_file_name('Kemsol - SDS - Spray N Wipe - V4 - 2025-01.pdf')
        self.assertEqual((p['product'], p['version'], p['date']),
                         ('Spray N Wipe', 'V4', '2025-01'))

    def test_undated_image_without_kind(self):
        p = parse_file_name('Tork - Hand Cleaning Wet Wipes.jpg')
        self.assertEqual((p['brand'], p['kind_token'], p['product'], p['date']),
                         ('Tork', '', 'Hand Cleaning Wet Wipes', ''))

    def test_product_with_separator(self):
        p = parse_file_name(
            'Ecochem - PI - Force - Chlorinated Alkaline Foam Cleaner - 2026-11-23.pdf')
        self.assertEqual(p['product'], 'Force - Chlorinated Alkaline Foam Cleaner')

    def test_undated_token(self):
        p = parse_file_name('Ecolab - SDS - Arilon Insecticide - undated.pdf')
        self.assertEqual((p['product'], p['date']), ('Arilon Insecticide', 'undated'))

    def test_other_brands_without_brand(self):
        p = parse_file_name('Moss Kill - 2024-09.pdf', 'Other Brands')
        self.assertEqual((p['brand'], p['product']), ('', 'Moss Kill'))

    def test_norm_folds_accents(self):
        self.assertEqual(norm('Crème Cleaner'), norm('Creme cleaner'))

    def test_strip_size(self):
        self.assertEqual(strip_size('Floor Cleaner 5L'), 'Floor Cleaner')
        self.assertEqual(strip_size('Hand Soap 500 ml'), 'Hand Soap')
        self.assertEqual(strip_size('5L Oven and Grill Cleaner'), 'Oven and Grill Cleaner')
        self.assertEqual(strip_size('Bleach 4.2%'), 'Bleach 4.2%')

    def test_kind_for(self):
        self.assertEqual(kind_for('SDS', 'a.pdf'), 'sds')
        self.assertEqual(kind_for('Info Sheets', 'a.pdf'), 'pi')
        self.assertEqual(kind_for('Images', 'a.webp'), 'image')
        self.assertIsNone(kind_for('Images', 'a.pdf'))
        self.assertIsNone(kind_for('Other', 'a.pdf'))


class MatcherTests(SimpleTestCase):
    def setUp(self):
        self.matcher = Matcher([
            {'brand': 'Ecolab', 'name': 'Oven Cleaner 5L', 'base_name': 'Oven Cleaner'},
            {'brand': 'Ecolab', 'name': 'Glass Cleaner', 'base_name': 'Glass Cleaner'},
            {'brand': 'Diversey', 'name': 'Glass Cleaner', 'base_name': 'Glass Cleaner'},
            {'brand': 'Moss Co', 'name': 'Moss Kill', 'base_name': 'Moss Kill'},
        ])

    def test_exact_before_base(self):
        self.assertEqual(self.matcher.find(['Ecolab'], 'Oven Cleaner 5L'), (0, 'exact'))

    def test_size_stripped_name(self):
        self.assertEqual(self.matcher.find(['Ecolab'], 'Oven Cleaner 20L')[0], 0)

    def test_brand_decides(self):
        self.assertEqual(self.matcher.find(['Diversey'], 'Glass Cleaner'), (2, 'exact'))

    def test_name_only_when_unique(self):
        self.assertEqual(self.matcher.find([''], 'Moss Kill'), (3, 'name_only'))
        self.assertEqual(self.matcher.find(['Other'], 'Glass Cleaner'), (None, None))


class ImportApiTests(TestCase):
    """The staff import API that competitors/importer/upload.py calls."""

    def setUp(self):
        import json
        from django.contrib.auth.models import User
        from rest_framework.authtoken.models import Token

        self.json = json
        self.staff = User.objects.create_user('staff', password='pw', is_staff=True)
        token, _ = Token.objects.get_or_create(user=self.staff)
        self.auth = {'HTTP_AUTHORIZATION': f'Token {token.key}'}
        self.geller = Product.objects.create(name='Fresh Caress Air Freshener', brand='Geller')
        self.entry = {
            'brand': 'Advance Clean',
            'name': 'Advance Odour Out',
            'base_name': 'Advance Odour Out',
            'status': 'active',
            'ladder_rank': None,
            'source_row': 21,
            'geller_match_text': 'fresh caress air-freshener',
            'geller_step_up_text': 'Not a Geller product',
            'brand_fields': {'segment': 'Cleaning Chemicals', 'positioning': 'Performance Branded'},
            'sds': {'path': 'x/SDS/a.pdf', 'file_name': 'a.pdf', 'version': '2', 'date': '2022-09-29'},
            'pi': [{'path': 'x/PI/b.pdf', 'file_name': 'b.pdf', 'version': '', 'date': ''}],
            'image': 'x/Images/c.jpg',
        }

    def _files(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        return {
            'sds': SimpleUploadedFile('a.pdf', b'%PDF sds', content_type='application/pdf'),
            'pi_0': SimpleUploadedFile('b.pdf', b'%PDF pi', content_type='application/pdf'),
            'image': SimpleUploadedFile('c.jpg', b'not really a jpeg', content_type='image/jpeg'),
        }

    def _post(self, entry=None, files=None, **extra):
        body = {'data': self.json.dumps(entry or self.entry)}
        body.update(files or {})
        return self.client.post('/competitors/api/import/', body, **{**self.auth, **extra})

    def test_refuses_anonymous(self):
        response = self.client.post(
            '/competitors/api/import/', {'data': '{}'}, HTTP_ACCEPT='application/json')
        self.assertEqual(response.status_code, 401)

    def test_refuses_bad_data(self):
        response = self.client.post('/competitors/api/import/', {'data': 'nope'}, **self.auth)
        self.assertEqual(response.status_code, 400)

    def test_import_creates_rows_and_files(self):
        response = self._post(files=self._files())
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertTrue(body['created'])
        self.assertEqual(body['files'], {'image': 'written', 'sds': 'written', 'pi_0': 'written'})
        product = CompetitorProduct.objects.get(id=body['id'])
        self.assertEqual(product.brand.segment, 'Cleaning Chemicals')
        self.assertEqual(product.geller_match, self.geller)
        self.assertIsNone(product.geller_step_up)
        self.assertEqual(product.image_file_name, 'c.jpg')
        sds = product.documents.get(kind=CompetitorDocument.SDS)
        self.assertEqual(sds.version, '2')
        self.assertEqual(str(sds.issued_on), '2022-09-29')
        self.assertEqual(product.documents.filter(kind=CompetitorDocument.PI).count(), 1)

    def test_second_run_skips_files(self):
        self._post(files=self._files())
        entry = dict(self.entry, description='New text')
        body = self._post(entry=entry, files=self._files()).json()
        self.assertFalse(body['created'])
        self.assertEqual(body['files'], {'image': 'skipped', 'sds': 'skipped', 'pi_0': 'skipped'})
        product = CompetitorProduct.objects.get()
        self.assertEqual(product.description, 'New text')
        self.assertEqual(CompetitorDocument.objects.count(), 2)

    def test_metadata_only_post_reports_missing_files(self):
        body = self._post().json()
        self.assertEqual(body['files'], {'image': 'missing', 'sds': 'missing', 'pi_0': 'missing'})
        self.assertEqual(CompetitorDocument.objects.count(), 0)

    def test_status_lists_files_by_product(self):
        self._post(files=self._files())
        response = self.client.get('/competitors/api/import/status/', **self.auth)
        body = response.json()
        self.assertEqual(body['counts'], {
            'brands': 1, 'products': 1, 'sds': 1, 'pi': 1, 'images': 1})
        self.assertIn('Advance Clean|Advance Odour Out|a.pdf', body['documents'])
        self.assertEqual(body['images'], ['Advance Clean|Advance Odour Out|c.jpg'])


class UploadScriptTests(SimpleTestCase):
    """The upload script, with a mocked ``requests.Session``."""

    entry = {
        'brand': 'Acme', 'name': 'Acme Foam',
        'image': 'Acme/Images/Acme - Acme Foam.jpg',
        'sds': {'path': 'Acme/SDS/a.pdf', 'file_name': 'a.pdf'},
        'pi': [{'path': 'Acme/PI/p0.pdf', 'file_name': 'p0.pdf'},
               {'path': 'Acme/PI/p1.pdf', 'file_name': 'p1.pdf'}],
    }

    def response(self, code, body=None):
        from unittest import mock
        r = mock.Mock(status_code=code)
        r.json.return_value = body or {}
        return r

    def test_status_key_matches_the_view(self):
        from competitors import views
        from competitors.importer import upload
        self.assertEqual(upload.status_key('A', 'B', 'c.pdf'), views.status_key('A', 'B', 'c.pdf'))

    def test_files_to_send_skips_files_on_server(self):
        from competitors.importer.upload import files_to_send
        self.assertEqual([f for f, _ in files_to_send(self.entry, set())],
                         ['image', 'sds', 'pi_0', 'pi_1'])
        on_server = {'Acme|Acme Foam|Acme - Acme Foam.jpg', 'Acme|Acme Foam|p0.pdf'}
        self.assertEqual(files_to_send(self.entry, on_server),
                         [('sds', 'Acme/SDS/a.pdf'), ('pi_1', 'Acme/PI/p1.pdf')])

    def test_files_to_send_key_uses_the_product(self):
        from competitors.importer.upload import files_to_send
        # The same file on another product does not count.
        on_server = {'Acme|Other|a.pdf'}
        self.assertIn(('sds', 'Acme/SDS/a.pdf'), files_to_send(self.entry, on_server))

    def test_retry_on_5xx_then_success(self):
        from unittest import mock
        from competitors.importer.upload import request_with_retry
        session = mock.Mock()
        session.request.side_effect = [self.response(502), self.response(200)]
        r = request_with_retry(session, 'GET', 'http://x/', wait=0)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(session.request.call_count, 2)

    def test_retry_gives_up_after_three(self):
        from unittest import mock
        import requests
        from competitors.importer.upload import request_with_retry
        session = mock.Mock()
        session.request.side_effect = requests.ConnectionError('down')
        with self.assertRaises(RuntimeError):
            request_with_retry(session, 'GET', 'http://x/', wait=0)
        self.assertEqual(session.request.call_count, 3)

    def test_no_retry_on_4xx(self):
        from unittest import mock
        from competitors.importer.upload import request_with_retry
        session = mock.Mock()
        session.request.return_value = self.response(400)
        self.assertEqual(request_with_retry(session, 'GET', 'http://x/', wait=0).status_code, 400)
        self.assertEqual(session.request.call_count, 1)

    def test_upload_entry_sends_data_and_only_new_files(self):
        import json
        import tempfile
        from pathlib import Path
        from unittest import mock
        from competitors.importer.upload import upload_entry
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp)
            for rel in ['Acme/SDS/a.pdf', 'Acme/PI/p1.pdf']:
                (source / rel).parent.mkdir(parents=True, exist_ok=True)
                (source / rel).write_bytes(b'x')
            sent_files = {}

            def fake_request(method, url, **kwargs):
                sent_files.update({k: v[0] for k, v in kwargs['files'].items()})
                self.assertEqual(json.loads(kwargs['data']['data'])['name'], 'Acme Foam')
                return self.response(200, {'ok': True, 'files': {}})

            session = mock.Mock()
            session.request.side_effect = fake_request
            on_server = {'Acme|Acme Foam|Acme - Acme Foam.jpg', 'Acme|Acme Foam|p0.pdf'}
            code, _, sent = upload_entry(session, 'http://x', source, self.entry, on_server)
        self.assertEqual(code, 200)
        self.assertEqual(sent, ['sds', 'pi_1'])
        self.assertEqual(sent_files, {'sds': 'a.pdf', 'pi_1': 'p1.pdf'})

    def test_select_entries(self):
        from competitors.importer.upload import select_entries
        rows = [{'brand': 'A'}, {'brand': 'b'}, {'brand': 'B'}]
        self.assertEqual(len(select_entries(rows, brand='B')), 2)
        self.assertEqual(len(select_entries(rows, limit=1)), 1)


class StaffApiTests(TestCase):
    """The staff API of the admin app competitor screen."""

    def setUp(self):
        from django.contrib.auth.models import User
        from django.core.files.uploadedfile import SimpleUploadedFile
        from rest_framework.authtoken.models import Token

        self.upload = SimpleUploadedFile
        staff = User.objects.create_user('staff', password='pw', is_staff=True)
        token, _ = Token.objects.get_or_create(user=staff)
        self.auth = {'HTTP_AUTHORIZATION': f'Token {token.key}', 'HTTP_ACCEPT': 'application/json'}
        self.geller = Product.objects.create(name='Fresh Caress', brand='Geller')
        self.brand = CompetitorBrand.objects.create(name='Acme', segment='Cleaning')
        self.other = CompetitorBrand.objects.create(name='Zeta')
        self.matched = CompetitorProduct.objects.create(
            brand=self.brand, name='Acme Foam', tier2_type='Degreaser',
            geller_match=self.geller, geller_match_text='Fresh Caress')
        self.unresolved = CompetitorProduct.objects.create(
            brand=self.brand, name='Acme Gel', geller_match_text='Nothing Like It')
        self.none = CompetitorProduct.objects.create(
            brand=self.other, name='Zeta Wash', status=CompetitorProduct.OUTSIDE_CORE)
        self.sds = CompetitorDocument.objects.create(
            product=self.matched, kind='sds', file_name='foam.pdf',
            file=self.upload('foam.pdf', b'%PDF-1'))

    def get(self, url, **params):
        response = self.client.get(url, params, **self.auth)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()['data']

    def names(self, **params):
        return [p['name'] for p in self.get('/competitors/api/products/', **params)['products']]

    def test_needs_staff(self):
        response = self.client.get('/competitors/api/products/', HTTP_ACCEPT='application/json')
        self.assertEqual(response.status_code, 401)

    def test_list_filters(self):
        self.assertEqual(self.names(), ['Acme Foam', 'Acme Gel', 'Zeta Wash'])
        self.assertEqual(self.names(q='gel'), ['Acme Gel'])
        self.assertEqual(self.names(brand=self.other.pk), ['Zeta Wash'])
        self.assertEqual(self.names(status='outside_core'), ['Zeta Wash'])
        self.assertEqual(self.names(type='Degreaser'), ['Acme Foam'])
        self.assertEqual(self.names(sds='1'), ['Acme Foam'])
        self.assertEqual(self.names(sds='0'), ['Acme Gel', 'Zeta Wash'])
        self.assertEqual(self.names(image='0'), ['Acme Foam', 'Acme Gel', 'Zeta Wash'])
        self.assertEqual(self.names(match='matched'), ['Acme Foam'])
        self.assertEqual(self.names(match='unresolved'), ['Acme Gel'])
        self.assertEqual(self.names(match='none'), ['Zeta Wash'])

    def test_list_row_and_pager(self):
        body = self.get('/competitors/api/products/')
        self.assertEqual((body['total'], body['page'], body['has_more']), (3, 1, False))
        row = body['products'][0]
        self.assertEqual(row['brand'], {'id': self.brand.pk, 'name': 'Acme'})
        self.assertEqual((row['sds_count'], row['pi_count']), (1, 0))
        self.assertEqual(row['geller_match'], {'id': self.geller.pk, 'name': 'Fresh Caress'})

    def test_detail_has_documents_with_urls(self):
        body = self.get(f'/competitors/api/products/{self.matched.pk}/')
        self.assertEqual(body['brand']['name'], 'Acme')
        doc = body['documents'][0]
        self.assertEqual((doc['kind'], doc['file_name'], doc['size']), ('sds', 'foam.pdf', 6))
        self.assertTrue(doc['url'].startswith('http://testserver/media/competitors/docs/'))

    def test_patch_changes_only_sent_fields(self):
        response = self.client.patch(
            f'/competitors/api/products/{self.matched.pk}/',
            data='{"description": "New text", "geller_match": null}',
            content_type='application/json', **self.auth)
        self.assertEqual(response.status_code, 200, response.content)
        self.matched.refresh_from_db()
        self.assertEqual(self.matched.description, 'New text')
        self.assertIsNone(self.matched.geller_match)
        self.assertEqual(self.matched.tier2_type, 'Degreaser')
        self.assertEqual(self.matched.geller_match_text, 'Fresh Caress')

    def test_patch_refuses_a_bad_value(self):
        response = self.client.patch(
            f'/competitors/api/products/{self.matched.pk}/', data='{"status": "nope"}',
            content_type='application/json', **self.auth)
        self.assertEqual(response.status_code, 400)
        self.assertIn('status', response.json()['errors'])

    def test_image_upload_then_clear(self):
        url = f'/competitors/api/products/{self.matched.pk}/'
        png = (b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06'
               b'\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00'
               b'\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82')
        response = self.client.post(url, {'image': self.upload('a.png', png, 'image/png')}, **self.auth)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIsNotNone(response.json()['data']['image_url'])
        self.matched.refresh_from_db()
        self.assertEqual(self.matched.image_file_name, os.path.basename(self.matched.image.name))
        self.assertEqual(self.matched.tier2_type, 'Degreaser')
        response = self.client.post(url, {'image-clear': 'on'}, **self.auth)
        self.assertIsNone(response.json()['data']['image_url'])
        self.matched.refresh_from_db()
        self.assertEqual(self.matched.image_file_name, '')

    def test_create_product(self):
        response = self.client.post('/competitors/api/products/', {
            'brand': self.other.pk, 'name': 'Zeta Shine', 'status': 'active'}, **self.auth)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(CompetitorProduct.objects.filter(name='Zeta Shine', brand=self.other).exists())

    def test_delete_product_removes_files(self):
        storage, name = self.sds.file.storage, self.sds.file.name
        response = self.client.delete(f'/competitors/api/products/{self.matched.pk}/', **self.auth)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(CompetitorProduct.objects.filter(pk=self.matched.pk).exists())
        self.assertFalse(storage.exists(name))

    def test_add_document_makes_the_old_sds_not_latest(self):
        response = self.client.post(
            f'/competitors/api/products/{self.matched.pk}/documents/',
            {'kind': 'sds', 'file': self.upload('new.pdf', b'%PDF-2'), 'version': '3',
             'issued_on': '2026-01-02'}, **self.auth)
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()['data']
        self.assertEqual((body['file_name'], body['version'], body['is_latest']), ('new.pdf', '3', True))
        self.sds.refresh_from_db()
        self.assertFalse(self.sds.is_latest)

    def test_add_document_refuses_a_duplicate_name(self):
        response = self.client.post(
            f'/competitors/api/products/{self.matched.pk}/documents/',
            {'kind': 'pi', 'file': self.upload('foam.pdf', b'x')}, **self.auth)
        self.assertEqual(response.status_code, 400)

    def test_document_patch_replace_and_delete(self):
        url = f'/competitors/api/documents/{self.sds.pk}/'
        response = self.client.patch(url, data='{"version": "9"}',
                                     content_type='application/json', **self.auth)
        self.assertEqual(response.json()['data']['version'], '9')
        self.assertEqual(response.json()['data']['kind'], 'sds')
        old = self.sds.file.name
        response = self.client.post(url, {'file': self.upload('other.pdf', b'%PDF-3')}, **self.auth)
        self.assertEqual(response.json()['data']['file_name'], 'other.pdf')
        self.assertFalse(self.sds.file.storage.exists(old))
        response = self.client.delete(url, **self.auth)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(CompetitorDocument.objects.filter(pk=self.sds.pk).exists())

    def test_download_uses_the_original_name(self):
        response = self.client.get(f'/competitors/api/documents/{self.sds.pk}/download/', **self.auth)
        self.assertEqual(response.status_code, 200)
        self.assertIn('foam.pdf', response['Content-Disposition'])
        self.assertEqual(b''.join(response.streaming_content), b'%PDF-1')

    def test_options_and_brand_patch(self):
        body = self.get('/competitors/api/options/')
        self.assertEqual([(b['name'], b['product_count']) for b in body['brands']],
                         [('Acme', 2), ('Zeta', 1)])
        self.assertEqual(body['types'], ['Degreaser'])
        response = self.client.patch(f'/competitors/api/brands/{self.brand.pk}/',
                                     data='{"website": "https://acme.example"}',
                                     content_type='application/json', **self.auth)
        self.assertEqual(response.status_code, 200, response.content)
        self.brand.refresh_from_db()
        self.assertEqual((self.brand.website, self.brand.segment), ('https://acme.example', 'Cleaning'))
