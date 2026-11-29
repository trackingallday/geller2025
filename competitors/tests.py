from django.db import IntegrityError
from django.test import SimpleTestCase, TestCase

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
