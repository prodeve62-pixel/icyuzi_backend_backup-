from django.test import TestCase

class RootRedirectTests(TestCase):
    def test_root_redirects_to_admin_portal(self):
        resp = self.client.get('/')
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp['Location'], '/icyuzi-secure-portal-77X/')

    def test_admin_portal_sends_anonymous_users_to_login(self):
        resp = self.client.get('/icyuzi-secure-portal-77X/')
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/icyuzi-secure-portal-77X/login/', resp['Location'])
