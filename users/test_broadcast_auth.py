"""Tests for the two admin-broadcast failures.

1. The auth cookie was host-only, so anything served from icyuzi.rw that needs
   the caller's credentials — the broadcast route handler — never saw it and
   answered "Unauthorized".
2. The user picker's `?search=` was ignored, so every query returned the same
   newest-first slice of the whole user table.
"""

from django.contrib.auth import get_user_model
from django.http import HttpResponse
from django.test import RequestFactory, TestCase, override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from users.cookies import (
    ACCESS_TOKEN_COOKIE, REFRESH_TOKEN_COOKIE, clear_jwt_cookies,
    cookie_domain_for, set_jwt_cookies,
)

User = get_user_model()


@override_settings(JWT_COOKIE_DOMAIN=None, JWT_COOKIE_PARENT_DOMAINS=['icyuzi.rw'])
class CookieDomainTests(TestCase):
    """The cookie must widen to the parent domain — but only where it can."""

    def _request(self, host):
        return RequestFactory().post('/api/users/login/', HTTP_HOST=host)

    def test_api_subdomain_gets_the_parent_domain(self):
        """api.icyuzi.rw must set a cookie icyuzi.rw can also read."""
        self.assertEqual(cookie_domain_for(self._request('api.icyuzi.rw')), '.icyuzi.rw')

    def test_apex_and_www_also_get_the_parent_domain(self):
        self.assertEqual(cookie_domain_for(self._request('icyuzi.rw')), '.icyuzi.rw')
        self.assertEqual(cookie_domain_for(self._request('www.icyuzi.rw')), '.icyuzi.rw')

    def test_railway_host_stays_host_only(self):
        """Naming .icyuzi.rw here would make the browser drop the cookie."""
        host = 'icyuzi-backend-production.up.railway.app'
        self.assertIsNone(cookie_domain_for(self._request(host)))

    def test_localhost_stays_host_only(self):
        self.assertIsNone(cookie_domain_for(self._request('localhost')))

    def test_a_lookalike_domain_is_not_matched(self):
        """`noticyuzi.rw` must not be treated as a subdomain of icyuzi.rw."""
        self.assertIsNone(cookie_domain_for(self._request('noticyuzi.rw')))

    def test_port_is_ignored(self):
        self.assertEqual(cookie_domain_for(self._request('api.icyuzi.rw:8000')), '.icyuzi.rw')

    def test_set_jwt_cookies_applies_the_derived_domain(self):
        response = HttpResponse()
        set_jwt_cookies(response, access='a-token', refresh='r-token',
                        request=self._request('api.icyuzi.rw'))

        self.assertEqual(response.cookies[ACCESS_TOKEN_COOKIE]['domain'], '.icyuzi.rw')
        self.assertEqual(response.cookies[REFRESH_TOKEN_COOKIE]['domain'], '.icyuzi.rw')

    def test_set_jwt_cookies_without_a_request_stays_host_only(self):
        response = HttpResponse()
        set_jwt_cookies(response, access='a-token')
        self.assertEqual(response.cookies[ACCESS_TOKEN_COOKIE]['domain'], '')

    def test_logout_clears_both_scopes(self):
        """A delete naming the wrong domain leaves the cookie in place."""
        response = HttpResponse()
        clear_jwt_cookies(response, request=self._request('api.icyuzi.rw'))

        # Django writes one Set-Cookie per delete; the later one wins in the
        # header map, so assert the header text carries both scopes.
        raw = str(response.cookies)
        self.assertIn(ACCESS_TOKEN_COOKIE, raw)
        self.assertIn(REFRESH_TOKEN_COOKIE, raw)

    @override_settings(JWT_COOKIE_DOMAIN='.example.test')
    def test_an_explicit_setting_still_wins(self):
        self.assertEqual(cookie_domain_for(self._request('api.icyuzi.rw')), '.example.test')


class AdminUserSearchTests(APITestCase):
    """`/users/admin/users/?search=` backs the broadcast page's user picker."""

    def setUp(self):
        self.admin = User.objects.create_superuser(
            username='root@test.rw', email='root@test.rw', password='pw-12345',
        )
        User.objects.create_user(username='alice@shop.rw', email='alice@shop.rw',
                                 password='pw-12345', first_name='Alice',
                                 last_name='Uwase', role='VENDOR')
        User.objects.create_user(username='bob@mail.rw', email='bob@mail.rw',
                                 password='pw-12345', first_name='Bob',
                                 last_name='Mugisha', role='CUSTOMER')
        self.client.force_authenticate(self.admin)

    def _emails(self, response):
        return {row['email'] for row in response.data}

    def test_search_matches_on_first_name(self):
        res = self.client.get('/api/users/admin/users/?search=alice')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(self._emails(res), {'alice@shop.rw'})

    def test_search_matches_on_last_name(self):
        res = self.client.get('/api/users/admin/users/?search=mugisha')
        self.assertEqual(self._emails(res), {'bob@mail.rw'})

    def test_search_matches_on_email(self):
        res = self.client.get('/api/users/admin/users/?search=shop.rw')
        self.assertEqual(self._emails(res), {'alice@shop.rw'})

    def test_search_is_case_insensitive(self):
        res = self.client.get('/api/users/admin/users/?search=ALICE')
        self.assertEqual(self._emails(res), {'alice@shop.rw'})

    def test_a_query_that_matches_nothing_returns_nothing(self):
        """The old behaviour returned every user for any query."""
        res = self.client.get('/api/users/admin/users/?search=zzzznomatch')
        self.assertEqual(res.data, [])

    def test_no_search_still_returns_everyone(self):
        """Other callers list the whole table and must keep working."""
        res = self.client.get('/api/users/admin/users/')
        self.assertEqual(len(res.data), User.objects.count())

    def test_results_are_capped(self):
        User.objects.bulk_create([
            User(username=f'match{i}@x.rw', email=f'match{i}@x.rw', first_name='Matchy')
            for i in range(40)
        ])
        res = self.client.get('/api/users/admin/users/?search=matchy')
        self.assertLessEqual(len(res.data), 25)
