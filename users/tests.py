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
            'phone_number': '0788123456'
        }

    def test_registration(self):
        response = self.client.post(self.register_url, self.user_data)
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(User.objects.count(), 1)
        self.assertEqual(User.objects.get().username, 'testuser')

    def test_login(self):
        self.client.post(self.register_url, self.user_data)
        # Registration sends a verification email and login is gated on it —
        # correct production behaviour, so the fixture clears the gate rather
        # than the endpoint dropping it. The gate is `email_verified`;
        # `is_verified` is a different flag (the shop's blue check).
        User.objects.filter(email='test@example.com').update(email_verified=True)
        response = self.client.post(self.login_url, {
            'email': 'test@example.com',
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
            email='trial@v.com', role='VENDOR', email_verified=True,
        )
        # Minimal VendorProfile — created_at defaults to now() so the
        # 24h trial window is wide open.
        VendorProfile.objects.create(
            user=self.vendor, shop_name='Trial Shop', address='Kigali',
        )
        resp = self.client.post(
            reverse('token_obtain_pair'),
            {'email': 'trial@v.com', 'password': 'pw'},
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


class VendorBulkActionTests(TestCase):
    """
    POST /api/users/admin/vendors/bulk-action/ — the store multi-select actions
    behind the admin Vendors page.

    Covers the auth gate, the per-action state changes, and the validation
    guards. The trial/extend cases matter most: they must never shorten an
    expiry the vendor already has.
    """

    def setUp(self):
        from users.models import VendorProfile
        self.client = APIClient()
        self.url = reverse('bulk_vendor_action')

        self.admin = User.objects.create_user(
            username='bulk_admin', password='pw',
            email='admin@icyuzi.rw', role='ADMIN',
        )
        self.vendors = []
        for i in range(3):
            user = User.objects.create_user(
                username=f'bulk_vendor_{i}', password='pw',
                email=f'v{i}@shop.rw', role='VENDOR',
            )
            self.vendors.append(VendorProfile.objects.create(
                user=user, shop_name=f'Shop {i}', address='Kigali',
                payment_phone='0780000000',
            ))
        self.ids = [v.id for v in self.vendors]

    def _auth(self, user):
        # force_authenticate rather than a real login: these tests are about
        # the bulk-action authorization gate, and going through
        # /auth/login/ would trip AuthRateThrottle (5/min) partway through
        # the suite.
        self.client.force_authenticate(user=user)

    def _post(self, payload):
        return self.client.post(self.url, payload, format='json')

    # ── Auth ──────────────────────────────────────────────────────────────

    def test_anonymous_is_rejected(self):
        resp = self._post({'action': 'approve', 'ids': self.ids})
        self.assertIn(resp.status_code, (status.HTTP_401_UNAUTHORIZED,
                                         status.HTTP_403_FORBIDDEN))

    def test_vendor_cannot_run_bulk_actions(self):
        self._auth(self.vendors[0].user)
        resp = self._post({'action': 'approve', 'ids': self.ids})
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)
        self.vendors[0].refresh_from_db()
        self.assertFalse(self.vendors[0].is_approved)

    # ── Flag actions ──────────────────────────────────────────────────────

    def test_approve_and_unapprove(self):
        self._auth(self.admin)
        resp = self._post({'action': 'approve', 'ids': self.ids})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.json()['affected'], 3)
        self.assertEqual(len(resp.json()['vendors']), 3)
        for v in self.vendors:
            v.refresh_from_db()
            self.assertTrue(v.is_approved)

        self._post({'action': 'unapprove', 'ids': self.ids})
        for v in self.vendors:
            v.refresh_from_db()
            self.assertFalse(v.is_approved)

    def test_feature_only_touches_selected_stores(self):
        self._auth(self.admin)
        resp = self._post({'action': 'feature', 'ids': [self.vendors[0].id]})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.json()['affected'], 1)
        self.vendors[0].refresh_from_db()
        self.vendors[1].refresh_from_db()
        self.assertTrue(self.vendors[0].is_featured)
        self.assertFalse(self.vendors[1].is_featured)

    def test_verify_flips_the_badge_on_the_owner_user(self):
        self._auth(self.admin)
        resp = self._post({'action': 'verify', 'ids': self.ids})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        for v in self.vendors:
            v.user.refresh_from_db()
            self.assertTrue(v.user.is_verified)

        self._post({'action': 'unverify', 'ids': self.ids})
        for v in self.vendors:
            v.user.refresh_from_db()
            self.assertFalse(v.user.is_verified)

    # ── Trial / extend / expire ───────────────────────────────────────────

    def test_grant_trial_approves_and_creates_a_free_trial_row(self):
        from datetime import timedelta
        from django.utils import timezone
        from users.models import VendorSubscription

        self._auth(self.admin)
        resp = self._post({'action': 'grant_trial', 'ids': self.ids, 'days': 14})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        expected = timezone.now().date() + timedelta(days=14)
        for v in self.vendors:
            v.refresh_from_db()
            self.assertTrue(v.is_approved)
            self.assertEqual(v.subscription_expiry, expected)
            sub = VendorSubscription.objects.get(vendor=v)
            self.assertEqual(sub.package, 'FREE_TRIAL')
            self.assertEqual(sub.status, 'APPROVED')
            self.assertTrue(sub.is_active)
            self.assertEqual(sub.amount, 0)
            self.assertEqual(sub.end_date, expected)

        # billing_status must read "Trial", not "Premium" — that label is what
        # the admin table's status pill renders.
        self.assertEqual(
            {v['billing_status'] for v in resp.json()['vendors']}, {'Trial'},
        )

    def test_grant_trial_never_shortens_an_existing_expiry(self):
        from datetime import timedelta
        from django.utils import timezone

        far_future = timezone.now().date() + timedelta(days=100)
        self.vendors[0].subscription_expiry = far_future
        self.vendors[0].save()

        self._auth(self.admin)
        self._post({'action': 'grant_trial', 'ids': [self.vendors[0].id], 'days': 10})

        self.vendors[0].refresh_from_db()
        self.assertEqual(self.vendors[0].subscription_expiry,
                         far_future + timedelta(days=10))

    def test_extend_counts_from_today_when_expiry_has_lapsed(self):
        from datetime import timedelta
        from django.utils import timezone

        today = timezone.now().date()
        self.vendors[0].subscription_expiry = today - timedelta(days=30)
        self.vendors[0].save()

        self._auth(self.admin)
        self._post({'action': 'extend', 'ids': [self.vendors[0].id], 'days': 7})

        self.vendors[0].refresh_from_db()
        self.assertEqual(self.vendors[0].subscription_expiry, today + timedelta(days=7))

    def test_expire_nulls_the_expiry_and_stands_down_active_subs(self):
        from users.models import VendorSubscription

        self._auth(self.admin)
        self._post({'action': 'grant_trial', 'ids': self.ids, 'days': 30})
        resp = self._post({'action': 'expire', 'ids': self.ids})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        for v in self.vendors:
            v.refresh_from_db()
            self.assertIsNone(v.subscription_expiry)
        self.assertFalse(
            VendorSubscription.objects.filter(is_active=True).exists()
        )
        # With no live expiry and the 24h auto-trial still open these read
        # "Trial"; the point of the assertion is that nothing reads "Premium".
        self.assertNotIn('Premium',
                         {v['billing_status'] for v in resp.json()['vendors']})

    # ── set_tier / delete ─────────────────────────────────────────────────

    def test_set_tier(self):
        self._auth(self.admin)
        resp = self._post({'action': 'set_tier', 'ids': self.ids, 'tier': 'PREMIUM'})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        for v in self.vendors:
            v.refresh_from_db()
            self.assertEqual(v.vendor_tier, 'PREMIUM')

    def test_set_tier_rejects_an_unknown_tier(self):
        self._auth(self.admin)
        resp = self._post({'action': 'set_tier', 'ids': self.ids, 'tier': 'GOLD'})
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        self.vendors[0].refresh_from_db()
        self.assertEqual(self.vendors[0].vendor_tier, 'REGULAR')

    def test_delete_removes_the_owner_users_too(self):
        from users.models import VendorProfile

        self._auth(self.admin)
        resp = self._post({'action': 'delete', 'ids': [self.vendors[0].id]})
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.json()['vendors'], [])
        self.assertFalse(VendorProfile.objects.filter(id=self.vendors[0].id).exists())
        self.assertFalse(User.objects.filter(id=self.vendors[0].user_id).exists())
        self.assertEqual(VendorProfile.objects.count(), 2)

    # ── Validation ────────────────────────────────────────────────────────

    def test_unknown_action_is_rejected(self):
        self._auth(self.admin)
        resp = self._post({'action': 'launch_rocket', 'ids': self.ids})
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_empty_ids_is_rejected(self):
        self._auth(self.admin)
        resp = self._post({'action': 'approve', 'ids': []})
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_non_integer_ids_are_rejected(self):
        self._auth(self.admin)
        resp = self._post({'action': 'approve', 'ids': ['abc']})
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_unmatched_ids_return_404(self):
        self._auth(self.admin)
        resp = self._post({'action': 'approve', 'ids': [999999]})
        self.assertEqual(resp.status_code, status.HTTP_404_NOT_FOUND)

    def test_days_is_bounded(self):
        self._auth(self.admin)
        for bad in (0, -5, 10_000):
            resp = self._post({'action': 'grant_trial', 'ids': self.ids, 'days': bad})
            self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST,
                             f'days={bad} should be rejected')
        self.vendors[0].refresh_from_db()
        self.assertIsNone(self.vendors[0].subscription_expiry)
