from django.db import IntegrityError
from django.test import TestCase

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
