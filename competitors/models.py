"""Competitor brands, products and their documents.

These rows are kept apart from chemsapp.Product. The website, pricing,
wall charts and the AI sync read Product, and competitor rows must not
show up there. A competitor product links to Geller products with the
geller_match and geller_step_up foreign keys.

The data comes from the competitor data folder and its spreadsheets.
The importer in competitors/importer/ loads it.
"""
from django.db import models
from django.utils.text import slugify

from chemsapp.models import Product


class CompetitorBrand(models.Model):
    name = models.CharField(max_length=255, unique=True)
    slug = models.SlugField(max_length=255, unique=True, blank=True)
    segment = models.CharField(
        max_length=255, blank=True, default='',
        help_text='Tier 1 segment of the brand, e.g. "Cleaning Chemicals".')
    positioning = models.CharField(
        max_length=255, blank=True, default='',
        help_text='Tier 1 positioning of the brand, e.g. "Professional Branded".')
    website = models.URLField(blank=True, default='')

    class Meta:
        ordering = ['name']

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)[:255]
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class CompetitorProduct(models.Model):
    ACTIVE = 'active'
    OUTSIDE_CORE = 'outside_core'
    STATUS_CHOICES = [
        (ACTIVE, 'Active'),
        (OUTSIDE_CORE, 'Outside Geller core market'),
    ]

    brand = models.ForeignKey(
        CompetitorBrand, related_name='products', on_delete=models.CASCADE)
    name = models.CharField(max_length=255)
    base_name = models.CharField(
        max_length=255, blank=True, default='',
        help_text='The product name without the pack size.')
    product_range = models.CharField(max_length=255, blank=True, default='')
    slug = models.SlugField(max_length=255, unique=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=ACTIVE)
    status_note = models.CharField(max_length=500, blank=True, default='')

    # Categorisation
    tier1_segment = models.CharField(max_length=255, blank=True, default='')
    tier1_positioning = models.CharField(max_length=255, blank=True, default='')
    ladder_rank = models.IntegerField(blank=True, null=True)
    tier2_type = models.CharField(max_length=255, blank=True, default='')
    tier2_subtype = models.CharField(max_length=255, blank=True, default='')

    # Product facts
    description = models.TextField(blank=True, default='')
    detail = models.TextField(
        blank=True, default='', help_text='Tier 3 detail: use, form, chemistry, claims.')
    format = models.CharField(max_length=255, blank=True, default='')
    dilution = models.CharField(max_length=500, blank=True, default='')
    confirmed_use = models.TextField(blank=True, default='')
    chemistry = models.TextField(blank=True, default='')
    claims = models.TextField(blank=True, default='')
    sds_recommended_use = models.TextField(blank=True, default='')

    # MPI register
    mpi_id = models.CharField(max_length=50, blank=True, default='')
    mpi_codes_non_dairy = models.CharField(max_length=255, blank=True, default='')
    mpi_codes_dairy = models.CharField(max_length=255, blank=True, default='')
    mpi_status = models.CharField(max_length=255, blank=True, default='')

    # Match to the Geller range
    geller_match = models.ForeignKey(
        Product, related_name='competitor_matches', on_delete=models.SET_NULL,
        blank=True, null=True, help_text='The Geller like-for-like product.')
    geller_step_up = models.ForeignKey(
        Product, related_name='competitor_step_ups', on_delete=models.SET_NULL,
        blank=True, null=True, help_text='The Geller product one step up in quality.')
    geller_match_text = models.CharField(
        max_length=255, blank=True, default='',
        help_text='The like-for-like name from the spreadsheet.')
    geller_step_up_text = models.CharField(max_length=255, blank=True, default='')
    hierarchy_vs_geller = models.CharField(max_length=255, blank=True, default='')
    match_reason = models.TextField(blank=True, default='')
    confidence = models.CharField(max_length=20, blank=True, default='')

    image = models.FileField(
        upload_to='competitors/images/', max_length=255, blank=True, null=True)
    image_file_name = models.CharField(
        max_length=255, blank=True, default='',
        help_text='The original file name of the image. The importer uses it to skip uploads.')
    source_row = models.IntegerField(
        blank=True, null=True, help_text='Row number in the categorisation spreadsheet.')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['brand__name', 'name']
        unique_together = ('brand', 'name')

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = self._unique_slug()
        super().save(*args, **kwargs)

    def _unique_slug(self):
        """Make a slug from the brand and the name. Add a number if it is taken."""
        base = slugify(f'{self.brand.name} {self.name}')[:240] or 'product'
        slug, n = base, 2
        while CompetitorProduct.objects.filter(slug=slug).exclude(pk=self.pk).exists():
            slug = f'{base}-{n}'
            n += 1
        return slug

    def __str__(self):
        return f'({self.brand.name}) {self.name}'


class CompetitorDocument(models.Model):
    """One SDS or product information sheet of a competitor product."""

    SDS = 'sds'
    PI = 'pi'
    KIND_CHOICES = [
        (SDS, 'SDS'),
        (PI, 'Product information sheet'),
    ]

    product = models.ForeignKey(
        CompetitorProduct, related_name='documents', on_delete=models.CASCADE)
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    file = models.FileField(upload_to='competitors/docs/', max_length=255)
    file_name = models.CharField(
        max_length=255, help_text='The original file name. The importer uses it as the key.')
    version = models.CharField(max_length=50, blank=True, default='')
    issued_on = models.DateField(
        blank=True, null=True, help_text='The date on the document. Empty when undated.')
    is_latest = models.BooleanField(default=True)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['kind', '-issued_on', '-id']
        unique_together = ('product', 'file_name')
        indexes = [models.Index(fields=['product', 'kind'])]

    def __str__(self):
        version = f' v{self.version}' if self.version else ''
        return f'{self.product} {self.get_kind_display()}{version}'
