from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient
from rest_framework import status
from django.contrib.auth import get_user_model

User = get_user_model()

class AuthTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.register_url = reverse('register')
        self.login_url = reverse('token_obtain_pair')
        self.user_data = {
            'username': 'testuser',
            'email': 'test@example.com',
            'password': 'testpassword123',
            'role': 'CUSTOMER',
            'phone_number': '1234567890'
        }

    def test_registration(self):
        response = self.client.post(self.register_url, self.user_data)
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(User.objects.count(), 1)
        self.assertEqual(User.objects.get().username, 'testuser')

    def test_login(self):
        self.client.post(self.register_url, self.user_data)
        response = self.client.post(self.login_url, {
            'username': 'testuser',
            'password': 'testpassword123'
        })
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn('access', response.data)
        self.assertIn('refresh', response.data)


class SubscriptionStatusMobileContractTests(TestCase):
    """
    The Flutter app unlocks premium features (Studio, Analytics) based
    on the four keys this endpoint must always include:
        - tier            ('STANDARD'|'PREMIUM'|'BUSINESS'|None)
        - status          ('active'|'grace_period'|'expired'|'none')
        - is_on_trial     bool
        - expires_at      ISO8601 or None

    Even when the vendor has no subscription at all, the response must
    still be a JSON 200 carrying these four keys.
    """

    def setUp(self):
        from users.models import VendorProfile
        self.client = APIClient()
        self.vendor = User.objects.create_user(
            username='trial_vendor', password='pw',
            email='trial@v.com', role='VENDOR',
        )
        # Minimal VendorProfile — created_at defaults to now() so the
        # 24h trial window is wide open.
        VendorProfile.objects.create(
            user=self.vendor, shop_name='Trial Shop', address='Kigali',
        )
        resp = self.client.post(
            reverse('token_obtain_pair'),
            {'username': 'trial_vendor', 'password': 'pw'},
        )
        self.client.credentials(HTTP_AUTHORIZATION='Bearer ' + resp.data['access'])

    def test_trial_vendor_status_contract(self):
        resp = self.client.get('/api/users/subscription/status/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        body = resp.json()
        for key in ('tier', 'status', 'is_on_trial', 'expires_at'):
            self.assertIn(key, body, f'mobile contract missing key {key}')
        # A brand-new vendor with no APPROVED subscription is on trial
        # for the first 24h.
        self.assertTrue(body['is_on_trial'])
        self.assertEqual(body['status'], 'grace_period')
        self.assertIsNone(body['tier'])
        self.assertIsNotNone(body['expires_at'])
