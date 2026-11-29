"""Product dashboard: one screen to edit a product and everything under it.

The stock admin splits a product across a product page, a variant page and a
pricing page. This dashboard puts them on one page with five tabs, in the
shape of the quote dashboard in quotes/dashboard_views.py.
"""
import base64
import datetime
import json
import logging
import threading

import requests
from django.conf import settings
from django.contrib import messages
from django.forms import inlineformset_factory, modelform_factory
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils import timezone
from rest_framework.authtoken.models import Token

from .forms import GroupPricingVariantForm, PricingVariantForm
from .models import (
    Customer, CustomerGroup, DilutionVariant, GellerAISyncRun, GroupPricingVariant,
    PricingVariant, Product, ProductCategory, ProductEquivalency,
    ProductVariant,
)
from .serializers import ProductSyncSerializer
from .staff_api import (
    CUSTOMER_SEARCH_FIELDS, PRODUCT_SEARCH_FIELDS, error, form_data,
    form_errors_response, formset_errors_response, ok, search_q,
    staff_api, wants_json,
)

logger = logging.getLogger(__name__)

# Most rows a search returns. Categories are a short fixed list and ignore
# this when nothing is typed. Customers always apply it: the table grows.
SEARCH_LIMIT = 50

# The order the tabs show in, for the PRODUCT view. The first one is the tab
# a product opens on. Variants is not a tab: a variant is its own view, with
# no tabs, reached only from the sidebar. Prices and Dilutions moved into
# that view for the same reason — they are variant data, not product data.
TABS = [
    ('product', 'Product'),
    ('customers', 'Customers'),
    ('compliance', 'Compliance'),
    ('equivalents', 'Equivalents'),
]

# The tab a product opens on, and the one a bad ?tab= falls back to.
DEFAULT_TAB = TABS[0][0]

PRODUCT_FIELDS = [
    'name', 'brand', 'product_range', 'subheading', 'description', 'directions',
    'properties', 'bom', 'primaryImageLink', 'secondaryImageLink', 'public',
    'productCategory', 'subCategory', 'safetyWears',
]
COMPLIANCE_FIELDS = [
    'infoSheet', 'sdsSheet', 'application_sheet', 'mpi_approval',
    'mpi_approval_sheet', 'application', 'procedure',
]

# The documents shown as upload rows on the Compliance tab.
COMPLIANCE_DOCUMENTS = [
    ('infoSheet', 'Product Information Sheet'),
    ('sdsSheet', 'Safety Data Sheet'),
    ('application_sheet', 'Product Application Sheet'),
    ('mpi_approval_sheet', 'MPI Approval'),
]

ProductDetailsForm = modelform_factory(Product, fields=PRODUCT_FIELDS)
ProductComplianceForm = modelform_factory(Product, fields=COMPLIANCE_FIELDS)

# The fields of one variant. The bulk formset and the single-variant form
# share this list, so the two cannot drift apart.
VARIANT_FIELDS = [
    'code', 'size', 'pack_size', 'recommended_retail_price', 'barcode',
    'carton_barcode', 'label_code', 'description', 'image', 'label',
]

# The fields that a variant search looks at. This is the list that
# ProductVariantAdmin.search_fields uses, less the product name: the product
# query below already matches on that.
# Shortest search term that also lists variants. Below this the term
# matches too many products to show a variant under each one.
VARIANT_SEARCH_LENGTH = 4

VARIANT_SEARCH_FIELDS = [
    'code', 'barcode', 'carton_barcode', 'label_code', 'description',
    'size__name', 'product__name', 'product__productCode',
]

ProductVariantForm = modelform_factory(ProductVariant, fields=VARIANT_FIELDS)

VariantFormSet = inlineformset_factory(
    Product, ProductVariant, fields=VARIANT_FIELDS, extra=1, can_delete=True)

# fk_name is required: ProductEquivalency has two foreign keys to Product.
EquivalencyFormSet = inlineformset_factory(
    Product, ProductEquivalency, fk_name='product',
    fields=['equivalent_product', 'note'],
    extra=1, can_delete=True)

DilutionFormSet = inlineformset_factory(
    ProductVariant, DilutionVariant,
    fields=['application_type', 'value', 'note'],
    extra=1, can_delete=True)


def _dashboard_url(product_id=None, tab=None, search='', variant_id=None):
    """Back to the dashboard, on the same product, tab and variant."""
    url = reverse('product_dashboard')
    params = []
    if product_id:
        params.append(f'product={product_id}')
    if tab:
        params.append(f'tab={tab}')
    if variant_id:
        params.append(f'variant={variant_id}')
    if search:
        params.append(f'q={search}')
    return f'{url}?{"&".join(params)}' if params else url


def _search_products(search, always_expand=None):
    """The left list: one row for each product, with its variants under it.

    A row is {'product': product, 'variants': [variant, ...]}. With no search
    term every product shows and no variant shows: the list is a product
    list until the user types.

    A short search term also shows no variants. The first few characters of
    a word match too many products, and a variant under each one makes a
    list too long to read. From VARIANT_SEARCH_LENGTH characters the term is
    specific enough, and every product in the results shows all of its
    variants. The user can then click one without opening the product first.

    always_expand is the id of the product currently open in a variant view.
    A variant is only reachable from this list, so the product being worked
    on must show its variants regardless of the search — otherwise a short
    search could hide the one product the user needs a variant of.
    """
    products = Product.objects.prefetch_related('variants__size').order_by('name')
    show_variants = search and len(search) >= VARIANT_SEARCH_LENGTH

    if search:
        products = products.filter(search_q(search, PRODUCT_SEARCH_FIELDS)).distinct()

    rows = {product.pk: product for product in products}
    matched_variants_by_product = {}

    if show_variants:
        matched = (
            ProductVariant.objects
            .filter(search_q(search, VARIANT_SEARCH_FIELDS))
            .select_related('product')
            .order_by('code')
        )
        for variant in matched:
            matched_variants_by_product.setdefault(variant.product_id, []).append(variant)

        # A product that only a variant matched is not in `rows` yet.
        missing = set(matched_variants_by_product) - set(rows)
        if missing:
            extra = (Product.objects
                     .prefetch_related('variants__size')
                     .filter(pk__in=missing))
            for product in extra:
                rows[product.pk] = product

    if always_expand and always_expand not in rows:
        extra_product = (
            Product.objects.prefetch_related('variants__size')
            .filter(pk=always_expand).first())
        if extra_product:
            rows[always_expand] = extra_product

    def variants_for(product):
        if product.pk == always_expand or show_variants:
            # Every product in the results lists all of its variants, not
            # only the ones that matched. The prefetch already holds them.
            return list(product.variants.all())
        return []

    return [
        {'product': product, 'variants': variants_for(product)}
        for product in sorted(rows.values(), key=lambda p: p.name)
    ]


def _focus_variant(product, variant_id):
    """The variant the page shows on its own, with no tabs, or None.

    The sidebar is what picks a product or a variant now, so only an
    explicit, valid ?variant= puts the page in variant mode. An id that
    belongs to another product is ignored, as an unknown id is — the page
    then shows the product, not a variant it was not asked for.
    """
    if not variant_id:
        return None
    for variant in product.variants.all():
        if str(variant.pk) == str(variant_id):
            return variant
    return None


def _selected_product(product_id):
    """The product with everything the editor shows, or None.

    An unknown id is not an error. The page then shows the list with no
    product selected, as the quote dashboard does.
    """
    if not product_id:
        return None
    try:
        return (
            Product.objects
            .prefetch_related(
                'variants__size',
                'variants__dilutions__application_type',
                'variants__pricing_variants__customers',
                'variants__group_pricing_variants__customer_group',
                'equivalents__equivalent_product',
                'customers__user',
                'productCategory',
                'subCategory',
                'safetyWears',
            )
            .get(pk=product_id)
        )
    except (Product.DoesNotExist, ValueError):
        return None


@staff_api
def product_dashboard(request):
    """Product list on the left. The right side is one of three things:
    nothing selected, a product with its tabs, or one variant with no tabs.

    The sidebar is what switches between a product and a variant — there is
    no tab for it. Selecting a variant replaces the whole right side with
    that variant alone: its fields, its price, its dilutions. Selecting a
    product shows the product's own tabs, none of which are variant data.
    """
    search = request.GET.get('q', '').strip()
    active_tab = request.GET.get('tab', DEFAULT_TAB)
    if active_tab not in dict(TABS):
        active_tab = DEFAULT_TAB

    product = _selected_product(request.GET.get('product', ''))

    is_new_variant = request.GET.get('new') == '1'
    focus_variant = None
    if product is not None and not is_new_variant:
        focus_variant = _focus_variant(product, request.GET.get('variant', ''))

    # True when the right side must show one variant alone, with no tabs.
    # A plain Python bool, not a template expression: Django's {% if %} has
    # no parentheses, so `product and (focus_variant or is_new_variant)`
    # cannot be written correctly in the template.
    showing_variant = product is not None and (focus_variant is not None or is_new_variant)

    # The open product's own variants always show in the sidebar, however
    # short the search — it is the one product the user is working on,
    # whether that shows as its tabs or as one of its variants, so a variant
    # of it must stay one click away either way.
    open_product_id = product.pk if product is not None else None
    product_rows = _search_products(search, always_expand=open_product_id)

    context = {
        'product_rows': product_rows,
        'product': product,
        'search': search,
        'tabs': TABS,
        'active_tab': active_tab,
        'is_new_variant': is_new_variant,
        'focus_variant': focus_variant,
        'showing_variant': showing_variant,
    }

    if product is not None and not showing_variant:
        # The product view. A variant is never shown here — Prices and
        # Dilutions moved into the variant's own view, and Variants is not
        # a tab any more.
        context['details_form'] = ProductDetailsForm(instance=product)
        context['compliance_form'] = ProductComplianceForm(instance=product)
        context['equivalency_formset'] = EquivalencyFormSet(instance=product)
        context['compliance_documents'] = [
            {'field': context['compliance_form'][name], 'label': label,
             'file': getattr(product, name)}
            for name, label in COMPLIANCE_DOCUMENTS
        ]
        # The search pickers render the current selection as chips. Give them
        # the id and the name, because the widget value holds only ids.
        context['selected_safety_wears'] = set(
            product.safetyWears.values_list('pk', flat=True))
        context['picker_selected'] = json.dumps({
            'productCategory': [
                {'id': c.pk, 'name': c.name} for c in product.productCategory.all()],
            'subCategory': [
                {'id': c.pk, 'name': c.name} for c in product.subCategory.all()],
        })
        # The equivalent-product picker for each formset row needs the id and
        # name of the product already chosen there, keyed by the row's
        # prefix, because the widget value holds only the id.
        context['equivalent_picker_selected'] = json.dumps({
            form.prefix: (
                {'id': form.instance.equivalent_product_id,
                 'name': form.instance.equivalent_product.name}
                if form.instance.equivalent_product_id else None)
            for form in context['equivalency_formset']
        })

    if showing_variant:
        # The variant view: one variant, full width, no tabs.
        context['focus_form'] = ProductVariantForm(instance=focus_variant)
        context['focus_dilution_formset'] = DilutionFormSet(
            instance=focus_variant,
            prefix=f'dilution-{focus_variant.pk}') if focus_variant else None
        # Customer prices and group prices for the focused variant. A new
        # variant has none yet — it has no pk to hang a price off until it
        # is first saved.
        context['pricing_form'] = PricingVariantForm(
            initial={'product_variant': focus_variant}) if focus_variant else None
        context['group_pricing_form'] = GroupPricingVariantForm(
            initial={'product_variant': focus_variant}) if focus_variant else None
        context['all_groups'] = CustomerGroup.objects.order_by('name')

    return TemplateResponse(request, 'chemsapp/product_dashboard.html', context)


@staff_api
def save_product_details(request, product_id):
    """Save the Product tab."""
    product = get_object_or_404(Product, pk=product_id)
    if request.method != 'POST':
        return redirect(_dashboard_url(product.pk, 'product'))

    form = ProductDetailsForm(form_data(request), request.FILES, instance=product)
    if not form.is_valid():
        if wants_json(request):
            return form_errors_response(form)
        messages.error(request, f'The details did not save: {form.errors.as_text()}')
        return redirect(_dashboard_url(product.pk, 'product'))

    form.save()
    if wants_json(request):
        return ok({'id': product.pk})
    messages.success(request, f'Saved the details of {product.name}.')
    return redirect(_dashboard_url(product.pk, 'product'))


@staff_api
def save_product_compliance(request, product_id):
    """Save the Compliance tab: the documents and the usage text."""
    product = get_object_or_404(Product, pk=product_id)
    if request.method != 'POST':
        return redirect(_dashboard_url(product.pk, 'compliance'))

    form = ProductComplianceForm(form_data(request), request.FILES, instance=product)
    if not form.is_valid():
        if wants_json(request):
            return form_errors_response(form)
        messages.error(request, f'The documents did not save: {form.errors.as_text()}')
        return redirect(_dashboard_url(product.pk, 'compliance'))

    form.save()
    if wants_json(request):
        return ok({'id': product.pk})
    messages.success(request, f'Saved the documents of {product.name}.')
    return redirect(_dashboard_url(product.pk, 'compliance'))


@staff_api
def save_variants(request, product_id):
    """Save the Variants table: add, edit and remove rows together."""
    product = get_object_or_404(Product, pk=product_id)
    if request.method != 'POST':
        return redirect(_dashboard_url(product.pk, 'variants'))

    formset = VariantFormSet(form_data(request), request.FILES, instance=product)
    if not formset.is_valid():
        if wants_json(request):
            return formset_errors_response(formset, 'The variants did not save.')
        messages.error(request, f'The variants did not save: {formset.errors}')
        return redirect(_dashboard_url(product.pk, 'variants'))

    formset.save()
    if wants_json(request):
        return ok({'id': product.pk})
    messages.success(request, f'Saved the variants of {product.name}.')
    return redirect(_dashboard_url(product.pk, 'variants'))


def _variant_json(variant):
    """One variant as the row data the Variants tab shows."""
    return {
        'id': variant.pk,
        'code': variant.code or '',
        'size': str(variant.size) if variant.size else '',
        'pack_size': variant.pack_size,
        'price': str(variant.recommended_retail_price)
        if variant.recommended_retail_price is not None else '',
        'image_url': variant.image.url if variant.image else '',
    }


def _is_ajax(request):
    """True when the focus pane posted by fetch, not as a plain form.

    The SPA also wants JSON back, by the Accept header rather than this
    header, so it takes the same branch as the old fetch-based focus pane.
    """
    return request.headers.get('X-Requested-With') == 'XMLHttpRequest' or wants_json(request)


def _save_variant_form(request, instance, product):
    """Validate and save one variant.

    The focus pane posts by fetch and stays on the page, so the answer holds
    the new row data on success and the field errors on failure. With no
    JavaScript the same form posts normally. A browser must then get the
    page back, not raw JSON, so this redirects to the Variants tab.
    """
    form = ProductVariantForm(form_data(request), request.FILES, instance=instance)
    if not form.is_valid():
        if not _is_ajax(request):
            messages.error(
                request, f'The variant did not save: {form.errors.as_text()}')
            return redirect(_dashboard_url(
                product.pk, 'variants',
                variant_id=instance.pk if instance else None))
        if wants_json(request):
            return form_errors_response(form)
        return JsonResponse(
            {'ok': False, 'errors': form.errors.get_json_data(escape_html=True)},
            status=400)

    variant = form.save(commit=False)
    variant.product = product
    variant.save()
    form.save_m2m()

    if not _is_ajax(request):
        messages.success(request, 'Saved the variant.')
        return redirect(_dashboard_url(product.pk, 'variants', variant_id=variant.pk))
    if wants_json(request):
        return ok(_variant_json(variant))
    return JsonResponse({'ok': True, 'variant': _variant_json(variant)})


@staff_api
def save_one_variant(request, variant_id):
    """Save the variant in the focus pane of the Variants tab."""
    variant = get_object_or_404(ProductVariant, pk=variant_id)
    if request.method != 'POST':
        return redirect(_dashboard_url(variant.product_id, 'variants',
                                       variant_id=variant.pk))
    return _save_variant_form(request, variant, variant.product)


@staff_api
def create_variant(request, product_id):
    """Add one variant to this product, from the empty focus pane."""
    product = get_object_or_404(Product, pk=product_id)
    if request.method != 'POST':
        return redirect(_dashboard_url(product.pk, 'variants'))
    return _save_variant_form(request, None, product)


@staff_api
def delete_variant(request, variant_id):
    """Remove one variant from the Variants tab."""
    variant = get_object_or_404(ProductVariant, pk=variant_id)
    product_id = variant.product_id
    variant_pk = variant.pk
    if request.method == 'POST':
        variant.delete()
        if wants_json(request):
            return ok({'id': variant_pk})
        messages.success(request, 'Removed the variant.')
    return redirect(_dashboard_url(product_id, 'variants'))


@staff_api
def save_equivalents(request, product_id):
    """Save the Equivalents tab: products that do the same job."""
    product = get_object_or_404(Product, pk=product_id)
    if request.method != 'POST':
        return redirect(_dashboard_url(product.pk, 'equivalents'))

    formset = EquivalencyFormSet(form_data(request), instance=product)
    if not formset.is_valid():
        if wants_json(request):
            return formset_errors_response(formset, 'The equivalents did not save.')
        messages.error(request, f'The equivalents did not save: {formset.errors}')
        return redirect(_dashboard_url(product.pk, 'equivalents'))

    formset.save()
    if wants_json(request):
        return ok({'id': product.pk})
    messages.success(request, f'Saved the equivalents of {product.name}.')
    return redirect(_dashboard_url(product.pk, 'equivalents'))


@staff_api
def save_dilutions(request, variant_id):
    """Save the dilution rows of one variant."""
    variant = get_object_or_404(ProductVariant, pk=variant_id)
    if request.method != 'POST':
        return redirect(_dashboard_url(variant.product_id, 'dilutions'))

    formset = DilutionFormSet(
        form_data(request), instance=variant, prefix=f'dilution-{variant.pk}')
    if not formset.is_valid():
        if wants_json(request):
            return formset_errors_response(formset, 'The dilutions did not save.')
        messages.error(request, f'The dilutions did not save: {formset.errors}')
        return redirect(_dashboard_url(variant.product_id, 'dilutions'))

    formset.save()
    if wants_json(request):
        return ok({'id': variant.pk})
    messages.success(request, f'Saved the dilutions of {variant}.')
    return redirect(_dashboard_url(variant.product_id, 'dilutions'))


@staff_api
def add_product_customer(request, product_id):
    """Link one customer to this product, from the Customers tab."""
    product = get_object_or_404(Product, pk=product_id)
    if request.method != 'POST':
        return redirect(_dashboard_url(product.pk, 'customers'))

    # The picker allows more than one chip before saving, so read them all.
    # A QueryDict needs getlist(); a JSON body already gives a list (or one
    # bare id, from a client that posts a single value) under the same key.
    posted = form_data(request)
    if hasattr(posted, 'getlist'):
        customer_ids = posted.getlist('customer')
    else:
        customer_ids = posted.get('customer', [])
        if not isinstance(customer_ids, list):
            customer_ids = [customer_ids]
    customers = Customer.objects.filter(pk__in=customer_ids)
    if not customers:
        if wants_json(request):
            return error('Select a customer first.')
        messages.error(request, 'Select a customer first.')
        return redirect(_dashboard_url(product.pk, 'customers'))

    added = []
    for customer in customers:
        # add() on a many-to-many ignores a row that is already there, so a
        # repeat cannot create a duplicate.
        customer.products.add(product)
        added.append(customer.businessName or customer.user.username)
    if wants_json(request):
        return ok({'id': product.pk})
    messages.success(request, 'Added {} to {}.'.format(', '.join(added), product.name))
    return redirect(_dashboard_url(product.pk, 'customers'))


@staff_api
def remove_product_customer(request, product_id, customer_id):
    """Unlink one customer from this product."""
    product = get_object_or_404(Product, pk=product_id)
    if request.method == 'POST':
        customer = get_object_or_404(Customer, pk=customer_id)
        customer.products.remove(product)
        if wants_json(request):
            return ok({'id': customer.pk})
        messages.success(
            request, f'Removed {customer.businessName} from {product.name}.')
    return redirect(_dashboard_url(product.pk, 'customers'))


@staff_api
def customer_search(request):
    """Customers matching ?q=, for the "add customer" box on the Prices tab.

    Customers that already have a price for ?exclude_priced_variant= are left
    out. The form rejects them anyway, so offering them would only produce an
    error.
    """
    search = request.GET.get('q', '').strip()
    customers = Customer.objects.select_related('user')

    # ?exclude_priced_variant=<variant id> leaves out customers that already
    # have a price for that variant. ?exclude_linked=<product id> leaves out
    # those already linked to that product. Each picker asks for the one it
    # needs.
    priced_for = request.GET.get('exclude_priced_variant', '')
    if priced_for:
        customers = customers.exclude(pricing_variants__product_variant_id=priced_for)

    linked_to = request.GET.get('exclude_linked', '')
    if linked_to:
        customers = customers.exclude(products__id=linked_to)

    if search:
        customers = customers.filter(search_q(search, CUSTOMER_SEARCH_FIELDS))

    # ?distributor=<id> narrows to the customers that distributor serves,
    # for a customer filter that sits beside a distributor filter.
    distributor = request.GET.get('distributor', '')
    if distributor.isdigit():
        customers = customers.filter(distributors__id=int(distributor))

    customers = customers.distinct().order_by('businessName')[:SEARCH_LIMIT]
    results = [
        {'id': customer.pk,
         'name': customer.businessName or customer.user.get_full_name() or customer.user.username,
         'detail': customer.user.email}
        for customer in customers
    ]
    return JsonResponse({'results': results})


@staff_api
def product_list(request):
    """The rows of the left list, for the search box.

    This answers with HTML, not JSON. The page and the live search render the
    same include, so a row cannot look one way on load and another way after
    a search.
    """
    search = request.GET.get('q', '').strip()
    active_tab = request.GET.get('tab', DEFAULT_TAB)
    if active_tab not in dict(TABS):
        active_tab = DEFAULT_TAB

    product = _selected_product(request.GET.get('product', ''))
    is_new_variant = request.GET.get('new') == '1'
    focus_variant = None
    if product is not None and not is_new_variant:
        focus_variant = _focus_variant(product, request.GET.get('variant', ''))

    showing_variant = product is not None and (focus_variant is not None or is_new_variant)
    open_product_id = product.pk if product is not None else None

    return TemplateResponse(request, 'chemsapp/_product_list.html', {
        'product_rows': _search_products(search, always_expand=open_product_id),
        'product': product,
        'focus_variant': focus_variant,
        'is_new_variant': is_new_variant,
        'showing_variant': showing_variant,
        'search': search,
        'active_tab': active_tab,
    })


@staff_api
def category_search(request):
    """Product categories matching ?q=, for the search-and-add pickers.

    With no search term this returns every category. The list is short and
    fixed, so staff can browse it without typing.
    """
    search = request.GET.get('q', '').strip()
    categories = ProductCategory.objects.order_by('name')
    if search:
        categories = categories.filter(search_q(search, ('name',)))[:SEARCH_LIMIT]

    results = [
        {'id': category.pk, 'name': category.name, 'detail': ''}
        for category in categories
    ]
    return JsonResponse({'results': results})


@staff_api
def product_search(request):
    """Products matching ?q=, for the "equivalent product" picker.

    ?exclude=<product id> leaves out that product, so a product cannot be
    set as its own equivalent.
    """
    search = request.GET.get('q', '').strip()
    products = Product.objects.order_by('name')

    exclude_id = request.GET.get('exclude', '')
    if exclude_id:
        products = products.exclude(pk=exclude_id)

    if search:
        products = products.filter(search_q(search, PRODUCT_SEARCH_FIELDS))

    products = products[:SEARCH_LIMIT]
    results = [
        {'id': product.pk, 'name': product.name, 'detail': product.productCode}
        for product in products
    ]
    return JsonResponse({'results': results})


@staff_api
def save_pricing_variant(request, variant_id):
    """Add or edit one customer price, from the Variants tab focus pane.

    PricingVariantForm refuses to give one customer two prices for the same
    variant. That rule holds here too.
    """
    variant = get_object_or_404(ProductVariant, pk=variant_id)
    if request.method != 'POST':
        return redirect(_dashboard_url(variant.product_id, 'variants', variant_id=variant.pk))

    posted = form_data(request)
    pricing_variant = None
    pricing_variant_id = posted.get('pricing_variant_id')
    if pricing_variant_id:
        pricing_variant = get_object_or_404(
            PricingVariant, pk=pricing_variant_id, product_variant=variant)

    form = PricingVariantForm(posted, instance=pricing_variant)
    if not form.is_valid():
        if wants_json(request):
            return form_errors_response(form)
        messages.error(request, f'The price did not save: {form.errors.as_text()}')
        return redirect(_dashboard_url(variant.product_id, 'variants', variant_id=variant.pk))

    form.save()
    if wants_json(request):
        return ok({'id': variant.pk})
    messages.success(request, 'Saved the price.')
    return redirect(_dashboard_url(variant.product_id, 'variants', variant_id=variant.pk))


@staff_api
def delete_pricing_variant(request, pricing_variant_id):
    """Remove one price from the Variants tab focus pane."""
    pricing_variant = get_object_or_404(PricingVariant, pk=pricing_variant_id)
    variant = pricing_variant.product_variant
    if request.method == 'POST':
        pricing_variant_pk = pricing_variant.pk
        pricing_variant.delete()
        if wants_json(request):
            return ok({'id': pricing_variant_pk})
        messages.success(request, 'Removed the price.')
    return redirect(_dashboard_url(variant.product_id, 'variants', variant_id=variant.pk))


@staff_api
def save_group_pricing_variant(request, variant_id):
    """Add or edit one group price, from the variant focus pane.

    GroupPricingVariantForm refuses to give one group two prices for the
    same variant. That rule holds here too.
    """
    variant = get_object_or_404(ProductVariant, pk=variant_id)
    if request.method != 'POST':
        return redirect(_dashboard_url(variant.product_id, 'variants', variant_id=variant.pk))

    posted = form_data(request)
    group_pricing_variant = None
    group_pricing_variant_id = posted.get('group_pricing_variant_id')
    if group_pricing_variant_id:
        group_pricing_variant = get_object_or_404(
            GroupPricingVariant, pk=group_pricing_variant_id, product_variant=variant)

    form = GroupPricingVariantForm(posted, instance=group_pricing_variant)
    if not form.is_valid():
        if wants_json(request):
            return form_errors_response(form)
        messages.error(request, f'The group price did not save: {form.errors.as_text()}')
        return redirect(_dashboard_url(variant.product_id, 'variants', variant_id=variant.pk))

    form.save()
    if wants_json(request):
        return ok({'id': variant.pk})
    messages.success(request, 'Saved the group price.')
    return redirect(_dashboard_url(variant.product_id, 'variants', variant_id=variant.pk))


@staff_api
def delete_group_pricing_variant(request, group_pricing_variant_id):
    """Remove one group price from the variant focus pane."""
    group_pricing_variant = get_object_or_404(
        GroupPricingVariant, pk=group_pricing_variant_id)
    variant = group_pricing_variant.product_variant
    if request.method == 'POST':
        group_pricing_variant_pk = group_pricing_variant.pk
        group_pricing_variant.delete()
        if wants_json(request):
            return ok({'id': group_pricing_variant_pk})
        messages.success(request, 'Removed the group price.')
    return redirect(_dashboard_url(variant.product_id, 'variants', variant_id=variant.pk))


def _sync_product_to_geller_ai(product, user, include_pdfs, timeout=None):
    """Push one product's data into geller_ai's real-time ingest endpoint.

    Returns the parsed JSON response on success. Raises requests.Timeout or
    requests.RequestException on failure — callers decide how to surface
    that (the dashboard button must not swallow it: syncing is the whole
    point of the click, unlike the best-effort OnePageCRM integration).

    The payload is built from ProductSyncSerializer, which is a hand-written
    allowlist that never includes pricing — see that serializer's docstring.
    Do not extend this function to pull in PricingVariant/GroupPricingVariant
    or chemsapp.pricing.resolve_price.
    """
    detail = ProductSyncSerializer(product).data

    payload = {'detail': detail, 'include_pdfs': include_pdfs}
    if include_pdfs:
        # A FieldFile can be truthy (a name is set) while the file itself is
        # missing from storage — a stale reference to a deleted upload. Skip
        # that one file rather than failing the whole product's sync over it.
        if product.infoSheet:
            try:
                with product.infoSheet.open('rb') as f:
                    payload['info_sheet_b64'] = base64.b64encode(f.read()).decode('ascii')
            except (FileNotFoundError, OSError) as e:
                logger.warning(
                    'infoSheet missing from storage for product %s: %s', product.pk, e)
        if product.sdsSheet:
            try:
                with product.sdsSheet.open('rb') as f:
                    payload['sds_b64'] = base64.b64encode(f.read()).decode('ascii')
            except (FileNotFoundError, OSError) as e:
                logger.warning(
                    'sdsSheet missing from storage for product %s: %s', product.pk, e)

    token, _ = Token.objects.get_or_create(user=user)
    response = requests.post(
        f"{settings.GELLER_AI_ENDPOINT}/ingest/product/{product.pk}",
        json=payload,
        headers={'Authorization': f'Token {token.key}'},
        timeout=timeout or settings.GELLER_AI_SYNC_TIMEOUT,
    )
    response.raise_for_status()
    return response.json()


def _geller_products():
    """The products that the bulk sync and the reset send to Geller AI.

    Only the Geller brand. The other brands in Product are old competitor
    rows. The competitor data now comes from the competitors app.
    """
    return Product.objects.filter(brand='Geller').order_by('pk')


def _sync_error(message, status):
    """A Geller AI sync failure.

    The old template reads ``error``; the admin app reads ``detail``, like
    every other endpoint. Both carry the same message.
    """
    return JsonResponse(
        {'ok': False, 'error': message, 'detail': message}, status=status)


@staff_api
def sync_product_to_geller_ai(request, product_id):
    """Push one product's current data into geller_ai's search index.

    Unlike the other dashboard actions this is AJAX-only: there is no
    plain-form fallback, since the button always posts by fetch.
    """
    product = get_object_or_404(Product, pk=product_id)
    if request.method != 'POST':
        return _sync_error('POST required', 405)

    include_pdfs = str(form_data(request).get('include_pdfs')).lower() == 'true'

    try:
        data = _sync_product_to_geller_ai(product, request.user, include_pdfs)
    except requests.Timeout:
        logger.warning('Geller AI sync timed out for product %s', product.pk)
        return _sync_error('Geller AI timed out. Try again.', 504)
    except requests.HTTPError as e:
        code = e.response.status_code if e.response is not None else '?'
        logger.warning('Geller AI refused product %s: %s', product.pk, e)
        return _sync_error(f'Geller AI refused the sync (HTTP {code}).', 502)
    except requests.RequestException as e:
        logger.warning('Geller AI sync failed for product %s: %s', product.pk, e)
        return _sync_error('Could not reach Geller AI.', 502)

    return JsonResponse(data)


def _run_bulk_sync(run_id, user_id):
    """Background thread body: sync every product, one at a time.

    Deliberately does NOT touch competitor/knowledge/training/catalogue
    data — those only come from geller_ai's local batch pipeline. This
    loops over chemsapp.Product only, reusing the same per-product
    function and payload shape (and therefore the same price-free
    guarantee) as the single-product button.

    Progress is written to a GellerAISyncRun row rather than kept in
    memory — gunicorn runs several worker processes (see Dockerfile), so
    a run started on one worker and polled from another cannot share an
    in-memory dict. Only this one background thread ever writes this row,
    so there is no write concurrency to worry about, only reads from
    other workers' status-poll requests.
    """
    from django.contrib.auth.models import User
    run = GellerAISyncRun.objects.get(pk=run_id)
    user = User.objects.get(pk=user_id)
    product_ids = list(_geller_products().values_list('pk', flat=True))
    run.total = len(product_ids)
    run.save(update_fields=['total'])

    for product_id in product_ids:
        try:
            product = Product.objects.get(pk=product_id)
            _sync_product_to_geller_ai(product, user, run.include_pdfs)
            run.succeeded += 1
        except Exception as e:
            run.failed += 1
            run.errors.append(f'{product_id}: {e}')
            logger.warning('Bulk Geller AI sync failed for product %s: %s', product_id, e)
        run.processed += 1
        run.save(update_fields=['processed', 'succeeded', 'failed', 'errors'])

    run.done = True
    run.save(update_fields=['done'])


@staff_api
def sync_all_products_to_geller_ai(request):
    """Start a background sync of every Geller product (not competitor/knowledge data).

    Returns a run id immediately; the page polls sync_all_products_status
    for progress. Nothing stops a second concurrent run from being
    started server-side — the button disables itself client-side while a
    run is in progress, which is enough for this low-traffic internal tool.
    """
    if request.method != 'POST':
        return _sync_error('POST required', 405)

    include_pdfs = str(form_data(request).get('include_pdfs')).lower() == 'true'
    run = GellerAISyncRun.objects.create(started_by=request.user, include_pdfs=include_pdfs)

    thread = threading.Thread(
        target=_run_bulk_sync, args=(run.pk, request.user.pk), daemon=True)
    thread.start()

    return JsonResponse({'ok': True, 'run_id': str(run.pk)})


@staff_api
def sync_all_products_status(request, run_id):
    try:
        run = GellerAISyncRun.objects.get(pk=run_id)
    except GellerAISyncRun.DoesNotExist:
        return _sync_error('Unknown run id', 404)
    return JsonResponse({
        'ok': True,
        'total': run.total,
        'processed': run.processed,
        'succeeded': run.succeeded,
        'failed': run.failed,
        'done': run.done,
        'kind': run.kind,
        'phase': run.phase,
        'errors': run.errors[-10:],
    })


# A bulk sync calls the AI one product at a time. The AI reads the PDFs and
# embeds them on its CPU, so one product with many PDFs can take minutes.
RESET_ITEM_TIMEOUT = 300
RESET_KNOWLEDGE_TIMEOUT = 900
# A run with no progress for this time is stale (its thread stopped, for
# example because of a deploy). Then a new reset can start.
RESET_STALE_AFTER = datetime.timedelta(minutes=10)
MAX_RUN_ERRORS = 200


def _ai_post(path, body, user, timeout):
    token, _ = Token.objects.get_or_create(user=user)
    response = requests.post(
        f"{settings.GELLER_AI_ENDPOINT}{path}", json=body,
        headers={'Authorization': f'Token {token.key}'}, timeout=timeout)
    response.raise_for_status()
    data = response.json()
    if not data.get('ok'):
        raise RuntimeError(data.get('error') or 'Geller AI returned ok=false')
    return data


def _record_error(run, message):
    if len(run.errors) < MAX_RUN_ERRORS:
        run.errors.append(message)


def _run_reset(run_id, user_id):
    """Background thread body of "Reset Geller AI".

    Phases, in sequence:
      reset       erase the whole AI index
      knowledge   the AI loads its knowledge, training and catalogue files again
      products    every Geller product, with its PDFs
      competitors every competitor product, with its latest SDS and PI files
    If the reset or the knowledge phase fails, the run stops. A failure of
    one product is recorded, and the run continues.
    """
    from django.contrib.auth.models import User
    from competitors.ai_sync import competitor_queryset, sync_competitor_to_geller_ai

    run = GellerAISyncRun.objects.get(pk=run_id)
    user = User.objects.get(pk=user_id)
    product_ids = list(_geller_products().values_list('pk', flat=True))
    competitors = competitor_queryset()
    competitor_ids = list(competitors.values_list('pk', flat=True))
    run.total = len(product_ids) + len(competitor_ids)
    run.save(update_fields=['total', 'updated_at'])

    def set_phase(phase):
        run.phase = phase
        run.save(update_fields=['phase', 'updated_at'])

    try:
        set_phase('reset')
        _ai_post('/ingest/reset', {'confirm': 'RESET'}, user, timeout=120)
        set_phase('knowledge')
        _ai_post('/ingest/knowledge', {}, user, timeout=RESET_KNOWLEDGE_TIMEOUT)
    except Exception as e:
        logger.warning('Geller AI reset failed in phase %s: %s', run.phase, e)
        _record_error(run, f'{run.phase}: {e}')
        run.phase = 'failed'
        run.done = True
        run.save(update_fields=['errors', 'phase', 'done', 'updated_at'])
        return

    def sync_each(ids, load, sync, label):
        for item_id in ids:
            try:
                sync(load(item_id), user, True, timeout=RESET_ITEM_TIMEOUT)
                run.succeeded += 1
            except Exception as e:
                run.failed += 1
                _record_error(run, f'{label} {item_id}: {e}')
                logger.warning('Geller AI reset: %s %s failed: %s', label, item_id, e)
            run.processed += 1
            run.save(update_fields=['processed', 'succeeded', 'failed', 'errors', 'updated_at'])

    set_phase('products')
    sync_each(product_ids, lambda pk: Product.objects.get(pk=pk),
              _sync_product_to_geller_ai, 'product')
    set_phase('competitors')
    sync_each(competitor_ids, lambda pk: competitors.get(pk=pk),
              sync_competitor_to_geller_ai, 'competitor')

    run.phase = 'done'
    run.done = True
    run.save(update_fields=['phase', 'done', 'updated_at'])


@staff_api
def reset_geller_ai(request):
    """Start "Reset Geller AI": erase the AI index and load everything again.

    The body must have ``confirm: "RESET"``. A second reset is refused while
    a run is in progress and not stale. Returns a run id. The admin app polls
    sync_all_products_status with it.
    """
    if request.method != 'POST':
        return _sync_error('POST required', 405)
    if form_data(request).get('confirm') != 'RESET':
        return _sync_error('Send confirm: "RESET" to reset Geller AI.', 400)

    fresh = timezone.now() - RESET_STALE_AFTER
    busy = GellerAISyncRun.objects.filter(done=False, updated_at__gte=fresh).first()
    if busy:
        return JsonResponse({
            'ok': False, 'run_id': str(busy.pk),
            'error': 'A Geller AI sync is in progress.',
            'detail': 'A Geller AI sync is in progress.',
        }, status=409)

    run = GellerAISyncRun.objects.create(
        started_by=request.user, kind=GellerAISyncRun.RESET, include_pdfs=True, phase='starting')
    threading.Thread(target=_run_reset, args=(run.pk, request.user.pk), daemon=True).start()
    return JsonResponse({'ok': True, 'run_id': str(run.pk)})
