import logging
import random
import string
from django.views.decorators.cache import cache_control
from django.forms import ValidationError
from django.http import HttpResponse, StreamingHttpResponse, JsonResponse, Http404
from django.template.loader import render_to_string
from django.shortcuts import get_object_or_404
from django.views.decorators.csrf import csrf_exempt
from django.conf import settings
from django.db import transaction
from postmarker.core import PostmarkClient
import os
import threading
from PIL import Image, ImageCms
import io

MAX_DIM = 1200
JPEG_QUALITY = 80


def _prepare_image(img, fmt):
    """
    Convert color mode to RGB if needed and downscale to fit MAX_DIM.
    Uses ICC profile for accurate CMYK-to-RGB conversion when available.
    Returns (img, changed) where changed is True if the image was modified.
    """
    changed = False

    if img.mode == 'CMYK':
        icc_profile = img.info.get('icc_profile')
        if icc_profile:
            src_profile = ImageCms.ImageCmsProfile(io.BytesIO(icc_profile))
            dst_profile = ImageCms.createProfile('sRGB')
            img = ImageCms.profileToProfile(img, src_profile, dst_profile, outputMode='RGB')
        else:
            img = img.convert('RGB')
        changed = True
    elif fmt == 'JPEG' and img.mode != 'RGB':
        img = img.convert('RGB')
        changed = True
    elif img.mode in ('P', 'LA', 'PA'):
        img = img.convert('RGBA' if fmt == 'PNG' else 'RGB')
        changed = True

    if img.width > MAX_DIM or img.height > MAX_DIM:
        img.thumbnail((MAX_DIM, MAX_DIM), Image.BILINEAR)
        changed = True

    return img, changed


def downscale_image(file_path):
    """
    Resize image at file_path in-place to fit within MAX_DIM x MAX_DIM.
    Only processes JPEG and PNG files; skips everything else.
    Returns True if the file was changed, False otherwise.
    """
    ext = os.path.splitext(file_path)[1].lower()
    if ext not in {'.jpg', '.jpeg', '.png'}:
        return False
    try:
        with Image.open(file_path) as img:
            orig_fmt = img.format  # 'JPEG', 'PNG', etc.
            img, changed = _prepare_image(img, orig_fmt)
            if not changed:
                return False

            save_kwargs = {}
            if orig_fmt == 'JPEG':
                save_kwargs = {'quality': JPEG_QUALITY, 'optimize': True}
            img.save(file_path, orig_fmt, **save_kwargs)
            return True

    except Exception:
        # Not an image or unreadable — leave it alone
        return False

import requests
from chemsapp.serializers import ProductSerializer, CustomerSerializer, SafetyWearSerializer, \
    ProductMapSerializer, UserSerializer, CustomerSheetSerializer, DistributorSerializer, PublicProductSerializer, \
    CategorySerializer, PostSererializer, MarketSerializer, ConfigSerializer, ContactSerializer, SizeSerializer, \
    SectorSerializer, NewsPostSerializer
from chemsapp.models import Customer, Product, SafetyWear, Distributor, ProductCategory, Post, MarketCategory, Config, Contact, Size, MarketSector, NewsArticle, AppLeadSignupCode
from django.contrib.auth.models import User
from django.contrib.auth.hashers import make_password
from django.utils import timezone
from rest_framework.authtoken.models import Token
from rest_framework.decorators import api_view

import base64
from django.core.files.base import ContentFile
import datetime
from django.db.models import Q
from django.core import serializers
import json
import time
from django.views.decorators.csrf import csrf_exempt

logger = logging.getLogger('django')


import tarfile

from django.contrib.admin.views.decorators import staff_member_required

@staff_member_required
def backup_documents(request):
    """Temporary endpoint to download /data/documents as a tar.gz archive.

    This streams every uploaded document, so it is gated on staff by the
    decorator rather than an inline check, and it is no longer CSRF-exempt:
    nothing calls it cross-origin, and an exemption on an endpoint that
    hands out the whole archive buys nothing.
    """
    documents_dir = '/data/documents'
    if not os.path.isdir(documents_dir):
        return HttpResponse('Documents directory not found', status=404)

    import threading

    read_fd, write_fd = os.pipe()

    def write_tar():
        with os.fdopen(write_fd, 'wb') as pipe_out:
            with tarfile.open(fileobj=pipe_out, mode='w:gz') as tar:
                tar.add(documents_dir, arcname='documents')

    thread = threading.Thread(target=write_tar, daemon=True)
    thread.start()

    def stream_pipe():
        with os.fdopen(read_fd, 'rb') as pipe_in:
            while True:
                chunk = pipe_in.read(65536)
                if not chunk:
                    break
                yield chunk
        thread.join()

    response = StreamingHttpResponse(stream_pipe(), content_type='application/x-gzip')
    response['Content-Disposition'] = 'attachment; filename="documents_backup.tar.gz"'
    return response


@csrf_exempt  # Disable CSRF protection just for now (because you're uploading manually)
def upload_file(request):
    #make this a directory if not exists
    if not os.path.exists('/data/documents'):
        os.makedirs('/data/documents')
    if request.method == 'POST' and request.FILES:
        uploaded_files = request.FILES.getlist('files')
        save_path = '/data/documents'  # Railway volume mount
        
        saved_files = []
        for file in uploaded_files:
            file_path = os.path.join(save_path, file.name)
            # if the file already exists, overwrite it
            if os.path.exists(file_path):
                os.remove(file_path)
            # save the file
            # open the file in write-binary mode
            # and write the content of the uploaded file to it
            with open(file_path, 'wb+') as destination:
                for chunk in file.chunks():
                    destination.write(chunk)
            threading.Thread(target=downscale_image, args=(file_path,), daemon=True).start()
            saved_files.append(file.name)
            

        return JsonResponse({'status': 'success', 'saved_files': saved_files})
    else:
        return JsonResponse({'error': 'No files uploaded'}, status=400)

def getFileFromBase64(data, filename):
    format, imgstr = data.split(';base64,')
    ext = format.split('/')[-1]
    fname = filename + '.' + ext
    raw = base64.b64decode(imgstr)

    # Attempt downscale in-memory before saving
    try:
        img = Image.open(io.BytesIO(raw))
        orig_fmt = img.format or ext.upper()
        img, changed = _prepare_image(img, orig_fmt)
        if changed:
            buf = io.BytesIO()
            save_kwargs = {'quality': JPEG_QUALITY, 'optimize': True} if orig_fmt == 'JPEG' else {}
            img.save(buf, orig_fmt, **save_kwargs)
            raw = buf.getvalue()
    except Exception:
        pass  # Not an image — leave raw bytes unchanged

    return ContentFile(raw, name=fname)


def addInfoSheetToProduct(product, data):
    if not data:
        return product
    name = "{0}_{1}_{2}".format(product.id, product.name, 'info_sheet')
    sheet = getFileFromBase64(data, name)
    product.infoSheet = sheet
    return product


def addSDSSheetToProduct(product, data):
    if not data:
        return product
    name = "{0}_{1}_{2}".format(product.id, product.name, 'sds_sheet')
    sheet = getFileFromBase64(data, name)
    product.sdsSheet = sheet
    return product

def createImage(img_data):
    if not img_data or not ';base64,' in img_data:
        return None
    name = str(time.time())
    return getFileFromBase64(img_data, name)


def create_user(data):
    user = User.objects.create_user(
        first_name=data.get('first_name'),
        last_name=data.get('last_name', ''),
        email=data.get('email'),
        username=data.get('email'),
    )
    user.set_password(''.join(random.choice(string.ascii_letters) for i in range(10)))
    user.save()
    return user

def mail_admin_async(subject, content, reply_to=None):
    """Send the admin notification via Postmark (matches orders/reports apps)."""
    try:
        postmark = PostmarkClient(server_token=settings.POSTMARK_SERVER_API_TOKEN)
        email = postmark.emails.Email(
            From='noreply@geller.co.nz',
            To=settings.EMAIL_ADMIN,
            Subject=subject,
            TextBody=content,
            ReplyTo=reply_to or settings.EMAIL_ADMIN,
        )
        email.send()
    except Exception as e:
        logger.error(f"Failed to send admin email: {e}")

def mail_customer(subject, content, customer_email, reply_to=None):
    """Send the customer auto-reply via Postmark."""
    try:
        postmark = PostmarkClient(server_token=settings.POSTMARK_SERVER_API_TOKEN)
        email = postmark.emails.Email(
            From='noreply@geller.co.nz',
            To=customer_email,
            Subject=subject,
            TextBody=content,
            ReplyTo=reply_to or settings.EMAIL_ADMIN,
        )
        return email.send()
    except Exception as e:
        logger.error(f"Failed to send customer email: {e}")


@csrf_exempt
@api_view(['GET'])
def customers_list(request):
    if request.user.profile.profileType == 'admin':
        custs = CustomerSerializer(Customer.objects.all().order_by('businessName'), many=True).data
        return JsonResponse(custs, safe=False)

    customers = request.user.profile.distributor.customers.prefetch_related(
        'products', 'user', 'products__productCategory', 'products__subCategory').order_by('businessName')
    serializer = CustomerSerializer(customers, many=True)
    return JsonResponse(serializer.data, safe=False)


@csrf_exempt
@api_view(['GET'])
def sds_products(request):
    products = Product.objects.filter(sdsSheet__isnull=False).exclude(sdsSheet='').values('id', 'name', 'brand')
    return JsonResponse(list(products), safe=False)


@csrf_exempt
@api_view(['GET'])
def info_sheet_products(request):
    products = Product.objects.filter(infoSheet__isnull=False).exclude(infoSheet='').values('id', 'name', 'brand')
    return JsonResponse(list(products), safe=False)


@csrf_exempt
@api_view(['GET'])
def products_list(request):
    print(datetime.datetime.now(), "products_list called by", request.user)

    user = request.user
    profile = getattr(user, "profile", None)
    is_customer = getattr(profile, "profileType", None) == "customer"

    # Base queryset
    if is_customer:
        try:
            products_qs = profile.customer.products.all()
        except Customer.DoesNotExist:
            products_qs = Product.objects.none()
    else:
        products_qs = Product.objects.all()

    # Optimized related loading
    products_qs = products_qs.prefetch_related(
        'productCategory',
        'subCategory',
        'markets',
        'safetyWears',
        'sizes',
        'customers',
    )

    # Serialize once
    serializer = ProductSerializer(products_qs, many=True, context={"user": user})
    data = serializer.data

    print(datetime.datetime.now(), "products_list completed for", request.user)
    print("Products list length:", len(data))
    return JsonResponse(data, safe=False)

@transaction.atomic
@csrf_exempt
@api_view(['POST'])
def new_customer(request):
    proType = request.user.profile.profileType
    if proType not in ["distributor", "admin"]:
        return JsonResponse({"error": "evildoer"})

    data = request.data['data']
    try:
        user = create_user(data)
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=422)

    try:
        customer = Customer.objects.create(
            user=user,
            phoneNumber=data.get('phoneNumber'),
            cellPhoneNumber=data.get('cellPhoneNumber'),
            businessName=data.get('businessName'),
            profileType=data.get('customer'),
            geocodingDetail=data.get('geocodingDetail'),
            address=data.get('address'),
        )
        customer.save()
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=422)

    products = Product.objects.filter(pk__in=data.get('products'))
    customer.products.set(products)
    customer.created_at = datetime.datetime.now()
    customer.profileType = "customer"
    customer.save()
    request.user.profile.distributor.customers.add(customer)

    return JsonResponse({"message": "customer saved"})


@transaction.atomic
@csrf_exempt
def special_customer_edit(request):
    """
    This endpoint is for special cases where a customer needs to be edited without being logged in.
    It is not recommended for regular use and should be used with caution.
    """
    dataas = json.loads(request.body)
    allProducts = []
    for data in dataas: 
        try:
            customer = Customer.objects.get(pk=data.get('id'))
            print(customer)
        except Customer.DoesNotExist:
            return JsonResponse({"error": "Customer does not exist"}, status=404)

        ids = [b for b in data.get('products') if isinstance(b, int)]
        names = [b.strip() for b in data.get('products') if isinstance(b, str)]

        products = Product.objects.filter(Q(pk__in=ids) | Q(name__in=names))
        print(products)
        customer.products.set(products)
        allProducts.extend([p.id for p in products if p not in allProducts])
        customer.updated_at = datetime.datetime.now()
        customer.save()

    return JsonResponse({"message": "customers edited", "products": allProducts})

@transaction.atomic
@csrf_exempt
@api_view(['POST'])
def edit_customer(request):
    proType = request.user.profile.profileType
    if proType not in ["distributor", "admin"]:
        return JsonResponse({"error": "evildoer"})

    data = request.data['data']
    customer = None
    if proType == 'admin':
        customer = Customer.objects.get(pk=data.get('id'))
    else:
        customer = request.user.profile.distributor.customers.get(id=data.get('id'))

    if not customer:
        return JsonResponse({"error": "evildoer"})

    customer.user.first_name = data.get('first_name')
    customer.user.last_name = data.get('last_name')
    customer.user.email = data.get('email')
    customer.user.save()

    customer.address = data.get('address')
    customer.businessName = data.get('businessName')
    customer.phoneNumber = data.get('phoneNumber')
    customer.cellPhoneNumber = data.get('cellPhoneNumber')

    if data.get('geocodingDetail'):
        customer.geocodingDetail = data.get('geocodingDetail')

    ids = [b for b in data.get('products') if isinstance(b, int)]
    names = [b.strip() for b in data.get('products') if isinstance(b, str)]

    products = Product.objects.filter(Q(pk__in=ids) | Q(name__in=names))

    customer.products.set(products)
    customer.updated_at = datetime.datetime.now()
    customer.save()

    return JsonResponse({"message": "customer edited"})


@transaction.atomic
@csrf_exempt
@api_view(['POST'])
def new_distributor(request):
    proType = request.user.profile.profileType
    if not proType == "admin":
        return JsonResponse({"error": "evildoer"})

    data = request.data['data']
    try:
        user = create_user(data)
        # Set the user's profile type to distributor
        user.profile.profileType = 'distributor'
        user.profile.save()
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=422)

    try:
        distributor = Distributor.objects.create(
            phonenumber=data.get('phoneNumber'),
            cellphonenumber=data.get('cellPhoneNumber'),
            businessname=data.get('businessName'),
            profiletype='distributor',
            geocodingdetail=data.get('geocodingDetail'),
            address=data.get('address'),
            primaryimagelink=createImage(data.get('primaryImageLink')),
        )
        distributor.save()
        # Add the user to the distributor's users
        distributor.users.add(user)
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=422)

    return JsonResponse({"message": "distributor saved"})


@transaction.atomic
@csrf_exempt
@api_view(['POST'])
def edit_distributor(request):
    proType = request.user.profile.profileType
    if not proType == "admin":
        return JsonResponse({"error": "evildoer"})

    data = request.data['data']

    distributor = Distributor.objects.get(id=data.get('id'))
    if not distributor:
        return JsonResponse({"error": "evildoer"})

    # Update the first user's details for backward compatibility
    first_user = distributor.users.first()
    if first_user:
        first_user.first_name = data.get('first_name')
        first_user.last_name = data.get('last_name')
        first_user.email = data.get('email')
        first_user.save()

    distributor.address = data.get('address')
    distributor.businessname = data.get('businessName')
    distributor.phonenumber = data.get('phoneNumber')
    distributor.cellphonenumber = data.get('cellPhoneNumber')

    if data.get('geocodingDetail'):
        distributor.geocodingdetail = data.get('geocodingDetail')

    if data.get('primaryImageLink') and not distributor.primaryimagelink == data.get('primaryImageLink'):
        distributor.primaryimagelink = createImage(data.get('primaryImageLink'))

    distributor.save()

    return JsonResponse({"message": "distributor edited"})



@csrf_exempt
@api_view(['GET'])
def safety_wears_list(request):
    serializer = SafetyWearSerializer(SafetyWear.objects.all(), many=True)
    return JsonResponse(serializer.data, safe=False)


@transaction.atomic
@csrf_exempt
@api_view(['POST'])
def new_product(request):
    proType = request.user.profile.profileType
    if proType not in ["distributor", "admin"]:
        return JsonResponse({"error": "evildoer"})

    data = request.data['data']
    try:
        product = Product.objects.create(
            name=data.get('name'),
            usageType=data.get('usageType'),
            amountDesc=data.get('amountDesc'),
            directions=data.get('directions'),
            productCode=data.get('productCode'),
            brand=data.get('brand'),
            properties=data.get('properties'),
            application=data.get('application'),
            procedure=data.get('procedure'),
            description=data.get('description'),
            uploadedBy=request.user,
        )
        product.save()
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=422)

    product.primaryImageLink=createImage(data.get('primaryImageLink'))
    product.secondaryImageLink=createImage(data.get('secondaryImageLink'))

    product = addInfoSheetToProduct(product, data.get('infoSheet'))
    product = addSDSSheetToProduct(product, data.get('sdsSheet'))
    product.safetyWears = SafetyWear.objects.filter(pk__in=data.get('safetyWears'))
    product.subCategory = ProductCategory.objects.filter(pk__in=data.get('subCategory'))
    product.markets = MarketCategory.objects.filter(pk__in=data.get('markets'))
    product.sizes = Size.objects.filter(pk__in=data.get('sizes'))

    for key in ['productCategory', 'subCategory']:
        if data.get(key):
            product.productCategory = ProductCategory.objects.filter(pk__in=data.get(key))

    product.updated_at = datetime.datetime.now()
    product.save()

    return JsonResponse({"message": "product saved"})


@transaction.atomic
@csrf_exempt
@api_view(['POST'])
def edit_product(request):
    proType = request.user.profile.profileType
    if proType not in ["distributor", "admin"]:
        return JsonResponse({"error": "evildoer"})

    data = request.data['data']
    product = Product.objects.get(id=data.get('id'))

    if not product:
        return JsonResponse({"error": "evildoer"})

    product.safetyWears = SafetyWear.objects.filter(pk__in=data.get('safetyWears'))
    product.name = data.get('name')
    product.usageType = data.get('usageType')
    product.amountDesc = data.get('amountDesc')
    product.directions = data.get('directions')
    product.productCode = data.get('productCode')
    product.brand = data.get('brand')
    product.properties = data.get('properties')
    product.application = data.get('application')
    product.procedure = data.get('procedure')
    product.description = data.get('description')
    product.subCategory = data.get('subCategory')
    product.markets = MarketCategory.objects.filter(pk__in=data.get('markets'))

    for key in ['productCategory', 'subCategory']:
        if data.get(key):
            setattr(product, key, ProductCategory.objects.filter(pk__in=data.get(key)))

    if data.get('sizes'):
        product.sizes = Size.objects.filter(pk__in=data.get('sizes'))
    product.updated_at = datetime.datetime.now()

    for key in ['primaryImageLink', 'secondaryImageLink']:
        if data.get(key) and not getattr(product, key) == data.get(key):
            setattr(product,key,createImage(data.get(key)))

    if data.get('sdsSheet'):
        product = addSDSSheetToProduct(product, data.get('sdsSheet'))

    if data.get('infoSheet'):
        product = addInfoSheetToProduct(product, data.get('infoSheet'))

    product.updated_at = datetime.datetime.now()

    product.save()

    return JsonResponse({"message": "product edited"})


@csrf_exempt
@api_view(['POST', 'GET'])
def user_details(request):
    try:
        # Check if user has a profile
        if not hasattr(request.user, 'profile'):
            return JsonResponse({'error': 'User has no profile'}, status=400)

        data = UserSerializer(request.user).data
        # Geller AI reads is_staff: only staff can reset its search index.
        data['is_staff'] = request.user.is_staff
        data['emails'] = [u.email for u in User.objects.all()]
        return JsonResponse(data)
    except Exception as e:
        return JsonResponse({'error': f'Error fetching user details: {str(e)}'}, status=500)


@csrf_exempt
@api_view(['GET'])
def products_map(request):
    if not request.user.profile.profileType == "admin":
        return JsonResponse({"error": "evildoer"})

    products = Product.objects.all()
    return JsonResponse(ProductMapSerializer(products, many=True).data, safe=False)


@csrf_exempt
@api_view(['GET'])
def customers_table_admin(request):
    if request.user.profile.profileType == 'admin':
        products = Product.objects.only('id', 'name')
        customers = CustomerSerializer(Customer.objects.all().order_by('businessName'), many=True).data
        return JsonResponse({"customers": customers, "products": products})
    else:
        return JsonResponse({"error": "evildoer"})


@csrf_exempt
@api_view(['GET'])
def customers_table(request):
    profile = request.user.profile
    if profile.profileType == "distributor":
        products = profile.distributor.products.only('id', 'name')
        customers = CustomerSerializer(profile.distributor.customers.order_by('businessName'), many=True).data
        return JsonResponse({"customers": customers, "products": products})

    return JsonResponse({"error": "evildoer"})


@csrf_exempt
@api_view(['POST', 'GET'])
def printout(request):
    if request.method == 'POST':
        data = request.data['data']
        if request.user.profile.profileType == 'admin':
            customer = Customer.objects.get(pk=int(data['customer_id']))
        else:
            customer = request.user.profile.distributor.customers.get(pk=int(data['customer_id']))
        if not customer:
            return JsonResponse({'error': 'evildoer'})

        cust = CustomerSheetSerializer(customer, many=False).data
    else:
        cust = CustomerSheetSerializer(request.user.profile.customer, many=False).data

    return JsonResponse(cust)


@csrf_exempt
@api_view(['GET'])
def distributors_list(request):
    if request.user.profile.profileType == 'admin':
        data = DistributorSerializer(Distributor.objects.all(), many=True).data
        return JsonResponse(data, safe=False)

    return JsonResponse({'error': 'evildoer'})


@csrf_exempt
@cache_control(public=True, max_age=10, stale_while_revalidate=60)
def public_products(request):
    try:
        p = Product.objects.prefetch_related(
            'productCategory', 'subCategory', 'markets', 'safetyWears', 'sizes'
        ).filter(public=True).order_by('name')
        products = PublicProductSerializer(p, many=True).data
        categories = CategorySerializer(ProductCategory.objects.all(), many=True).data
        posts = PostSererializer(Post.objects.all(), many=True).data
        news_posts = NewsPostSerializer(NewsArticle.objects.all(), many=True).data
        markets = MarketSerializer(MarketCategory.objects.all(), many=True).data
        configs = ConfigSerializer(Config.objects.all(), many=True).data
        sizes = SizeSerializer(Size.objects.all(), many=True).data
        sectors = SectorSerializer(MarketSector.objects.all(), many=True).data
        return JsonResponse(
            {'products': products, 'categories': categories, 'posts': posts,
             'markets': markets, 'configs': configs, 'sizes': sizes,
             'sectors': sectors, 'news_posts': news_posts}, safe=False)
    except Exception as a:
        print(a)
    pass


@csrf_exempt
@api_view(['GET'])
def markets_list(request):
    if request.user:
        data = MarketSerializer(MarketCategory.objects.all(), many=True).data
        return JsonResponse(data, safe=False)

    return JsonResponse({'error': 'evildoer'})

@csrf_exempt
@api_view(['GET'])
def categories_list(request):
    if request.user:
        data = CategorySerializer(ProductCategory.objects.all(), many=True).data
        return JsonResponse(data, safe=False)

    return JsonResponse({'error': 'evildoer'})

@csrf_exempt
@api_view(['GET'])
def sectors_list(request):
    if request.user:
        data = SectorSerializer(MarketSector.objects.all(), many=True).data
        return JsonResponse(data, safe=False)

    return JsonResponse({'error': 'evildoer'})

@csrf_exempt
@api_view(['GET'])
def news_post_list(request):
    if request.user:
        #data = NewsPostSerializer(NewsArticle.objects.all(), many=True).data
        #return JsonResponse(data, safe=False)
        pass

    return JsonResponse({'error': 'evildoer'})


@csrf_exempt
@api_view(['GET'])
def sizes_list(request):
    if request.user:
        data = SizeSerializer(Size.objects.all(), many=True).data
        return JsonResponse(data, safe=False)

    return JsonResponse({'error': 'evildoer'})


APPLEAD_CODE_LIFETIME = datetime.timedelta(minutes=15)


def _generate_applead_code():
    return ''.join(random.choice(string.digits) for _ in range(6))


@csrf_exempt
def applead_signup_start(request):
    """Step 1 of self-serve AppLead signup: email a 6-digit code.

    Open to anonymous callers, like `create_contact` below — there is no
    staff/distributor gate here on purpose. No User is created yet, so a
    mistyped email or an abandoned signup never leaves a stray account
    behind; `applead_signup_verify` below is what actually creates one.

    POST body (JSON): first_name, last_name, email, password,
    business_name (optional).
    """
    if request.method != 'POST':
        return JsonResponse({'error': 'POST required'}, status=405)

    try:
        data = json.loads(request.body)
    except ValueError:
        return JsonResponse({'error': 'Invalid JSON body'}, status=400)

    email = (data.get('email') or '').strip()
    password = data.get('password') or ''
    first_name = (data.get('first_name') or '').strip()
    last_name = (data.get('last_name') or '').strip()
    business_name = (data.get('business_name') or '').strip()

    if not email:
        return JsonResponse({'error': 'An email address is required.'}, status=400)
    if len(password) < 8:
        return JsonResponse(
            {'error': 'The password must have at least 8 characters.'}, status=400)
    if User.objects.filter(email__iexact=email).exists():
        return JsonResponse(
            {'error': 'An account with this email address already exists.'}, status=400)

    # Drop any earlier unconsumed codes for this email so only the latest
    # one sent is ever valid.
    AppLeadSignupCode.objects.filter(email__iexact=email, consumed=False).delete()

    code = _generate_applead_code()
    pending = AppLeadSignupCode.objects.create(
        email=email, password_hash=make_password(password),
        first_name=first_name, last_name=last_name, business_name=business_name,
        code=code, expires_at=timezone.now() + APPLEAD_CODE_LIFETIME,
    )

    try:
        postmark = PostmarkClient(server_token=settings.POSTMARK_SERVER_API_TOKEN)
        postmark.emails.Email(
            From='noreply@geller.co.nz',
            To=email,
            Subject='Your Geller verification code',
            TextBody=(
                f'Hi {first_name or "there"},\n\n'
                f'Your Geller verification code is: {code}\n\n'
                'This code expires in 15 minutes. If you did not request '
                'this, you can ignore this email.'
            ),
            ReplyTo=settings.EMAIL_ADMIN,
        ).send()
    except Exception as e:
        logger.error(f"Failed to send AppLead verification email: {e}")
        pending.delete()
        return JsonResponse(
            {'error': 'Could not send the verification email. Please try again.'},
            status=502)

    return JsonResponse({'success': True, 'email': email})


@csrf_exempt
def applead_signup_verify(request):
    """Step 2 of self-serve AppLead signup: check the emailed code and
    create the real User (plus its auto-created Profile, marked as an
    applead). Returns a token immediately so the app can log the lead in
    without a further request.

    POST body (JSON): email, code.
    """
    if request.method != 'POST':
        return JsonResponse({'error': 'POST required'}, status=405)

    try:
        data = json.loads(request.body)
    except ValueError:
        return JsonResponse({'error': 'Invalid JSON body'}, status=400)

    email = (data.get('email') or '').strip()
    code = (data.get('code') or '').strip()

    pending = AppLeadSignupCode.objects.filter(
        email__iexact=email, code=code, consumed=False,
    ).order_by('-created_at').first()

    if pending is None:
        return JsonResponse({'error': 'That code is incorrect.'}, status=400)
    if pending.expires_at < timezone.now():
        return JsonResponse(
            {'error': 'That code has expired. Please sign up again.'}, status=400)
    if User.objects.filter(email__iexact=email).exists():
        pending.consumed = True
        pending.save()
        return JsonResponse(
            {'error': 'An account with this email address already exists.'}, status=400)

    user = User.objects.create(
        username=pending.email, email=pending.email,
        first_name=pending.first_name, last_name=pending.last_name,
        password=pending.password_hash,
    )

    profile = user.profile
    profile.profileType = 'applead'
    if pending.business_name:
        profile.businessName = pending.business_name
    profile.hasSetPassword = True
    profile.save()

    pending.consumed = True
    pending.save()

    token, _ = Token.objects.get_or_create(user=user)
    return JsonResponse({
        'success': True, 'token': token.key, 'user_id': user.id, 'email': user.email,
        'profileType': 'applead',
    })


def _applead_has_records_worth_keeping(user):
    """True if deleting `user` would cascade-delete a business record
    (a report, ticket, or similar) that must be kept for audit reasons.

    Apple App Store Guideline 5.1.1(v) requires in-app account deletion, but
    a plain `user.delete()` would CASCADE through `Report.prepared_by`,
    `Ticket.created_by`/`author`/`uploaded_by`, `AIThread.user`,
    `ReportType.created_by`, and `QuestionTemplate.created_by`. If the user
    has left any of those behind, anonymize instead of a hard delete.
    """
    from ai.models import AIThread
    from reports.models import Report, ReportType, QuestionTemplate
    from tickets.models import Ticket, TicketReply, TicketImage

    return (
        Report.objects.filter(prepared_by=user).exists()
        or ReportType.objects.filter(created_by=user).exists()
        or QuestionTemplate.objects.filter(created_by=user).exists()
        or Ticket.objects.filter(created_by=user).exists()
        or TicketReply.objects.filter(author=user).exists()
        or TicketImage.objects.filter(uploaded_by=user).exists()
        or AIThread.objects.filter(user=user).exists()
    )


@csrf_exempt
@api_view(['POST'])
def applead_delete_account(request):
    """Self-service account deletion for AppLead users (Apple App Store
    Guideline 5.1.1(v): an app that supports account creation must also
    support in-app account deletion).

    Requires the caller's own auth token (`Authorization: Token <key>`),
    same as `/reports/api/user/profile/`. Only deletes the caller's own
    account, and only for an `applead` profile — this endpoint does not
    touch customer, distributor, or admin accounts.

    If the user has no reports/tickets/etc. that would be cascade-deleted
    with them, the account is removed outright. Otherwise, personal fields
    are scrubbed and the account is deactivated, so the audit trail those
    records are part of survives. Either way, login is no longer possible
    and the auth token is destroyed.

    POST /applead/delete_account/ (no body required).
    """
    user = request.user
    profile = getattr(user, 'profile', None)

    if profile is None or profile.profileType != 'applead':
        return JsonResponse(
            {'error': 'This endpoint is only for AppLead accounts.'}, status=403)

    user_id = user.id
    if _applead_has_records_worth_keeping(user):
        placeholder_email = f'deleted-user-{user_id}@geller.invalid'
        user.first_name = ''
        user.last_name = ''
        user.email = placeholder_email
        user.username = placeholder_email
        user.is_active = False
        user.set_unusable_password()
        user.save()

        profile.phoneNumber = ''
        profile.cellPhoneNumber = ''
        profile.businessName = ''
        profile.address = ''
        profile.save()
        Token.objects.filter(user=user).delete()
    else:
        user.delete()

    return JsonResponse({'success': True})


@csrf_exempt
@api_view(['POST'])
def applead_update_profile(request):
    """Self-service name update for AppLead users.

    Requires the caller's own auth token, same as `applead_delete_account`.
    Only updates the caller's own `applead` profile. Business name, email,
    and password are not editable here.

    POST /applead/update_profile/ {"first_name": "...", "last_name": "..."}
    """
    user = request.user
    profile = getattr(user, 'profile', None)

    if profile is None or profile.profileType != 'applead':
        return JsonResponse(
            {'error': 'This endpoint is only for AppLead accounts.'}, status=403)

    first_name = (request.data.get('first_name') or '').strip()
    last_name = (request.data.get('last_name') or '').strip()

    if not first_name or not last_name:
        return JsonResponse(
            {'error': 'First and last name are required.'}, status=400)

    user.first_name = first_name
    user.last_name = last_name
    user.save()

    return JsonResponse({
        'success': True, 'first_name': user.first_name, 'last_name': user.last_name,
    })


@csrf_exempt
def create_contact(request):
    b = json.loads(request.GET['data'])

    #cap_value = b.pop("captcha_token")
    #r = requests.post('https://www.google.com/recaptcha/api/siteverify',
    #                    { 'secret': settings.RECAPTCHA_PRIVATE_KEY, 'response': cap_value })
    #res = r.json()
    #if not res.get('success') or res.get('score', 0) < 0.7:
    #    raise ValidationError('There was a problem with your request, please try again', code="recaptcha")

    c = ContactSerializer(data=b)
    c.is_valid()
    a = c.validated_data
    c.create(a)

    # Push the full submission to OnePageCRM (tag + note with the message).
    # Isolated so a CRM outage never breaks the contact form.
    try:
        push_contact_to_onepagecrm(b)
    except Exception as crm_err:
        logger.error("OnePageCRM contact push failed: %s", crm_err)

    company = b.get('companyName') or ''
    admin_body = 'Name: ' + b['nameFrom'] + '\nEmail: ' + b['emailFrom']
    if company:
        admin_body += '\nCompany: ' + company
    admin_body += '\n\nMessage:\n' + b['content']
    mail_admin_async('Contact from Geller.co.nz',
        admin_body,
        reply_to=b['emailFrom']
    )
    mail_customer('Contact from Geller.co.nz',
        'Hi ' + b['nameFrom'] + ',\n\nThanks for you contact request we will be in touch shortly.',
        b['emailFrom']
    )

    # Return response even if there is an error. 
    return JsonResponse({'sddsfds':'sdfsefsfseffse'})

def _onepagecrm_create_contact_with_note(name, email, note_text, tags, company_name=''):
    """Create (or let OnePageCRM dedupe) a contact and attach a note. Returns the
    contact id. See chemsapp.onepagecrm.create_contact_with_note for details.
    """
    from chemsapp.onepagecrm import create_contact_with_note
    return create_contact_with_note(name, email, note_text, tags, company_name=company_name)


def _sds_note(b):
    """The OnePageCRM note text for an SDS download."""
    lines = ['Downloaded SDS for product: {} (id {})'.format(b.get('productName', ''), b.get('productId')),
             'Distributor: {}'.format(b.get('distributorName') or '-')]
    if b.get('subscribed') == 'Yes':
        lines.append('Subscribed to SDS update emails')
        lines.append('Phone: {}'.format(b.get('phone') or '-'))
        lines.append('Address: {}'.format(b.get('address') or '-'))
        lines.append('Business type: {}'.format(b.get('businessType') or '-'))
    return '\n'.join(lines)


def push_sds_to_onepagecrm(b):
    """Push an SDS-download lead into OnePageCRM as a contact tagged with the product,
    plus a note recording the download. `b` must contain nameFrom, emailFrom,
    productName, productId, and optionally companyName.

    Best-effort: the caller swallows+logs any failure so it never blocks the download.
    """
    product_name = b.get('productName', '')
    contact_id = _onepagecrm_create_contact_with_note(
        name=b.get('nameFrom'),
        email=b.get('emailFrom'),
        note_text=_sds_note(b),
        tags=['Download SDS for {}'.format(product_name)],
        company_name=b.get('companyName'),
    )
    logger.info("OnePageCRM SDS push OK: contact %s, product '%s'", contact_id, product_name)
    return contact_id


def push_contact_to_onepagecrm(b):
    """Push a Contact-Us form submission into OnePageCRM: a contact tagged
    'Geller Website Enquiry' plus a note containing the full message the user typed.
    `b` must contain nameFrom, emailFrom, content, and optionally companyName.

    Best-effort: the caller swallows+logs any failure so it never blocks the form.
    """
    message = b.get('content') or ''
    note_text = 'Contact form submission from geller.co.nz\n\nName: {}\nEmail: {}\n\nMessage:\n{}'.format(
        b.get('nameFrom', ''), b.get('emailFrom', ''), message)
    contact_id = _onepagecrm_create_contact_with_note(
        name=b.get('nameFrom'),
        email=b.get('emailFrom'),
        note_text=note_text,
        tags=['Geller Website Enquiry'],
        company_name=b.get('companyName'),
    )
    logger.info("OnePageCRM contact push OK: contact %s, email %s", contact_id, b.get('emailFrom'))
    return contact_id


@csrf_exempt
def sds_enquire(request):
    """The website SDS form. Saves the contact, then the download starts.

    If the person ticks "Email me when this SDS changes", the form also
    sends phone, address and business type, and we make an SdsSubscription.
    The response is always 200, so a fault here never blocks the download.
    """
    from chemsapp.sds_subscriptions import (
        send_confirmation, subscribe_from_form, wants_subscription)

    subscribed = False
    subscribe_errors = []
    try:
        b = json.loads(request.GET['data'])
        b['isSDSDownload'] = True

        # Resolve product name
        product = Product.objects.get(id=b['productId'])
        productName = "Error: Unknown Product ({})".format(b['productId'])
        if product:
            productName = product.name
        b['productName'] = productName
        b['content'] = 'Downloaded SDS for product:' + productName

        c = ContactSerializer(data=b)
        c.is_valid()

        a = c.validated_data
        contact = c.create({**a, 'product': product})

        subscription = None
        if wants_subscription(b):
            subscription, subscribe_errors = subscribe_from_form(b, product, contact)
            subscribed = subscription is not None
            if subscribe_errors:
                logger.warning("SDS subscription refused: %s", subscribe_errors)
        b['subscribed'] = 'Yes' if subscribed else 'No'

        # Push the lead to OnePageCRM (tag + note). Isolated so a CRM outage
        # never breaks the SDS download for the customer.
        try:
            push_sds_to_onepagecrm(b)
        except Exception as crm_err:
            logger.error("OnePageCRM SDS push failed: %s", crm_err)

        details = {'companyName': '', 'distributorName': '', 'phone': '', 'address': '',
                   'businessType': '', **b}
        body = """A customer has downloaded an SDS for a product.
Name: {nameFrom}
Company: {companyName}
Email: {emailFrom}
Distributor: {distributorName}
Product: {productName}
SDS update emails: {subscribed}""".format(**details)
        if subscribed:
            body += """
Phone: {phone}
Address: {address}
Business type: {businessType}""".format(**details)
        mail_admin_async('Contact from Geller.co.nz', body)

        if subscription is not None:
            send_confirmation(subscription)
    except Exception as e:
        # Dump the error into alllogs.log
        logger.error(e)

    # Return response even if there is an error.
    return JsonResponse({'subscribed': subscribed, 'errors': subscribe_errors})


def _download_pdf_document(file_path, preferred_name=None):
    if preferred_name is None:
        preferred_name = os.path.basename(file_path)
    try:
        with open(file_path, 'rb') as document:
            response = HttpResponse(document.read(), content_type='application/pdf')
            response['Content-Disposition'] = 'attachment; filename="{}"'.format(preferred_name)
            return response
    except Exception as e:
        print("ERROR")
        print(e)
        raise Http404("Document was not found.")


@csrf_exempt
def download_product_document(request, product_id, document_type):
    try:
        if document_type not in ['sds', 'info']:
            raise Http404("Document was not found.")
        product = Product.objects.get(id=product_id)
        if not product:
            raise Http404("Product was not found.")
        if 'sds' == document_type and product.sdsSheet and product.sdsSheet.path.strip():
            return _download_pdf_document(product.sdsSheet.path)
        if 'info' == document_type and product.infoSheet and product.infoSheet.path.strip():
            return _download_pdf_document(product.infoSheet.path)
        raise Http404("Document could not be found.")
    except Http404:
        raise
    except Exception as e:
        # Dump the error into alllogs.log
        logger.error(e)
        raise Http404("Document was not found.")
