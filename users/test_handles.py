"""Shop handles are subdomains now: <handle>.icyuzi.rw.

Covers the DNS-label rule, the grandfathering of handles saved under the old
rule, the URL every server-built shop link goes through, the report command,
and the CORS/CSRF settings that let a shop subdomain call the API.
"""
from io import StringIO

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from rest_framework.test import APITestCase

from users.handles import handle_problem, is_dns_safe_handle, shop_url
from users.management.commands.report_unsafe_handles import suggest_handle
from users.models import VendorProfile
from users.serializers import VendorProfileSerializer

User = get_user_model()


def _shop(handle, email=None):
    email = email or f'{handle or "x"}@example.com'.replace('_', '')
    user = User.objects.create_user(username=email, email=email, password='pw-123456', role='VENDOR')
    return VendorProfile.objects.create(
        user=user, shop_name=f'Shop {handle}', handle=handle,
        payment_phone='0780000000', address='Kigali',
    )


class HandleRuleTests(TestCase):
    def test_valid_handles(self):
        for h in ('abc', 'made-in-rwanda', 'shop24', '4bsolution', 'a' * 63):
            self.assertTrue(is_dns_safe_handle(h), h)

    def test_invalid_handles(self):
        for h in ('ab', 'a' * 64, 'Shop', 'my_shop', 'my.shop', '-shop', 'shop-',
                  'my shop', 'xn--abc', 'ab--cd', 'café', ''):
            self.assertIsNotNone(handle_problem(h), h)

    def test_reserved_words_are_blocked(self):
        for h in ('www', 'api', 'admin', 'app', 'static', 'cdn', 'mail', 'staging', 'dev', 'media'):
            self.assertIn('reserved', handle_problem(h), h)


@override_settings(SHOP_ROOT_DOMAIN='icyuzi.rw', FRONTEND_URL='https://www.icyuzi.rw')
class ShopUrlTests(TestCase):
    def test_dns_safe_handle_gets_its_subdomain(self):
        self.assertEqual(shop_url('sammyfashion'), 'https://sammyfashion.icyuzi.rw')

    def test_at_sign_and_case_are_normalised(self):
        self.assertEqual(shop_url('@SammyFashion'), 'https://sammyfashion.icyuzi.rw')

    def test_legacy_handle_falls_back_to_the_path_url(self):
        self.assertEqual(shop_url('old_shop'), 'https://www.icyuzi.rw/store/old_shop')

    def test_no_handle_no_url(self):
        self.assertIsNone(shop_url(None))
        self.assertIsNone(shop_url(''))

    def test_serializer_exposes_shop_url(self):
        shop = _shop('kigali-books')
        data = VendorProfileSerializer(shop).data
        self.assertEqual(data['shop_url'], 'https://kigali-books.icyuzi.rw')


class SerializerHandleValidationTests(TestCase):
    def _validate(self, value, instance=None):
        return VendorProfileSerializer(instance=instance).validate_handle(value)

    def test_new_handle_is_normalised(self):
        self.assertEqual(self._validate('@Kigali-Books'), 'kigali-books')

    def test_unsafe_new_handle_is_rejected(self):
        from rest_framework.exceptions import ValidationError
        for bad in ('my_shop', 'www', 'ab', '-shop'):
            with self.assertRaises(ValidationError, msg=bad):
                self._validate(bad)

    def test_legacy_handle_resent_unchanged_is_allowed(self):
        """The profile form PATCHes every field; an old handle must not block it."""
        shop = _shop('old_shop')
        self.assertEqual(self._validate('old_shop', instance=shop), 'old_shop')

    def test_legacy_shop_cannot_switch_to_another_unsafe_handle(self):
        from rest_framework.exceptions import ValidationError
        shop = _shop('old_shop')
        with self.assertRaises(ValidationError):
            self._validate('other_shop', instance=shop)

    def test_taken_handle_is_rejected(self):
        from rest_framework.exceptions import ValidationError
        _shop('taken-one')
        with self.assertRaises(ValidationError):
            self._validate('taken-one')


class ReportUnsafeHandlesTests(TestCase):
    def test_reports_only_unsafe_handles_with_unique_suggestions(self):
        _shop('fine-shop')
        _shop('my_shop', email='a@example.com')
        _shop('my-shop', email='b@example.com')   # suggestion must not collide
        _shop('www', email='c@example.com')

        out, err = StringIO(), StringIO()
        call_command('report_unsafe_handles', '--csv', stdout=out, stderr=err)
        lines = out.getvalue().strip().splitlines()

        self.assertEqual(len(lines), 3)  # header + my_shop + www
        body = '\n'.join(lines[1:])
        self.assertIn('my_shop', body)
        self.assertIn('my-shop-2', body)
        self.assertIn('www-shop', body)
        self.assertNotIn('fine-shop', body)
        self.assertIn('2 of 4', err.getvalue())

    def test_suggestions_are_always_dns_safe(self):
        for raw in ('A', '__', 'My Shop!!', 'x' * 80, 'api', 'ab--cd', '@Café_Kigali'):
            self.assertTrue(is_dns_safe_handle(suggest_handle(raw, set())), raw)


class SubdomainOriginTests(APITestCase):
    """A shop page at https://<handle>.icyuzi.rw calls the API with credentials."""

    def _preflight(self, origin):
        return self.client.options(
            '/api/categories/',
            HTTP_ORIGIN=origin,
            HTTP_ACCESS_CONTROL_REQUEST_METHOD='GET',
        )

    def test_shop_subdomain_is_an_allowed_origin(self):
        res = self._preflight('https://sammyfashion.icyuzi.rw')
        self.assertEqual(res.get('Access-Control-Allow-Origin'), 'https://sammyfashion.icyuzi.rw')
        self.assertEqual(res.get('Access-Control-Allow-Credentials'), 'true')

    def test_lookalike_domains_are_not(self):
        for origin in ('https://evil-icyuzi.rw', 'https://a.b.icyuzi.rw',
                       'http://sammy.icyuzi.rw', 'https://sammy.icyuzi.rw.evil.com'):
            self.assertIsNone(self._preflight(origin).get('Access-Control-Allow-Origin'), origin)

    def test_csrf_trusts_shop_subdomains(self):
        self.assertIn('https://*.icyuzi.rw', settings.CSRF_TRUSTED_ORIGINS)
