"""The address autocomplete proxy for the website forms."""
from unittest import mock

import requests
from django.core.cache import cache
from django.test import TestCase, override_settings

from chemsapp import address_autocomplete

URL = '/address_autocomplete/'


def google_reply(status=200, data=None):
    reply = mock.Mock(status_code=status)
    reply.json.return_value = data if data is not None else {}
    return reply


@override_settings(GOOGLE_API_KEY='test-key')
class AddressAutocompleteTests(TestCase):
    def setUp(self):
        cache.clear()

    @mock.patch('chemsapp.address_autocomplete.requests.post')
    def test_returns_the_address_texts_with_no_referer(self, post):
        post.return_value = google_reply(data={'suggestions': [
            {'placePrediction': {'text': {'text': '1 Queen Street, Auckland CBD, Auckland, New Zealand'}}},
            {'queryPrediction': {'text': {'text': 'queen street shops'}}},
        ]})
        response = self.client.get(URL, {'q': '1 Queen St', 'session': 'abc-123'},
                                   HTTP_REFERER='https://www.geller.co.nz/')
        self.assertEqual(response.json(),
                         {'suggestions': ['1 Queen Street, Auckland CBD, Auckland, New Zealand']})
        kwargs = post.call_args.kwargs
        self.assertEqual(kwargs['json'], {'input': '1 Queen St', 'includedRegionCodes': ['nz'],
                                          'sessionToken': 'abc-123'})
        self.assertEqual(kwargs['headers']['X-Goog-Api-Key'], 'test-key')
        self.assertNotIn('Referer', kwargs['headers'])

    @mock.patch('chemsapp.address_autocomplete.requests.post')
    def test_short_text_makes_no_google_call(self, post):
        self.assertEqual(self.client.get(URL, {'q': 'ab'}).json(), {'suggestions': []})
        post.assert_not_called()

    @mock.patch('chemsapp.address_autocomplete.requests.post')
    def test_a_bad_session_token_is_not_sent(self, post):
        post.return_value = google_reply(data={})
        self.client.get(URL, {'q': 'Queen', 'session': 'not a token!'})
        self.assertNotIn('sessionToken', post.call_args.kwargs['json'])

    @mock.patch('chemsapp.address_autocomplete.requests.post')
    def test_a_google_error_gives_502(self, post):
        post.return_value = google_reply(400, {'error': {'status': 'INVALID_ARGUMENT'}})
        response = self.client.get(URL, {'q': 'Queen'})
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json(), {'suggestions': []})

    @mock.patch('chemsapp.address_autocomplete.requests.post')
    def test_a_timeout_gives_502(self, post):
        post.side_effect = requests.Timeout()
        self.assertEqual(self.client.get(URL, {'q': 'Queen'}).status_code, 502)

    @mock.patch('chemsapp.address_autocomplete.requests.post')
    def test_rate_limit_per_ip(self, post):
        post.return_value = google_reply(data={})
        with mock.patch.object(address_autocomplete, 'RATE_LIMIT', 2):
            codes = [self.client.get(URL, {'q': 'Queen'}, HTTP_X_FORWARDED_FOR='1.2.3.4').status_code
                     for _ in range(3)]
            other = self.client.get(URL, {'q': 'Queen'}, HTTP_X_FORWARDED_FOR='5.6.7.8').status_code
        self.assertEqual(codes, [200, 200, 429])
        self.assertEqual(other, 200)

    @override_settings(GOOGLE_API_KEY='')
    def test_no_key_gives_503(self):
        self.assertEqual(self.client.get(URL, {'q': 'Queen'}).status_code, 503)
