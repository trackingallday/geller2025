"""SDS update emails: subscribe on the SDS form, email on a new SDS."""
import json
from unittest import mock

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.authtoken.models import Token

from chemsapp.models import Contact, Product, ProductDocument, SdsSubscription

FORM = {
    'nameFrom': 'Kim Ngata', 'emailFrom': 'Kim@Cafe.test', 'companyName': 'Kim Cafe',
    'distributorName': 'Bunzl Auckland', 'phone': '021 555 0101',
    'address': '1 Queen Street, Auckland', 'businessType': 'Cafe', 'subscribe': 'on',
}


def pdf(name='sheet.pdf'):
    return SimpleUploadedFile(name, b'%PDF-1.4 test', content_type='application/pdf')


def accepted(*emails, **extra):
    """A fake Postmark batch reply that accepts every message."""
    return [{'ErrorCode': 0, 'To': email['To']} for email in emails]


def make_product(name='Floor Polish', code='FP1', **fields):
    return Product.objects.create(
        name=name, description='d', directions='d', productCode=code, brand='b', **fields)


@mock.patch('chemsapp.views.mail_admin_async')
@mock.patch('chemsapp.views.push_sds_to_onepagecrm')
@mock.patch('chemsapp.sds_subscriptions.send_confirmation')
class SdsFormSubscribeTests(TestCase):
    def setUp(self):
        self.product = make_product()

    def submit(self, **fields):
        payload = {**FORM, 'productId': self.product.pk, **fields}
        return self.client.get('/sds_enquire/', {'data': json.dumps(payload)})

    def test_ticked_box_makes_a_subscription(self, confirm, crm, mail):
        response = self.submit()
        self.assertEqual(response.json(), {'subscribed': True, 'errors': []})
        row = SdsSubscription.objects.get()
        self.assertEqual(row.product, self.product)
        self.assertEqual(row.email, 'kim@cafe.test')
        self.assertEqual(row.business_type, 'Cafe')
        self.assertEqual(row.distributor, 'Bunzl Auckland')
        self.assertEqual(row.contact, Contact.objects.get())
        confirm.assert_called_once_with(row)
        self.assertIn('SDS update emails: Yes', mail.call_args[0][1])
        self.assertIn('Business type: Cafe', mail.call_args[0][1])
        self.assertEqual(crm.call_args[0][0]['subscribed'], 'Yes')

    def test_missing_field_makes_no_subscription_but_keeps_the_contact(self, confirm, _crm, mail):
        response = self.submit(phone='', businessType=' ')
        self.assertEqual(response.json()['subscribed'], False)
        self.assertEqual(response.json()['errors'],
                         ['Enter your phone number.', 'Enter your business type.'])
        self.assertFalse(SdsSubscription.objects.exists())
        self.assertEqual(Contact.objects.count(), 1)
        confirm.assert_not_called()
        self.assertIn('SDS update emails: No', mail.call_args[0][1])

    def test_unticked_box_makes_no_subscription(self, confirm, _crm, _mail):
        self.submit(subscribe='')
        self.assertFalse(SdsSubscription.objects.exists())
        confirm.assert_not_called()

    def test_a_second_form_renews_the_same_row(self, _confirm, _crm, _mail):
        self.submit()
        SdsSubscription.objects.update(unsubscribed_at=timezone.now())
        self.submit(businessType='Restaurant')
        row = SdsSubscription.objects.get()
        self.assertIsNone(row.unsubscribed_at)
        self.assertEqual(row.business_type, 'Restaurant')


@mock.patch('chemsapp.sds_subscriptions.PostmarkClient')
class NewSdsEmailTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user('sds-staff', password='pw12345678', is_staff=True)
        self.auth = {'HTTP_AUTHORIZATION': f'Token {Token.objects.get(user=self.staff).key}'}
        self.product = make_product(sdsSheet='documents/sds-old.pdf')
        self.active = SdsSubscription.objects.create(
            product=self.product, name='Kim', email='kim@cafe.test', company='Kim Cafe',
            phone='1', address='a', business_type='Cafe', distributor='Bunzl')
        self.gone = SdsSubscription.objects.create(
            product=self.product, name='Ann', email='ann@shop.test', company='Ann Shop',
            phone='1', address='a', business_type='Shop', distributor='Bunzl',
            unsubscribed_at=timezone.now())
        self.upload_url = reverse('staff_api_product_document_list', args=[self.product.pk])

    def upload(self, kind='sds'):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(self.upload_url, {'kind': kind, 'file': pdf(), 'version': '3.1'},
                                    **self.auth)

    def test_new_sds_emails_the_active_subscribers(self, client):
        client.return_value.emails.send_batch.side_effect = accepted
        self.assertEqual(self.upload().status_code, 200)
        messages = client.return_value.emails.send_batch.call_args[0]
        self.assertEqual([m['To'] for m in messages], ['kim@cafe.test'])
        self.assertEqual(messages[0]['Subject'], 'New SDS for Floor Polish')
        self.assertIn('(version 3.1)', messages[0]['TextBody'])
        self.assertIn(f'/product_download/{self.product.pk}/sds/', messages[0]['TextBody'])
        self.assertIn(f'/sds-unsubscribe/{self.active.token}/', messages[0]['TextBody'])
        self.active.refresh_from_db()
        self.assertEqual(self.active.sent_count, 1)
        self.assertEqual(self.active.last_sent_document.version, '3.1')
        self.gone.refresh_from_db()
        self.assertEqual(self.gone.sent_count, 0)

    def test_info_sheet_sends_no_email(self, client):
        self.upload(kind='info')
        client.return_value.emails.send_batch.assert_not_called()

    def test_django_admin_file_change_also_sends(self, client):
        client.return_value.emails.send_batch.side_effect = accepted
        self.product.sdsSheet = 'documents/sds-from-admin.pdf'
        with self.captureOnCommitCallbacks(execute=True):
            self.product.save()
        self.assertEqual(client.return_value.emails.send_batch.call_count, 1)

    def test_a_refused_message_is_not_counted(self, client):
        client.return_value.emails.send_batch.return_value = [{'ErrorCode': 406, 'Message': 'Inactive'}]
        self.upload()
        self.active.refresh_from_db()
        self.assertEqual(self.active.sent_count, 0)

    def test_a_postmark_fault_does_not_break_the_upload(self, client):
        client.return_value.emails.send_batch.side_effect = RuntimeError('down')
        self.assertEqual(self.upload().status_code, 200)


class UnsubscribeTests(TestCase):
    def setUp(self):
        self.one = make_product('Floor Polish', 'FP1')
        self.two = make_product('Glass Cleaner', 'GC1')
        common = dict(name='Kim', email='kim@cafe.test', company='c', phone='1', address='a',
                      business_type='Cafe', distributor='d')
        self.first = SdsSubscription.objects.create(product=self.one, **common)
        self.second = SdsSubscription.objects.create(product=self.two, **common)
        self.url = reverse('sds_unsubscribe', args=[self.first.token])

    def test_get_changes_nothing(self):
        response = self.client.get(self.url)
        self.assertContains(response, 'Stop emails for Floor Polish')
        self.assertContains(response, 'Stop emails for all products')
        self.first.refresh_from_db()
        self.assertIsNone(self.first.unsubscribed_at)

    def test_post_stops_one_product(self):
        self.client.post(self.url, {'scope': 'one'})
        self.first.refresh_from_db()
        self.second.refresh_from_db()
        self.assertIsNotNone(self.first.unsubscribed_at)
        self.assertIsNone(self.second.unsubscribed_at)

    def test_post_all_stops_every_product(self):
        self.client.post(self.url, {'scope': 'all'})
        self.assertFalse(SdsSubscription.objects.filter(unsubscribed_at=None).exists())

    def test_unknown_token_is_404(self):
        response = self.client.get('/sds-unsubscribe/00000000-0000-0000-0000-000000000000/')
        self.assertEqual(response.status_code, 404)


class SubscriptionApiTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user('subs-staff', password='pw12345678', is_staff=True)
        self.auth = {'HTTP_AUTHORIZATION': f'Token {Token.objects.get(user=self.staff).key}'}
        self.one = make_product('Floor Polish', 'FP1')
        self.two = make_product('Glass Cleaner', 'GC1')
        common = dict(company='Kim Cafe', phone='1', address='a', business_type='Cafe',
                      distributor='Bunzl')
        self.kim_one = SdsSubscription.objects.create(
            product=self.one, name='Kim', email='kim@cafe.test', **common)
        self.kim_two = SdsSubscription.objects.create(
            product=self.two, name='Kim', email='kim@cafe.test', **common)
        self.gone = SdsSubscription.objects.create(
            product=self.one, name='Ann', email='ann@shop.test', unsubscribed_at=timezone.now(),
            **common)
        self.url = reverse('staff_api_sds_subscription_list')

    def get(self, **params):
        return self.client.get(self.url, params, **self.auth).json()['data']

    def test_non_staff_is_refused(self):
        plain = User.objects.create_user('subs-plain', password='pw12345678')
        response = self.client.get(self.url, HTTP_AUTHORIZATION=f'Token {Token.objects.get(user=plain).key}')
        self.assertEqual(response.status_code, 403)

    def test_product_filter_shows_active_rows_with_their_other_products(self):
        data = self.get(product=self.one.pk)
        self.assertEqual(data['total'], 1)
        row = data['subscriptions'][0]
        self.assertEqual(row['email'], 'kim@cafe.test')
        self.assertEqual(row['product_name'], 'Floor Polish')
        self.assertEqual(row['business_type'], 'Cafe')
        self.assertEqual(row['other_products'], [{'id': self.two.pk, 'name': 'Glass Cleaner'}])

    def test_status_filter(self):
        self.assertEqual(self.get(status='unsubscribed')['total'], 1)
        self.assertEqual(self.get(status='all')['total'], 3)

    def test_search_finds_the_product_name(self):
        self.assertEqual(self.get(q='glass')['total'], 1)

    def test_delete_removes_the_row(self):
        url = reverse('staff_api_sds_subscription_detail', args=[self.kim_one.pk])
        response = self.client.delete(url, **self.auth)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(SdsSubscription.objects.filter(pk=self.kim_one.pk).exists())


class PostmarkFormatTests(TestCase):
    """Build the messages with the real postmarker code. Only the HTTP call is fake."""

    def setUp(self):
        self.product = make_product(sdsSheet='documents/sds-old.pdf')
        self.row = SdsSubscription.objects.create(
            product=self.product, name='Kim', email='kim@cafe.test', company='c', phone='1',
            address='a', business_type='Cafe', distributor='d')

    @mock.patch('postmarker.core.PostmarkClient._call')
    def test_confirmation_reaches_the_postmark_api(self, call):
        from chemsapp.sds_subscriptions import send_confirmation
        call.return_value = [{'ErrorCode': 0, 'To': 'kim@cafe.test'}]
        with self.assertNoLogs('chemsapp.sds_subscriptions', level='ERROR'):
            send_confirmation(self.row)
        payload = call.call_args.args[3]
        self.assertEqual(payload[0]['To'], 'kim@cafe.test')
        self.assertEqual(payload[0]['Headers'][0]['Name'], 'List-Unsubscribe')
        self.assertIn(str(self.row.token), payload[0]['Headers'][0]['Value'])

    @mock.patch('postmarker.core.PostmarkClient._call')
    def test_new_sds_email_reaches_the_postmark_api(self, call):
        from chemsapp.sds_subscriptions import notify_subscribers
        call.return_value = [{'ErrorCode': 0, 'To': 'kim@cafe.test'}]
        document = ProductDocument.objects.get(product=self.product, kind='sds')
        self.assertEqual(notify_subscribers(document.pk), 1)
        self.row.refresh_from_db()
        self.assertEqual(self.row.sent_count, 1)
