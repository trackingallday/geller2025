# -*- coding: utf-8 -*-
import uuid
from decimal import Decimal

from django.db import models
from django.contrib.auth.models import User
from django.conf import settings
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver
from django.utils.safestring import mark_safe
from rest_framework.authtoken.models import Token
from django.core.files.storage import FileSystemStorage
from ckeditor.fields import RichTextField


typeChoices = [("customer", "customer"), ("distributor", "distributor"), ("admin", "admin"),
               ("applead", "applead")]


@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def create_auth_token(sender, instance=None, created=False, **kwargs):
    if created:
        Token.objects.create(user=instance)


@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def create_user_profile(sender, instance=None, created=False, **kwargs):
    if created and not hasattr(instance, 'profile'):
        # Create a basic profile for new users
        Profile.objects.create(
            user=instance,
            phoneNumber='',
            businessName=instance.get_full_name() or instance.username,
            address='',
        )


class MyBaseModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        abstract = True


class Profile(MyBaseModel):
    user = models.OneToOneField(User, unique=True, on_delete=models.CASCADE, related_name="profile")
    phoneNumber = models.CharField(max_length=100)
    cellPhoneNumber = models.CharField(max_length=100, blank=True, null=True)
    businessName = models.CharField(max_length=255)
    address = models.CharField(max_length=500)
    profileType = models.CharField(choices=typeChoices, default="customer",
                                    max_length=255, blank=True, null=True)
    hasSetPassword = models.BooleanField(default=False)

    def save(self, *args, **kwargs):
        # Delete any existing profiles for this user before saving a new Customer
        if not self.pk and self.user_id and self.__class__.__name__ in ['Customer']:
            Profile.objects.filter(user_id=self.user_id).delete()
        super().save(*args, **kwargs)

    def validate_unique(self, exclude=None):
        # Skip validation for user uniqueness when creating Customer
        # because we'll delete the old profile in save()
        if not self.pk and self.__class__.__name__ in ['Customer']:
            return
        super().validate_unique(exclude=exclude)

    @property
    def distributor(self):
        """
        Returns the distributor this user belongs to (if any).
        Maintains backward compatibility with request.user.profile.distributor pattern.
        """
        if self.profileType == 'distributor':
            return self.user.distributors.first()
        return None

    def __str__(self):
        return "{} {} {} {} {}".format(self.businessName, self.user.first_name, self.user.last_name, self.user.email, self.user.username)


class ProductCategory(models.Model):
    name = models.CharField(max_length=100, unique=True)
    description = models.TextField(max_length=1000)
    products = models.ManyToManyField('Product', blank=True, related_name='categories')
    image = models.FileField(upload_to='documents/', blank=True, null=True)
    menu_color = models.CharField(max_length=7, blank=True, null=True, help_text=mark_safe('Choose a color for the category menu. See <a href="https://www.w3schools.com/colors/colors_picker.asp">W3Schools Color Picker</a> for help choosing a color. If black (#000000) is chosen, a default color will be used.'))
    isSubCategory = models.BooleanField(default=False)
    relatedCategory = models.ManyToManyField('ProductCategory', blank=True)

    def __str__(self):
        return "{} ".format(self.name)


class ApplicationType(models.Model):
    """Global lookup of application contexts for dilution/cost-in-use maths,
    seeded from the 'Dilutions for Geller' spreadsheet columns,
    e.g. 'Spray Bottle - General Cleaning' (750ml container, ratio value)."""
    RATIO = 'ratio'
    ML_PER_LITRE = 'ml_per_litre'
    G_PER_LITRE = 'g_per_litre'
    ML_PER_KG = 'ml_per_kg'
    G_PER_KG = 'g_per_kg'
    ML_PER_CYCLE = 'ml_per_cycle'
    G_PER_CYCLE = 'g_per_cycle'
    VALUE_KIND_CHOICES = [
        (RATIO, 'Dilution ratio (water:chemical, 0 = undiluted)'),
        (ML_PER_LITRE, 'ml per litre'),
        (G_PER_LITRE, 'grams per litre'),
        (ML_PER_KG, 'ml per kg'),
        (G_PER_KG, 'grams per kg'),
        (ML_PER_CYCLE, 'ml per cycle'),
        (G_PER_CYCLE, 'grams per cycle'),
    ]

    name = models.CharField(max_length=100, unique=True)
    category = models.CharField(
        max_length=100, blank=True, default='',
        help_text='Grouping shown in the quote builder, e.g. "Spray Bottle", "Sanitising".')
    value_kind = models.CharField(max_length=20, choices=VALUE_KIND_CHOICES, default=RATIO)
    unit_volume_litres = models.DecimalField(
        max_digits=8, decimal_places=3, blank=True, null=True,
        help_text='Container/basis volume for ratio kinds, e.g. 0.75 for a spray bottle. Blank for per-cycle/per-kg kinds.')
    unit_label = models.CharField(
        max_length=100,
        help_text='Cost-in-use unit shown on proposals, e.g. "per 750ml spray bottle", "per cycle".')
    sort_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['sort_order', 'name']

    def __str__(self):
        return self.name


class Product(models.Model):
    name = models.CharField(max_length=255, unique=True)
    subheading = models.CharField(max_length=255, blank=True, null=True)
    secondaryImageLink = models.FileField(upload_to='documents/', blank=True, null=True)
    primaryImageLink  = models.FileField(upload_to='documents/', blank=True, null=True)
    description = RichTextField()
    directions = RichTextField()
    productCode = models.CharField(max_length=255, unique=True)
    productCodes = models.TextField(max_length=1000, blank=True, null=True)
    brand = models.CharField(max_length=255)
    product_range = models.CharField(
        max_length=255, blank=True, default='',
        help_text='Range within the brand, e.g. "Professional".')
    bom = models.TextField(
        blank=True, default='', verbose_name='BOM',
        help_text='Bill of materials for this product.')
    mpi_approval = models.CharField(
        max_length=255, blank=True, default='', verbose_name='MPI approval',
        help_text='MPI approval number, e.g. "C32".')
    infoSheet = models.FileField(upload_to='documents/', blank=True, null=True)
    sdsSheet = models.FileField(upload_to='documents/', blank=True, null=True)
    mpi_approval_sheet = models.FileField(
        upload_to='documents/', blank=True, null=True,
        verbose_name='MPI approval document')
    application_sheet = models.FileField(
        upload_to='documents/', blank=True, null=True,
        help_text='Product application sheet.')
    safetyWears = models.ManyToManyField("SafetyWear", related_name="products", blank=True)
    uploadedBy = models.ForeignKey(User, related_name="products_added", on_delete=models.CASCADE, blank=True, null=True)
    subCategory = models.ManyToManyField(ProductCategory, blank=True, related_name='subcategories')
    public = models.BooleanField(default=False)
    productCategory = models.ManyToManyField(ProductCategory, through=ProductCategory.products.through, blank=True, related_name='categories')
    sizes = models.ManyToManyField("Size", related_name="products", blank=True)

    wall_chart_color = models.CharField(
        max_length=7, blank=True, null=True,
        help_text=mark_safe('Background colour for this product on wall chart PDFs. See <a href="https://www.w3schools.com/colors/colors_picker.asp">W3Schools Color Picker</a>. Leave blank for white.')
    )

    # Unused for marketing frontend
    usageType = models.CharField(max_length=455, blank=True)
    amountDesc = models.CharField(max_length=455, blank=True)

    properties = models.CharField(max_length=500, blank=True, null=True)
    application = RichTextField(blank=True, null=True)
    procedure = RichTextField(blank=True, null=True)

    def __str__(self):
        if self.brand:
            return f'({self.brand}) {self.name}'
        return self.name


class ProductVariant(models.Model):
    code = models.CharField(max_length=255, unique=True, null=True, blank=True)
    product = models.ForeignKey(Product, related_name='variants', on_delete=models.CASCADE)
    size = models.ForeignKey('Size', related_name='variants', on_delete=models.SET_NULL, blank=True, null=True)
    pack_size = models.IntegerField()
    recommended_retail_price = models.DecimalField(
        max_digits=10, decimal_places=2, blank=True, null=True,
        help_text='Recommended retail price of this size, in dollars.')
    description = models.TextField(blank=True, null=True)
    barcode = models.CharField(max_length=255)
    carton_barcode = models.CharField(
        max_length=255, blank=True, default='',
        help_text='Barcode of the carton, when it differs from the unit barcode.')
    label_code = models.CharField(
        max_length=255, blank=True, default='',
        help_text='Label code, e.g. "LABCLEANG05".')
    image = models.FileField(upload_to='documents/', blank=True, null=True)
    label = models.FileField(
        upload_to='documents/', blank=True, null=True,
        help_text='Product label artwork for this size.')

    def __str__(self):
        size_str = f' ({self.size})' if self.size else ''
        return f'{self.product.name}{size_str} - {self.barcode}'

class DilutionVariant(models.Model):
    """Dilution ratio/dose for one product variant in one application context,
    imported from the 'Dilutions for Geller' spreadsheet. These are the
    selectable cost-in-use options when building a quote."""
    variant = models.ForeignKey(ProductVariant, related_name='dilutions', on_delete=models.CASCADE)
    application_type = models.ForeignKey(ApplicationType, related_name='dilutions', on_delete=models.PROTECT)
    value = models.DecimalField(
        max_digits=8, decimal_places=2, blank=True, null=True,
        help_text='Ratio or dose per the application type; 0 = undiluted/ready to use. Blank when only the note applies.')
    note = models.CharField(max_length=255, blank=True, default='',
                            help_text='e.g. "Check manufacturer\'s recommendation"')

    class Meta:
        unique_together = ('variant', 'application_type')
        ordering = ['application_type__sort_order', 'application_type__name']

    def __str__(self):
        detail = self.value if self.value is not None else self.note
        return f'{self.variant} — {self.application_type.name}: {detail}'

    def fills(self):
        """Fills/uses per pack for cost-in-use (cost = price ÷ fills).

        Ratio kinds: pack litres × ratio ÷ container litres, where ratio 0
        (undiluted) counts as 1 — the pack fills the container as-is.
        Dose kinds (ml/g per litre, kg or cycle): pack litres × 1000 ÷ dose.
        Returns None when the maths doesn't apply (no value, no pack volume,
        or a zero dose) — the option is then display-only.
        """
        app_type = self.application_type
        volume = self.variant.size.volume_litres if self.variant.size else None
        if self.value is None or not volume:
            return None
        if app_type.value_kind == ApplicationType.RATIO:
            if not app_type.unit_volume_litres:
                return None
            fills = (volume * max(self.value, Decimal('1'))) / app_type.unit_volume_litres
        else:
            if not self.value:
                return None
            fills = (volume * Decimal('1000')) / self.value
        return fills.quantize(Decimal('0.01'))


class CustomerContact(models.Model):
    customer = models.ForeignKey('Customer', related_name='contacts', on_delete=models.CASCADE)
    name = models.CharField(max_length=255)
    role = models.CharField(max_length=255, default='')
    email = models.EmailField(blank=True, null=True)
    phone = models.CharField(max_length=100, blank=True, null=True)
    receive_report = models.BooleanField(default=False, help_text='Email the report to this contact')

    def __str__(self):
        return f'{self.name} ({self.customer})'


class CustomerProductVariant(models.Model):
    customer = models.ForeignKey('Customer', related_name='product_variants', on_delete=models.CASCADE)
    product_variant = models.ForeignKey(ProductVariant, related_name='customer_variants', on_delete=models.CASCADE)
    max_stock_level = models.IntegerField()

    def __str__(self):
        return f'{self.customer} - {self.product_variant}'


class Post(MyBaseModel):
    name = models.CharField(max_length=500, blank=True, null=True)
    page = models.CharField(max_length=100)
    title = models.CharField(max_length=255, blank=True, null=True)
    content = RichTextField()
    image = models.FileField(upload_to='documents/', blank=True, null=True)
    linkURL = models.CharField(max_length=1000, blank=True, null=True)
    linkText = models.CharField(max_length=255, blank=True, null=True)
    linkColor = models.CharField(max_length=7, blank=True, null=True, help_text=mark_safe('Choose a color for the category menu. See <a href="https://www.w3schools.com/colors/colors_picker.asp">W3Schools Color Picker</a> for help choosing a color. If black (#000000) is chosen, a default color will be used.'))
    author = models.CharField(max_length=255, blank=True, null=True)

    def __str__(self):
        return "{} {} {}".format(self.page, self.title, self.name)
    
class NewsArticle(Post):
    
    postType = models.CharField(max_length=100, blank=True, null=True)
    postDate = models.DateTimeField(auto_now_add=True)
    isFeatured = models.BooleanField(default=False)
    isActive = models.BooleanField(default=False)

    def __str__(self):
        return "{} {} {}".format(self.page, self.title, self.name)

class MarketSector(MyBaseModel):
    name = models.CharField(max_length=500, blank=True, null=True)
    description = RichTextField()
    image = models.FileField(upload_to='documents/', blank=True, null=True)
    product_feature = models.ForeignKey(Product, related_name="sectors", blank=True, null=True, on_delete=models.CASCADE)
    product_feature_title = models.CharField(max_length=100, blank=True, null=True)
    product_feature_desccription = models.CharField(max_length=1000, blank=True, null=True)
    product_feature_image = models.FileField(upload_to='documents/', blank=True, null=True)
    #news_post_1 = models.ForeignKey(NewsArticle, related_name="sectors", blank=True, null=True, on_delete=models.CASCADE)
    #news_post_2 = models.ForeignKey(NewsArticle, related_name="sectors_2", blank=True, null=True, on_delete=models.CASCADE)

    def __str__(self):
        return self.name

class MarketSectorSection(MyBaseModel):
    title = models.CharField(max_length=255, blank=True, null=True)
    description = models.TextField(max_length=1000, blank=True, null=True)
    image = models.FileField(upload_to='documents/', blank=True, null=True)
    sector = models.ForeignKey(MarketSector, related_name="sections", blank=True, null=True, on_delete=models.CASCADE)

    def __str__(self):
        return "{}".format(self.title)

class SectorSolution(MyBaseModel):
    name = models.CharField(max_length=500, blank=True, null=True)
    title = models.CharField(max_length=255, blank=True, null=True)
    subtitle = models.CharField(max_length=255, blank=True, null=True)
    content = models.TextField(max_length=1000, blank=True, null=True)
    content_title = models.CharField(max_length=255, blank=True, null=True)
    content_image = models.FileField(upload_to='documents/', blank=True, null=True)
    content2_title = models.CharField(max_length=255, blank=True, null=True)
    content2 = models.TextField(max_length=1000, blank=True, null=True)
    content2_image = models.FileField(upload_to='documents/', blank=True, null=True)
    content3_title = models.CharField(max_length=255, blank=True, null=True)
    content3 = models.TextField(max_length=1000, blank=True, null=True)
    footer_title = models.CharField(max_length=255, blank=True, null=True)
    footer_subtitle = models.CharField(max_length=255, blank=True, null=True)
    footer_image = models.FileField(upload_to='documents/', blank=True, null=True)
    footer_subtitle2 = models.CharField(max_length=255, blank=True, null=True)
    extra = models.TextField(max_length=1000, blank=True, null=True)


    def __str__(self):
        return "{}".format(self.name)


class MarketCategory(models.Model):
    name = models.CharField(max_length=500, blank=True, null=True)
    image = models.FileField(upload_to='documents/', blank=True, null=True)
    products = models.ManyToManyField(Product, related_name="markets", blank=True)

    def __str__(self):
        return "{}".format(self.name)


class CustomerGroup(MyBaseModel):
    """A named set of customers. One customer is in one group at a time.

    A group can have a GroupPricingVariant for a product variant. Every
    customer in the group then pays that price for the variant, unless the
    customer has their own PricingVariant for it.
    """
    name = models.CharField(max_length=255, unique=True)
    note = models.CharField(max_length=500, blank=True, default='')

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class Customer(Profile):
    products = models.ManyToManyField(Product, related_name="customers", blank=True)
    geocodingDetail = models.TextField(max_length=1500, blank=True, null=True)
    group = models.ForeignKey(
        CustomerGroup, related_name='customers', blank=True, null=True,
        on_delete=models.SET_NULL,
        help_text='The one group this customer is in. Blank for no group.')

    def __str__(self):
        distributor_names = ", ".join([d.businessname for d in self.distributors.all()[:3]])
        return "{} {} {}".format(self.businessName, self.user.email, distributor_names if distributor_names else "No distributor")


class PricingVariant(models.Model):
    """A negotiated price for one product variant, for a set of customers.

    The price chain for a customer is: the customer's own PricingVariant
    price, then their group's GroupPricingVariant price, then the variant's
    recommended retail price. See chemsapp.pricing.resolve_price.
    """
    product_variant = models.ForeignKey(
        ProductVariant, related_name='pricing_variants', on_delete=models.CASCADE)
    customers = models.ManyToManyField(Customer, related_name='pricing_variants', blank=True)
    price = models.DecimalField(
        max_digits=10, decimal_places=2,
        help_text='Price that these customers pay for this variant, in dollars.')
    name = models.CharField(
        max_length=255, blank=True, default='',
        help_text='Optional label, e.g. "2026 contract" or "Bulk tier".')
    min_quantity = models.PositiveIntegerField(
        blank=True, null=True, verbose_name='Minimum quantity',
        help_text='Smallest order that gets this price. Blank for any quantity.')

    class Meta:
        ordering = ['product_variant__product__name', 'product_variant__code', 'price']

    def __str__(self):
        label = f' ({self.name})' if self.name else ''
        return f'{self.product_variant}{label} - {self.price}'


class GroupPricingVariant(models.Model):
    """A price for one product variant, for one customer group.

    A customer whose group has a GroupPricingVariant for a variant pays
    that price, unless the customer has their own PricingVariant for the
    same variant (which wins). A customer with neither pays the variant's
    recommended retail price. See chemsapp.pricing.resolve_price.
    """
    product_variant = models.ForeignKey(
        ProductVariant, related_name='group_pricing_variants',
        on_delete=models.CASCADE)
    customer_group = models.ForeignKey(
        CustomerGroup, related_name='pricing_variants', on_delete=models.CASCADE)
    price = models.DecimalField(
        max_digits=10, decimal_places=2,
        help_text='Price that this group pays for this variant, in dollars.')
    name = models.CharField(
        max_length=255, blank=True, default='',
        help_text='Optional label, e.g. "2026 contract".')
    min_quantity = models.PositiveIntegerField(
        blank=True, null=True, verbose_name='Minimum quantity',
        help_text='Smallest order that gets this price. Blank for any quantity.')

    class Meta:
        ordering = ['product_variant__product__name', 'product_variant__code', 'price']
        constraints = [
            models.UniqueConstraint(
                fields=['product_variant', 'customer_group'],
                name='one_group_price_per_variant_and_group'),
        ]

    def __str__(self):
        label = f' ({self.name})' if self.name else ''
        return f'{self.product_variant} — {self.customer_group}{label} - {self.price}'


class ProductEquivalency(models.Model):
    """A product that does the same job as this one.

    Used for the equivalency guide: staff show a customer which product
    replaces the one they use now. The equivalent is another row in the
    product table, so both products must exist.
    """
    product = models.ForeignKey(
        Product, related_name='equivalents', on_delete=models.CASCADE)
    equivalent_product = models.ForeignKey(
        Product, related_name='equivalent_to', on_delete=models.CASCADE,
        help_text='The product that this one replaces, or is replaced by.')
    note = models.CharField(
        max_length=255, blank=True, default='',
        help_text='e.g. "Same dilution" or "Use 20% more".')

    class Meta:
        unique_together = ('product', 'equivalent_product')
        verbose_name_plural = 'Product equivalencies'
        ordering = ['equivalent_product__name']

    def clean(self):
        """A product cannot be equivalent to itself."""
        from django.core.exceptions import ValidationError
        if self.product_id and self.product_id == self.equivalent_product_id:
            raise ValidationError('A product cannot be equivalent to itself.')

    def __str__(self):
        return f'{self.product.name} ≡ {self.equivalent_product.name}'


class Distributor(MyBaseModel):
    # Multiple users can be associated with one distributor
    users = models.ManyToManyField(User, related_name='distributors', blank=True)

    # Fields from Profile model
    phonenumber = models.CharField(max_length=100, default='')
    cellphonenumber = models.CharField(max_length=100, blank=True, null=True)
    businessname = models.CharField(max_length=255, default='')
    address = models.CharField(max_length=500, default='')
    profiletype = models.CharField(choices=typeChoices, default="distributor",
                                    max_length=255, blank=True, null=True)
    hassetpassword = models.BooleanField(default=False)

    # Distributor-specific fields
    customers = models.ManyToManyField(Customer, related_name="distributors", blank=True)
    geocodingdetail = models.TextField(max_length=1500, blank=True, null=True)
    primaryimagelink = models.FileField(upload_to='documents/', blank=True, null=True)

    def __str__(self):
        return "{} {}".format(self.businessname, self.address)

    # Backward compatibility properties for camelCase access
    @property
    def businessName(self):
        """Backward compatibility for businessName (correct spelling)"""
        return self.businessname

    @property
    def phoneNumber(self):
        """Backward compatibility for phoneNumber"""
        return self.phonenumber

    @property
    def cellPhoneNumber(self):
        """Backward compatibility for cellPhoneNumber"""
        return self.cellphonenumber

    @property
    def profileType(self):
        """Backward compatibility for profileType"""
        return self.profiletype

    @property
    def hasSetPassword(self):
        """Backward compatibility for hasSetPassword"""
        return self.hassetpassword

    @property
    def geocodingDetail(self):
        """Backward compatibility for geocodingDetail"""
        return self.geocodingdetail

    @property
    def primaryImageLink(self):
        """Backward compatibility for primaryImageLink"""
        return self.primaryimagelink


class ProductAdd(models.Model):
    productAdded = models.ForeignKey(Product, related_name="productsAdds", on_delete=models.CASCADE)
    customer = models.ForeignKey(Customer, related_name="productAdds", on_delete=models.CASCADE)
    distributor = models.ForeignKey(Distributor, related_name="productAdds", on_delete=models.CASCADE)

    def __str__(self):
        return "{} {} {}".format(self.distributor.businessname, self.customer.businessName, self.productAdded.name)


class ProductRemove(models.Model):
    productRemoved = models.ForeignKey(Product, related_name="productsRemoves", on_delete=models.CASCADE)
    customer = models.ForeignKey(Customer, related_name="productRemoves", on_delete=models.CASCADE)
    distributor = models.ForeignKey(Distributor, related_name="productRemoves", on_delete=models.CASCADE)

    def __str__(self):
        return "{} {} {}".format(self.distributor.businessname, self.customer.businessName, self.productRemoved.name)


class SafetyWear(models.Model):
    name = models.CharField(max_length=255)
    imageLink = models.FileField(upload_to='icons/', blank=True, null=True)

    def __str__(self):
        return self.name

class Config(models.Model):
    name = models.CharField(max_length=255)
    val = models.CharField(max_length=255)

    def __str__(self):
        return self.name


class Size(models.Model):
    name = models.CharField(max_length=255)
    desc = models.CharField(max_length=255)
    amount = models.CharField(max_length=255)
    image = models.FileField(upload_to='documents/', blank=True, null=True)
    imageNo = models.FileField(upload_to='documents/', blank=True, null=True)
    isBag = models.BooleanField(default=False)
    volume_litres = models.DecimalField(
        max_digits=8, decimal_places=3, blank=True, null=True,
        help_text='Container volume in litres used for cost-in-use maths. '
                  'The free-text "amount" field is not used for calculations.'
    )

    def __str__(self):
        return self.name


class Contact(MyBaseModel):
    nameFrom = models.CharField(max_length=255)
    emailFrom = models.CharField(max_length=255)
    replied = models.BooleanField(default=False)
    content = models.TextField(max_length=1500)
    # New SDS Enquiry stuff
    isSDSDownload = models.BooleanField(default=False)
    companyName = models.TextField(max_length=1000, null=True, blank=True)
    # The distributor that the person buys from, as they typed it on the
    # website form. Optional.
    distributorName = models.TextField(max_length=1000, null=True, blank=True)
    # The product of an SDS download. Rows from before this field have no
    # link: the product name is only in ``content``.
    product = models.ForeignKey(
        'Product', null=True, blank=True, on_delete=models.SET_NULL,
        related_name='website_contacts')

    def __str__(self):
        return self.nameFrom


class AppLeadSignupCode(MyBaseModel):
    """A pending AppLead signup, waiting on its emailed 6-digit code.

    No User is created until the code is verified, so an abandoned or
    mistyped-email signup never leaves a stray account behind. The
    password is hashed with Django's normal password hasher up front
    (never stored in plain text) and copied onto the real User once the
    code is confirmed.
    """
    email = models.EmailField()
    password_hash = models.CharField(max_length=255)
    first_name = models.CharField(max_length=255, blank=True, default='')
    last_name = models.CharField(max_length=255, blank=True, default='')
    business_name = models.CharField(max_length=255, blank=True, default='')
    code = models.CharField(max_length=6)
    expires_at = models.DateTimeField()
    consumed = models.BooleanField(default=False)

    def __str__(self):
        return f'{self.email} ({"used" if self.consumed else "pending"})'


class GellerAISyncRun(models.Model):
    """Progress of one "sync all products" bulk run.

    Gunicorn runs several worker processes (see Dockerfile), so a run
    started on one worker and polled from another cannot share an
    in-memory dict — this table is the shared state both sides read/write.
    A run's row is small and short-lived; rows are not automatically
    cleaned up, since the resulting table stays tiny (one row per bulk
    click, not per product).
    """
    PRODUCTS = 'products'
    RESET = 'reset'
    KIND_CHOICES = [
        (PRODUCTS, 'Sync all Geller products'),
        (RESET, 'Reset Geller AI: erase the index and load everything again'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    started_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    kind = models.CharField(max_length=20, choices=KIND_CHOICES, default=PRODUCTS)
    # For a reset: reset, knowledge, products, competitors, then done or failed.
    phase = models.CharField(max_length=20, blank=True, default='')
    include_pdfs = models.BooleanField(default=False)
    total = models.IntegerField(default=0)
    processed = models.IntegerField(default=0)
    succeeded = models.IntegerField(default=0)
    failed = models.IntegerField(default=0)
    errors = models.JSONField(default=list, blank=True)
    done = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f'sync run {self.pk} ({self.processed}/{self.total})'


# Map each model to the FileField names that hold images (not PDFs/docs).
_IMAGE_FIELDS = {
    ProductCategory: ['image'],
    Product: ['primaryImageLink', 'secondaryImageLink'],
    ProductVariant: ['image'],
    Post: ['image'],
    NewsArticle: ['image'],
    MarketSector: ['image', 'product_feature_image'],
    MarketSectorSection: ['image'],
    SectorSolution: ['content_image', 'content2_image', 'footer_image'],
    MarketCategory: ['image'],
    Distributor: ['primaryimagelink'],
    Size: ['image', 'imageNo'],
}


def _downscale_model_images(sender, instance, **kwargs):
    from chemsapp.views import downscale_image
    fields = _IMAGE_FIELDS.get(sender, [])
    for field_name in fields:
        file_field = getattr(instance, field_name, None)
        if file_field and file_field.name:
            try:
                downscale_image(file_field.path)
            except Exception:
                pass


for _model in _IMAGE_FIELDS:
    post_save.connect(_downscale_model_images, sender=_model)


class ProductDocument(models.Model):
    """One uploaded version of a product document.

    The file fields on Product (infoSheet, sdsSheet, mpi_approval_sheet) and
    ProductVariant (label) stay the pointer to the current version. The
    website, the download link and the old dashboard read those fields, so
    they need no change. This table keeps every version with its number and
    date. A label version also has the size (variant) it belongs to.
    """

    SDS = 'sds'
    INFO = 'info'
    MPI_APPROVAL = 'mpi_approval'
    LABEL = 'label'
    KIND_CHOICES = [
        (SDS, 'SDS'),
        (INFO, 'Product information sheet'),
        (MPI_APPROVAL, 'MPI approval'),
        (LABEL, 'Label'),
    ]
    # The pointer field for each kind. A label lives on the variant.
    POINTER_FIELDS = {
        SDS: 'sdsSheet',
        INFO: 'infoSheet',
        MPI_APPROVAL: 'mpi_approval_sheet',
        LABEL: 'label',
    }

    product = models.ForeignKey(Product, related_name='documents', on_delete=models.CASCADE)
    variant = models.ForeignKey(
        ProductVariant, related_name='label_documents', on_delete=models.CASCADE,
        blank=True, null=True, help_text='Only for a label: the size it belongs to.')
    kind = models.CharField(max_length=20, choices=KIND_CHOICES)
    file = models.FileField(upload_to='documents/', max_length=255)
    version = models.CharField(max_length=50, blank=True, default='')
    issued_on = models.DateField(blank=True, null=True, help_text='The date on the document.')
    uploaded_at = models.DateTimeField(auto_now_add=True)
    uploaded_by = models.ForeignKey(User, related_name='product_documents', on_delete=models.SET_NULL, blank=True, null=True)

    class Meta:
        ordering = ['-uploaded_at', '-id']
        indexes = [models.Index(fields=['product', 'kind'])]

    def __str__(self):
        version = f' v{self.version}' if self.version else ''
        return f'{self.product.name} {self.get_kind_display()}{version}'

    def pointer_owner(self):
        """The object whose file field points at the current version."""
        return self.variant if self.kind == self.LABEL else self.product

    @property
    def is_current(self):
        owner = self.pointer_owner()
        current = getattr(owner, self.POINTER_FIELDS[self.kind], None) if owner else None
        return bool(current and current.name == self.file.name)


class DocumentSend(models.Model):
    """One email that staff sent with download links for SDS and info sheets."""

    recipients = models.JSONField(default=list, help_text='The email addresses.')
    message = models.TextField(blank=True, default='')
    sent_by = models.ForeignKey(User, related_name='document_sends', on_delete=models.SET_NULL, blank=True, null=True)
    sent_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-sent_at', '-id']

    def __str__(self):
        return f'{", ".join(self.recipients)} on {self.sent_at:%Y-%m-%d}'


class DocumentSendItem(models.Model):
    """One link in a DocumentSend, with the version that was current then."""

    send = models.ForeignKey(DocumentSend, related_name='items', on_delete=models.CASCADE)
    product = models.ForeignKey(Product, related_name='document_send_items', on_delete=models.SET_NULL, blank=True, null=True)
    product_name = models.CharField(max_length=255, help_text='The product name at send time.')
    kind = models.CharField(max_length=20, choices=[
        (ProductDocument.SDS, 'SDS'), (ProductDocument.INFO, 'Product information sheet')])
    document = models.ForeignKey(
        ProductDocument, related_name='send_items', on_delete=models.SET_NULL, blank=True, null=True,
        help_text='The version that was current when the email was sent.')

    def __str__(self):
        return f'{self.product_name} {self.get_kind_display()}'


def record_document_versions(owner, product, variant=None):
    """Make a ProductDocument for each pointer file that has no row yet.

    This keeps the history complete when a file is set by a path that does
    not know about versions (the Django admin, the old dashboard).
    """
    kinds = [ProductDocument.LABEL] if variant is not None else [
        ProductDocument.SDS, ProductDocument.INFO, ProductDocument.MPI_APPROVAL]
    for kind in kinds:
        current = getattr(owner, ProductDocument.POINTER_FIELDS[kind], None)
        if not current or not current.name:
            continue
        exists = ProductDocument.objects.filter(
            product=product, variant=variant, kind=kind, file=current.name).exists()
        if not exists:
            ProductDocument.objects.create(
                product=product, variant=variant, kind=kind, file=current.name)


@receiver(post_save, sender=Product)
def _record_product_document_versions(sender, instance, raw=False, **kwargs):
    if not raw:
        record_document_versions(instance, instance)


@receiver(post_save, sender=ProductVariant)
def _record_label_versions(sender, instance, raw=False, **kwargs):
    if not raw:
        record_document_versions(instance, instance.product, variant=instance)


class SdsSubscription(models.Model):
    """A person who wants an email each time a new SDS of a product comes in.

    The website SDS form makes the row when the person ticks the box. One
    row per product and email address. An unsubscribe sets
    ``unsubscribed_at``, so staff can still see the row.
    """

    product = models.ForeignKey(Product, related_name='sds_subscriptions', on_delete=models.CASCADE)
    contact = models.ForeignKey(
        Contact, related_name='sds_subscriptions', on_delete=models.SET_NULL, blank=True, null=True,
        help_text='The SDS download that made or last renewed this row.')
    name = models.CharField(max_length=255)
    email = models.EmailField(help_text='Lower case.')
    company = models.CharField(max_length=255)
    phone = models.CharField(max_length=100)
    address = models.CharField(max_length=500)
    business_type = models.CharField(max_length=255)
    distributor = models.CharField(max_length=255)
    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False,
                             help_text='The secret in the unsubscribe link.')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    unsubscribed_at = models.DateTimeField(blank=True, null=True)
    sent_count = models.PositiveIntegerField(default=0)
    last_sent_at = models.DateTimeField(blank=True, null=True)
    last_sent_document = models.ForeignKey(
        ProductDocument, related_name='+', on_delete=models.SET_NULL, blank=True, null=True)

    class Meta:
        ordering = ['-created_at', '-id']
        constraints = [
            models.UniqueConstraint(fields=['product', 'email'], name='unique_sds_subscription'),
        ]

    def __str__(self):
        return f'{self.email} for {self.product.name}'

    @property
    def is_active(self):
        return self.unsubscribed_at is None


@receiver(post_save, sender=ProductDocument)
def _notify_sds_subscribers(sender, instance, created, raw=False, **kwargs):
    """After the save commits, email the subscribers of a new product SDS.

    The upload view sets the product pointer after it makes the row, so the
    check that the row is current must wait for the commit.
    """
    if raw or not created or instance.kind != ProductDocument.SDS or instance.variant_id:
        return
    from django.db import transaction
    from chemsapp.sds_subscriptions import notify_subscribers
    document_id = instance.pk
    transaction.on_commit(lambda: notify_subscribers(document_id))
