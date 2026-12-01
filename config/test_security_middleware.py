"""
Tests for config/security_middleware.py.

    python manage.py test --settings=config.test_settings config.test_security_middleware
"""
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

LOCMEM = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}
# The admin templates call {% static %}; the production manifest storage needs
# collectstatic to have run, which tests don't do.
PLAIN_STATIC = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}


@override_settings(CACHES=LOCMEM, STORAGES=PLAIN_STATIC)
class NoIndexHeaderTests(TestCase):
    def test_admin_login_page_is_noindex(self):
        res = self.client.get(reverse('admin:login'))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res['X-Robots-Tag'], 'noindex, nofollow, noarchive')

    def test_api_responses_are_noindex_too(self):
        res = self.client.get('/api/settings/maintenance/')
        self.assertEqual(res['X-Robots-Tag'], 'noindex, nofollow, noarchive')

    def test_404s_are_noindex(self):
        res = self.client.get('/no-such-page-xyz/')
        self.assertEqual(res['X-Robots-Tag'], 'noindex, nofollow, noarchive')


@override_settings(CACHES=LOCMEM, STORAGES=PLAIN_STATIC, ADMIN_LOGIN_MAX_FAILURES=3, ADMIN_LOGIN_WINDOW_SECONDS=900)
class AdminLoginThrottleTests(TestCase):
    def setUp(self):
        cache.clear()
        self.url = reverse('admin:login')
        self.admin = get_user_model().objects.create_superuser(
            username='boss', email='boss@example.com', password='right-pass-123',
        )

    def _post(self, username, password, ip='203.0.113.5'):
        return self.client.post(self.url, {'username': username, 'password': password},
                                HTTP_CF_CONNECTING_IP=ip)

    def test_locks_after_max_failures(self):
        for _ in range(3):
            self.assertEqual(self._post('boss', 'wrong').status_code, 200)
        res = self._post('boss', 'wrong')
        self.assertEqual(res.status_code, 429)
        # Even the right password is refused while locked.
        self.assertEqual(self._post('boss', 'right-pass-123').status_code, 429)

    def test_rotating_ip_does_not_reset_the_username_counter(self):
        for i in range(3):
            self._post('boss', 'wrong', ip=f'198.51.100.{i}')
        self.assertEqual(self._post('boss', 'wrong', ip='198.51.100.99').status_code, 429)

    def test_success_clears_the_counters(self):
        self._post('boss', 'wrong')
        self._post('boss', 'wrong')
        res = self._post('boss', 'right-pass-123')
        self.assertEqual(res.status_code, 302)
        self.client.logout()
        # Counter reset: two more failures are still allowed.
        self.assertEqual(self._post('boss', 'wrong').status_code, 200)
        self.assertEqual(self._post('boss', 'wrong').status_code, 200)

    def test_get_requests_and_other_paths_are_untouched(self):
        for _ in range(5):
            self._post('boss', 'wrong')
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertNotEqual(self.client.post('/api/auth/login/', {}).status_code, 429)
