# -*- coding: utf-8 -*-
from django.contrib import admin
from django.contrib.auth.models import User
from django.contrib.auth.forms import PasswordResetForm
from django.utils.html import format_html
import pytz
from chemsapp.models import SafetyWear, Distributor, Customer, Profile,\
    Product, ProductAdd, ProductRemove, ProductCategory, Post, MarketCategory, Config, Contact, Size,\
    MarketSector, MarketSectorSection, NewsArticle, ProductVariant, CustomerProductVariant, CustomerContact,\
    ApplicationType, DilutionVariant, PricingVariant, GroupPricingVariant, ProductEquivalency, CustomerGroup,\
    AppLeadSignupCode, SdsSubscription
from import_export.admin import ImportExportModelAdmin
from import_export import resources
from .forms import ProductCategoryForm, PostForm, SpecialPostForm, DistributorAdminForm, DistributorUserInlineForm, ProductForm,\
    PricingVariantForm, GroupPricingVariantForm
from django.urls import path, reverse
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages


class SafetyWearResource(resources.ModelResource):
    class Meta:
        model = SafetyWear


class DistributorResource(resources.ModelResource):
    class Meta:
        model = Distributor


class CustomerResource(resources.ModelResource):
    class Meta:
        model = Customer


class ProductResource(resources.ModelResource):
    class Meta:
        model = Product


class SafetyWearAdmin(ImportExportModelAdmin):
    resource_class = SafetyWearResource
    list_display = ['name', 'image_preview']
    readonly_fields = ['image_preview']

    def image_preview(self, obj):
        if obj.imageLink:
            return format_html('<img src="{}" style="max-height:40px; max-width:40px;" />', obj.imageLink.url)
        return '-'
    image_preview.short_description = 'Preview'


class DistributorAdmin(ImportExportModelAdmin):
    resource_class = DistributorResource
    form = DistributorAdminForm

    # List display
    list_display = ['businessname', 'address', 'phonenumber', 'users_count', 'customers_count', 'created_at']
    list_filter = ['created_at', 'updated_at', 'profiletype']
    search_fields = ['businessname', 'address', 'phonenumber', 'cellphonenumber']

    # Field organization
    fieldsets = (
        ('Business Information', {
            'fields': ('businessname', 'address', 'phonenumber', 'cellphonenumber')
        }),
        ('Additional Details', {
            'fields': ('geocodingdetail', 'primaryimagelink', 'profiletype', 'hassetpassword', 'created_at', 'updated_at'),
            'classes': ('collapse',)
        }),
        ('Relationships', {
            'fields': ('users', 'customers'),
            'description': 'Associate existing users and customers with this distributor. To create new users, use the "Quick Actions" box above or the "Create new user for distributor" action.'
        }),
    )

    # Use filter_horizontal for better ManyToMany field UX
    filter_horizontal = ['users', 'customers']

    # Actions
    actions = ['send_password_reset_emails', 'display_user_info', 'create_user_for_distributor']

    # Read-only fields
    readonly_fields = ['created_at', 'updated_at']

    def get_urls(self):
        """Add custom URLs for user creation"""
        urls = super().get_urls()
        custom_urls = [
            path(
                '<int:distributor_id>/create-user/',
                self.admin_site.admin_view(self.create_user_view),
                name='chemsapp_distributor_create_user'
            ),
        ]
        return custom_urls + urls

    def users_count(self, obj):
        """Display count of associated users"""
        count = obj.users.count()
        if count > 0:
            user_names = ', '.join([f"{u.username}" for u in obj.users.all()[:3]])
            if count > 3:
                user_names += f" (+{count - 3} more)"
            return format_html('<span title="{}">{}</span>', user_names, count)
        return '0'
    users_count.short_description = 'Users'

    def customers_count(self, obj):
        """Display count of associated customers"""
        return obj.customers.count()
    customers_count.short_description = 'Customers'

    def send_password_reset_emails(self, request, queryset):
        """Send password reset emails to all users associated with selected distributors"""
        total_sent = 0
        for distributor in queryset:
            for user in distributor.users.all():
                if user.email:
                    form = PasswordResetForm({'email': user.email})
                    if form.is_valid():
                        form.save(
                            request=request,
                            use_https=request.is_secure(),
                            email_template_name='registration/password_reset_email.html',
                        )
                        total_sent += 1

        self.message_user(
            request,
            f'Password reset emails sent to {total_sent} user(s).',
            messages.SUCCESS
        )
    send_password_reset_emails.short_description = "Send password reset emails to distributor users"

    def display_user_info(self, request, queryset):
        """Display detailed user information for selected distributors"""
        info = []
        for distributor in queryset:
            users = distributor.users.all()
            if users:
                info.append(f"<strong>{distributor.businessname}</strong>:")
                for user in users:
                    profile_phone = ''
                    try:
                        profile_phone = f" (Phone: {user.profile.phoneNumber})" if user.profile.phoneNumber else ''
                    except:
                        pass
                    info.append(f"  - {user.username} ({user.email}){profile_phone}")
            else:
                info.append(f"<strong>{distributor.businessname}</strong>: No users")

        self.message_user(
            request,
            format_html('<br>'.join(info)),
            messages.INFO
        )
    display_user_info.short_description = "Display user information"

    def save_model(self, request, obj, form, change):
        """Save the distributor and handle user relationships"""
        super().save_model(request, obj, form, change)

        # Save many-to-many relationships
        form.save_m2m()

    def save_related(self, request, form, formsets, change):
        """Save related objects"""
        super().save_related(request, form, formsets, change)

    def create_user_for_distributor(self, request, queryset):
        """Action to redirect to user creation page for selected distributor"""
        if queryset.count() != 1:
            self.message_user(
                request,
                'Please select exactly one distributor to create a user for.',
                messages.ERROR
            )
            return

        distributor = queryset.first()
        url = reverse('admin:chemsapp_distributor_create_user', args=[distributor.pk])
        return redirect(url)
    create_user_for_distributor.short_description = "Create new user for distributor"

    def create_user_view(self, request, distributor_id):
        """Custom view to create a new user and associate with distributor"""
        distributor = get_object_or_404(Distributor, pk=distributor_id)

        if request.method == 'POST':
            form = DistributorUserInlineForm(request.POST)
            if form.is_valid():
                user = form.save()
                distributor.users.add(user)

                # Send password reset email if requested
                if form.cleaned_data.get('send_password_reset') and user.email:
                    reset_form = PasswordResetForm({'email': user.email})
                    if reset_form.is_valid():
                        reset_form.save(
                            request=request,
                            use_https=request.is_secure(),
                            email_template_name='registration/password_reset_email.html',
                        )
                        messages.success(
                            request,
                            f'User "{user.username}" created and password reset email sent to {user.email}.'
                        )
                    else:
                        messages.success(
                            request,
                            f'User "{user.username}" created successfully.'
                        )
                else:
                    messages.success(
                        request,
                        f'User "{user.username}" created and associated with "{distributor.businessname}".'
                    )

                return redirect('admin:chemsapp_distributor_change', distributor.pk)
        else:
            form = DistributorUserInlineForm()

        context = {
            'title': f'Create User for {distributor.businessname}',
            'form': form,
            'distributor': distributor,
            'opts': self.model._meta,
            'has_permission': True,
            'site_header': self.admin_site.site_header,
            'site_title': self.admin_site.site_title,
            'site_url': self.admin_site.site_url,
        }
        return render(request, 'admin/chemsapp/distributor/create_user.html', context)


class CustomerContactInline(admin.TabularInline):
    model = CustomerContact
    extra = 1
    fields = ('name', 'role', 'email', 'phone', 'receive_report')


class CustomerProductVariantInline(admin.TabularInline):
    model = CustomerProductVariant
    extra = 1
    fields = ('product_variant', 'max_stock_level')


class CustomerAdmin(ImportExportModelAdmin):
    search_fields = ['address', 'businessName',]
    list_display = ['businessName', 'group']
    list_filter = ['group']
    autocomplete_fields = ['group']
    resource_class = CustomerResource
    inlines = [CustomerContactInline, CustomerProductVariantInline]
    filter_horizontal = ['products']

    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                '<int:customer_id>/wall-chart/',
                self.admin_site.admin_view(self.wall_chart_view),
                name='chemsapp_customer_wall_chart',
            ),
        ]
        return custom_urls + urls

    def wall_chart_view(self, request, customer_id):
        from django.http import HttpResponse
        from chemsapp.wall_chart_views import _build_wall_chart_pdf
        customer = get_object_or_404(Customer, pk=customer_id)
        products = customer.products.prefetch_related('safetyWears').order_by('name')
        pdf_bytes = _build_wall_chart_pdf(customer, products, request.build_absolute_uri('/'))
        response = HttpResponse(pdf_bytes, content_type='application/pdf')
        response['Content-Disposition'] = f'inline; filename="wall-chart-{customer_id}.pdf"'
        return response


class CustomerGroupAdmin(admin.ModelAdmin):
    list_display = ['name', 'note']
    search_fields = ['name']


class ProfileAdmin(admin.ModelAdmin):
    pass


class UserAdmin(admin.ModelAdmin):
    pass


class ProductEquivalencyInline(admin.TabularInline):
    """Products that do the same job. fk_name is required because the model
    has two foreign keys to Product."""
    model = ProductEquivalency
    fk_name = 'product'
    extra = 1
    raw_id_fields = ('equivalent_product',)


class ProductVariantInline(admin.TabularInline):
    model = ProductVariant
    extra = 1
    fields = ('code', 'size', 'pack_size', 'recommended_retail_price',
              'description', 'barcode', 'carton_barcode', 'label_code',
              'image', 'label')

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        field = super().formfield_for_dbfield(db_field, request, **kwargs)
        if db_field.name == 'description':
            field.widget.attrs['rows'] = 2
            field.widget.attrs['style'] = 'width: 150px;'
        return field


class ProductAdmin(ImportExportModelAdmin):
    change_list_template = 'admin/chemsapp/product/change_list.html'
    form = ProductForm
    search_fields = ['name',]
    readonly_fields = []
    resource_class = ProductResource
    inlines = [ProductVariantInline, ProductEquivalencyInline]
    filter_horizontal = ['safetyWears', 'subCategory', 'productCategory', 'sizes']
    list_display = ['brand', 'product_range', 'name', 'get_categories', 'has_sds', 'has_pi_sheet', 'public']
    list_filter = ['brand', 'product_range', 'public']

    def get_categories(self, obj):
        return ', '.join(obj.productCategory.values_list('name', flat=True))
    get_categories.short_description = 'Category'

    def has_sds(self, obj):
        return bool(obj.sdsSheet)
    has_sds.boolean = True
    has_sds.short_description = 'SDS Attached'

    def has_pi_sheet(self, obj):
        return bool(obj.infoSheet)
    has_pi_sheet.boolean = True
    has_pi_sheet.short_description = 'PI Sheet Attached'


class ApplicationTypeAdmin(admin.ModelAdmin):
    change_list_template = 'admin/chemsapp/applicationtype/change_list.html'
    list_display = ['name', 'category', 'value_kind', 'unit_volume_litres', 'unit_label', 'sort_order', 'is_active']
    list_editable = ['sort_order', 'is_active']
    list_filter = ['category', 'value_kind']

    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                'import-dilutions/',
                self.admin_site.admin_view(self.import_dilutions_view),
                name='chemsapp_applicationtype_import_dilutions',
            ),
        ]
        return custom_urls + urls

    def import_dilutions_view(self, request):
        """Upload the "Dilutions for Geller" xlsx and re-seed ApplicationTypes +
        remap every matched variant's DilutionVariant rows."""
        from django.core.exceptions import PermissionDenied
        from django.db import transaction
        from django.template.response import TemplateResponse
        from chemsapp.dilutions_import import import_dilutions_workbook

        if not self.has_change_permission(request):
            raise PermissionDenied

        stats = None
        error = None
        dry_run = True
        create_missing = False
        if request.method == 'POST':
            upload = request.FILES.get('xlsx_file')
            dry_run = bool(request.POST.get('dry_run'))
            create_missing = bool(request.POST.get('create_missing_variants'))
            if not upload:
                error = 'Choose an .xlsx file to upload.'
            else:
                try:
                    with transaction.atomic():
                        stats = import_dilutions_workbook(upload, create_missing_variants=create_missing)
                        if dry_run:
                            transaction.set_rollback(True)
                except Exception as e:
                    error = f'Import failed: {e}'
                if stats and not error:
                    verb = 'Dry run — nothing saved.' if dry_run else 'Import saved.'
                    messages.success(
                        request,
                        f"{verb} {len(stats['matched'])} variants matched, "
                        f"{stats['dilutions']} dilution rows, {len(stats['unmatched'])} unmatched SKUs.",
                    )

        context = {
            **self.admin_site.each_context(request),
            'title': 'Import dilutions spreadsheet',
            'opts': self.model._meta,
            'stats': stats,
            'error': error,
            'dry_run': dry_run,
            'create_missing_variants': create_missing,
        }
        return TemplateResponse(request, 'admin/chemsapp/applicationtype/import_dilutions.html', context)


class DilutionVariantInline(admin.TabularInline):
    model = DilutionVariant
    extra = 1


class PricingVariantAdmin(admin.ModelAdmin):
    """Per-customer prices. Customers with no pricing variant for a variant
    pay the recommended retail price of the variant."""
    form = PricingVariantForm
    search_fields = ['product_variant__product__name', 'product_variant__code', 'name']
    list_display = ['product_variant', 'name', 'price', 'min_quantity', 'customer_count']
    list_filter = ['product_variant__product']
    list_select_related = ['product_variant', 'product_variant__product']
    filter_horizontal = ['customers']

    def customer_count(self, obj):
        return obj.customers.count()
    customer_count.short_description = 'Customers'


class GroupPricingVariantAdmin(admin.ModelAdmin):
    """Per-group prices. A customer whose group has a price for a variant
    pays it, unless the customer has their own PricingVariant for the
    variant. A customer with neither pays the recommended retail price."""
    form = GroupPricingVariantForm
    search_fields = [
        'product_variant__product__name', 'product_variant__code',
        'customer_group__name', 'name']
    list_display = [
        'product_variant', 'customer_group', 'name', 'price', 'min_quantity']
    list_filter = ['customer_group', 'product_variant__product']
    list_select_related = [
        'product_variant', 'product_variant__product', 'customer_group']
    autocomplete_fields = ['product_variant', 'customer_group']


class ProductVariantAdmin(admin.ModelAdmin):
    """Standalone variant admin so dilution options can be edited
    (inlines can't nest inside ProductVariantInline on the product page)."""
    change_list_template = 'admin/chemsapp/productvariant/change_list.html'
    search_fields = ['code', 'product__name', 'barcode', 'carton_barcode', 'label_code']
    list_display = ['__str__', 'code', 'pack_size', 'recommended_retail_price',
                    'size_volume', 'label_code']
    list_select_related = ['product', 'size']
    inlines = [DilutionVariantInline]

    def size_volume(self, obj):
        return obj.size.volume_litres if obj.size else None
    size_volume.short_description = 'Size volume (L)'

    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                'import-variants/',
                self.admin_site.admin_view(self.import_variants_view),
                name='chemsapp_productvariant_import_variants',
            ),
        ]
        return custom_urls + urls

    def import_variants_view(self, request):
        """Upload the variants xlsx and create the missing ProductVariants
        (existing codes skipped, missing Sizes created)."""
        from django.core.exceptions import PermissionDenied
        from django.db import transaction
        from django.template.response import TemplateResponse
        from chemsapp.variants_import import import_variants_workbook

        if not self.has_add_permission(request):
            raise PermissionDenied

        stats = None
        error = None
        dry_run = True
        if request.method == 'POST':
            upload = request.FILES.get('xlsx_file')
            dry_run = bool(request.POST.get('dry_run'))
            if not upload:
                error = 'Choose an .xlsx file to upload.'
            else:
                try:
                    with transaction.atomic():
                        stats = import_variants_workbook(upload)
                        if dry_run:
                            transaction.set_rollback(True)
                except Exception as e:
                    error = f'Import failed: {e}'
                if stats and not error:
                    verb = 'Dry run — nothing saved.' if dry_run else 'Import saved.'
                    messages.success(
                        request,
                        f"{verb} {len(stats['created'])} variants created, "
                        f"{len(stats['skipped_existing'])} already existed, "
                        f"{len(stats['unknown_products'])} unknown products.",
                    )

        context = {
            **self.admin_site.each_context(request),
            'title': 'Import variants spreadsheet',
            'opts': self.model._meta,
            'stats': stats,
            'error': error,
            'dry_run': dry_run,
        }
        return TemplateResponse(request, 'admin/chemsapp/productvariant/import_variants.html', context)


#class ProductAddAdmin(ImportExportModelAdmin):
#    pass


#class ProductRemoveAdmin(ImportExportModelAdmin):
#    pass


class ProfileAdmin(ImportExportModelAdmin):
    list_display = ['user', 'profileType', 'businessName', 'phoneNumber', 'created_at']
    list_filter = ['profileType']
    search_fields = ['user__username', 'user__email', 'businessName', 'phoneNumber']
    autocomplete_fields = ['user']


class AppLeadSignupCodeAdmin(admin.ModelAdmin):
    list_display = ['email', 'first_name', 'last_name', 'business_name', 'consumed', 'expires_at', 'created_at']
    list_filter = ['consumed']
    search_fields = ['email', 'first_name', 'last_name', 'business_name']
    readonly_fields = ['password_hash']


class CategoryAdmin(ImportExportModelAdmin):
    form = ProductCategoryForm
    filter_horizontal = ['products', 'relatedCategory']

class PostAdmin(ImportExportModelAdmin):
    form = PostForm
    list_display = ['name', 'page', 'title', 'created_at']
    list_filter = ['page']
    search_fields = ['name', 'title', 'page']

    class Media:
        css = {
            'all': ('admin/css/changelists.css',)
        }

    def changelist_view(self, request, extra_context=None):
        """Add link to special posts view"""
        extra_context = extra_context or {}
        extra_context['special_posts_url'] = reverse('admin:chemsapp_post_special')
        return super().changelist_view(request, extra_context=extra_context)

    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path('special-posts/', self.admin_site.admin_view(self.special_posts_view), name='chemsapp_post_special'),
            path('special-posts/<int:post_id>/edit/', self.admin_site.admin_view(self.edit_special_post_view), name='chemsapp_post_special_edit'),
        ]
        return custom_urls + urls

    def special_posts_view(self, request):
        """View to display special posts grouped by page type"""
        # Define the special posts that must exist (case-insensitive filtering)
        home_posts = Post.objects.filter(page__iexact='Home').exclude(name__isnull=True).exclude(name='').order_by('name')
        about_posts = Post.objects.filter(page__iexact='About').exclude(name__isnull=True).exclude(name='').order_by('name')
        support_posts = Post.objects.filter(page__iexact='Support').exclude(name__isnull=True).exclude(name='').order_by('name')

        context = {
            'title': 'Manage Special Posts',
            'home_posts': home_posts,
            'about_posts': about_posts,
            'support_posts': support_posts,
            'site_header': self.admin_site.site_header,
            'site_title': self.admin_site.site_title,
            'has_permission': True,
        }
        return render(request, 'admin/chemsapp/post/special_posts.html', context)

    def edit_special_post_view(self, request, post_id):
        """View to edit a special post with readonly name field"""
        post = get_object_or_404(Post, pk=post_id)

        if request.method == 'POST':
            form = SpecialPostForm(request.POST, request.FILES, instance=post)
            if form.is_valid():
                form.save()
                messages.success(request, f'Post "{post.name}" updated successfully.')
                return redirect('admin:chemsapp_post_special')
        else:
            form = SpecialPostForm(instance=post)

        context = {
            'title': f'Edit Special Post: {post.name}',
            'form': form,
            'post': post,
            'opts': self.model._meta,
            'has_permission': True,
            'site_header': self.admin_site.site_header,
            'site_title': self.admin_site.site_title,
        }
        return render(request, 'admin/chemsapp/post/edit_special_post.html', context)

class MarketAdmin(ImportExportModelAdmin):
    filter_horizontal = ['products']

class ContactAdmin(ImportExportModelAdmin):
    def _created_at(self, obj):
        return obj.created_at.astimezone(pytz.timezone('Pacific/Auckland')).strftime('%c')
    list_display = ['nameFrom', 'emailFrom', 'distributorName', '_created_at']
    search_fields = ['nameFrom', 'emailFrom', 'companyName', 'distributorName']


class ConfigAdmin(ImportExportModelAdmin):
    read_only_fields = ('name', )

class SizeAdmin(ImportExportModelAdmin):
    list_display = ['name', 'desc', 'amount', 'volume_litres', 'isBag']
    list_editable = ['volume_litres']


class SectorSectionInline(admin.TabularInline):  # or admin.StackedInline
    model = MarketSectorSection
    extra = 1  # Number of empty forms to display
    fields = ('title', 'description', 'image', 'image_preview')
    readonly_fields = ('image_preview',)
    
    def image_preview(self, obj):
        if obj.image:
            return '<img src="%s" style="max-height: 100px; max-width: 100px;" />' % obj.image.url
        return "No image"
    image_preview.allow_tags = True
    image_preview.short_description = 'Preview'

class SectorAdmin(admin.ModelAdmin):
    inlines = [SectorSectionInline]

class NewsPostAdmin(ImportExportModelAdmin):
    pass


admin.site.register(SafetyWear, SafetyWearAdmin)
admin.site.register(Contact, ContactAdmin)


@admin.register(SdsSubscription)
class SdsSubscriptionAdmin(admin.ModelAdmin):
    list_display = ['email', 'name', 'company', 'product', 'distributor', 'business_type',
                    'created_at', 'unsubscribed_at', 'sent_count']
    list_filter = ['unsubscribed_at']
    search_fields = ['email', 'name', 'company', 'distributor', 'business_type', 'product__name']
    raw_id_fields = ['product', 'contact', 'last_sent_document']
    readonly_fields = ['token', 'created_at', 'updated_at', 'sent_count', 'last_sent_at']
admin.site.register(Size, SizeAdmin)
admin.site.register(Config, ConfigAdmin)
admin.site.register(Distributor, DistributorAdmin)
admin.site.register(Customer, CustomerAdmin)
admin.site.register(CustomerGroup, CustomerGroupAdmin)
admin.site.register(Product, ProductAdmin)
admin.site.register(ProductVariant, ProductVariantAdmin)
admin.site.register(PricingVariant, PricingVariantAdmin)
admin.site.register(GroupPricingVariant, GroupPricingVariantAdmin)
admin.site.register(ApplicationType, ApplicationTypeAdmin)
admin.site.register(Profile, ProfileAdmin)
admin.site.register(AppLeadSignupCode, AppLeadSignupCodeAdmin)
admin.site.register(ProductCategory, CategoryAdmin)
admin.site.register(Post, PostAdmin)
admin.site.register(NewsArticle, NewsPostAdmin)
admin.site.register(MarketCategory, MarketAdmin)
admin.site.register(MarketSector, SectorAdmin)
