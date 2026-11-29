import io
import json
import shutil
import tempfile
import zipfile

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from rest_framework.authtoken.models import Token

from chemsapp.models import Product, ProductDocument

from . import move_products as mover
from .models import CompetitorBrand, CompetitorDocument, CompetitorProduct

MEDIA = tempfile.mkdtemp()


@override_settings(MEDIA_ROOT=MEDIA)
class MoveProductsTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        self.geller = Product.objects.create(name='Multisan', brand='Geller', productCode='MULTISAN05')
        self.kept = Product.objects.create(name='Detergent Hand Pump', brand='Equipment', productCode='HP30')
        self.test_row = Product.objects.create(name='NEW PRODUCSK', brand='asfasfd', productCode='asdfasf')
        self.strips = Product.objects.create(
            name='Hydrion Quat Test Strips', brand='HYDRION', productCode='HYDRIONQUAT', public=True)
        # Kemsol Cumulus exists in the competitor data: a merge.
        self.kemsol = CompetitorBrand.objects.create(name='Kemsol')
        self.existing = CompetitorProduct.objects.create(
            brand=self.kemsol, name='Cumulus', format='Liquid')
        CompetitorDocument.objects.create(
            product=self.existing, kind=CompetitorDocument.SDS, file_name='old-sds.pdf',
            file=SimpleUploadedFile('old-sds.pdf', b'%PDF-old'), is_latest=True)
        self.cumulus = Product.objects.create(
            name='Cumulus ', brand='Kemsol', productCode='KCUM5', description='Foam cleaner',
            properties='Foam', amountDesc='1:20',
            primaryImageLink=SimpleUploadedFile('cumulus.jpg', b'not-really-a-jpg'))
        ProductDocument.objects.create(
            product=self.cumulus, kind=ProductDocument.SDS,
            file=SimpleUploadedFile('cumulus-sds.pdf', b'%PDF-new'))
        # Caskade has no competitor brand yet: a new product and brand.
        self.hypofoam = Product.objects.create(
            name='Hypofoam Plus', brand='Caskade', productCode='C123', directions='Spray on.',
            infoSheet=SimpleUploadedFile('hypofoam-pi.pdf', b'%PDF-pi'))
        other = CompetitorBrand.objects.create(name='Advance Clean')
        self.linked = CompetitorProduct.objects.create(
            brand=other, name='Chlorfoam HD', geller_match=self.hypofoam)

    def test_plan_changes_nothing(self):
        plan = mover.plan()
        self.assertEqual(plan['move'], 2)
        self.assertEqual([r['name'] for r in plan['public_kept']], ['Hydrion Quat Test Strips'])
        self.assertEqual((plan['merge'], plan['new']), (1, 1))
        self.assertEqual(plan['new_brands'], ['Caskade'])
        self.assertEqual(plan['geller_match_links_cleared'], 1)
        self.assertEqual([r['name'] for r in plan['delete_test_rows']], ['NEW PRODUCSK'])
        self.assertEqual(Product.objects.count(), 6)

    def test_backup_has_rows_and_files(self):
        buffer = io.BytesIO()
        summary = mover.build_backup(buffer)
        self.assertEqual(summary['products'], 3)  # 2 moved + 1 test row
        with zipfile.ZipFile(buffer) as zf:
            names = zf.namelist()
            rows = json.loads(zf.read('products.json'))
            links = json.loads(zf.read('competitor_links.json'))
        self.assertEqual({r['fields']['name'] for r in rows}, {'Cumulus ', 'Hypofoam Plus', 'NEW PRODUCSK'})
        self.assertTrue(any('cumulus-sds' in n for n in names))
        self.assertTrue(any('hypofoam-pi' in n for n in names))
        self.assertEqual(links[0]['name'], 'Chlorfoam HD')

    def test_apply_merges_creates_and_deletes(self):
        report = mover.apply_move()
        self.assertEqual((report['merged'], report['created']), (1, 1))
        self.assertEqual(report['brands_created'], ['Caskade'])
        self.assertEqual(report['products_deleted'], 2)
        self.assertEqual(report['test_rows_deleted'], 1)
        self.assertEqual(set(Product.objects.values_list('brand', flat=True)), {'Geller', 'Equipment', 'HYDRION'})

        self.existing.refresh_from_db()
        self.assertEqual(self.existing.format, 'Liquid')  # a value is not changed
        self.assertEqual(self.existing.description, 'Foam cleaner')  # empty field gets the value
        self.assertEqual(self.existing.dilution, '1:20')
        self.assertIn('Product code: KCUM5', self.existing.detail)
        self.assertTrue(self.existing.image)
        sds = self.existing.documents.filter(kind=CompetitorDocument.SDS)
        self.assertEqual(sds.count(), 2)
        self.assertEqual(sds.filter(is_latest=True).get().file_name, 'old-sds.pdf')

        new = CompetitorProduct.objects.get(brand__name='Caskade', name='Hypofoam Plus')
        self.assertIn('Directions: Spray on.', new.detail)
        self.assertEqual(new.documents.get().kind, CompetitorDocument.PI)

    def test_apply_clears_links_and_keeps_the_name(self):
        mover.apply_move()
        self.linked.refresh_from_db()
        self.assertIsNone(self.linked.geller_match)
        self.assertEqual(self.linked.geller_match_text, 'Hypofoam Plus')

    def test_second_run_does_nothing(self):
        mover.apply_move()
        report = mover.apply_move()
        self.assertEqual((report['merged'], report['created'], report['products_deleted']), (0, 0, 0))

    def test_api_needs_staff_and_confirm_word(self):
        url = '/competitors/api/move-products/'
        rep = User.objects.create_user('rep', password='x')
        token, _ = Token.objects.get_or_create(user=rep)
        r = self.client.get(url, HTTP_AUTHORIZATION=f'Token {token.key}', HTTP_ACCEPT='application/json')
        self.assertIn(r.status_code, (401, 403))

        staff = User.objects.create_user('staff', password='x', is_staff=True)
        token, _ = Token.objects.get_or_create(user=staff)
        auth = {'HTTP_AUTHORIZATION': f'Token {token.key}', 'HTTP_ACCEPT': 'application/json'}
        self.assertEqual(self.client.get(url, **auth).json()['data']['move'], 2)
        r = self.client.post(url, data={}, content_type='application/json', **auth)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(Product.objects.count(), 6)
        r = self.client.post(url, data={'confirm': 'MOVE'}, content_type='application/json', **auth)
        self.assertEqual(r.json()['data']['created'], 1)

        r = self.client.get(url + 'backup/', **auth)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r['Content-Type'], 'application/zip')
