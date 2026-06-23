"""
delivery/tests.py

Round-trip tests for the three assertions in the task brief:

  1. assign_driver stores a DeliveryDriver FK whose .user == the driver user
     (not a raw User FK — confirms no User-vs-DeliveryDriver pk mismatch).

  2. GET /api/delivery/deliveries/ authenticated as the driver returns the
     assigned delivery in a 200 response (get_queryset → filter(driver__user=user)).
     ?driver=me is also tested as a no-op query param.

  3. GET  /api/delivery/drivers/me/ returns the driver's own profile (200).
     PATCH /api/delivery/drivers/me/ toggles is_online / is_available (200).

Run with:
    python manage.py test delivery.tests --verbosity=2
"""

from django.test import TestCase
from django.contrib.auth import get_user_model
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from users.models import VendorProfile
from orders.models import Order
from delivery.models import Delivery, DeliveryDriver

User = get_user_model()


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

def _jwt(user):
    """Return a Bearer token string for *user*."""
    return str(RefreshToken.for_user(user).access_token)


def _client(user):
    """Return an authenticated APIClient for *user*."""
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION=f'Bearer {_jwt(user)}')
    return c


# ---------------------------------------------------------------------------
# Fixtures (shared across all tests in this module)
# ---------------------------------------------------------------------------

class DeliveryDriverAssignmentTests(TestCase):
    """
    Tests that verify the assign_driver → driver queryset → drivers/me flow.
    """

    @classmethod
    def setUpTestData(cls):
        # ── Vendor ──────────────────────────────────────────────────────────
        cls.vendor_user = User.objects.create_user(
            username='vendor_test',
            email='vendor@test.local',
            password='vendorpass123',
            role='VENDOR',
        )
        # VendorProfile.is_approved=True so the vendor passes IsVendor
        # and get_queryset scopes deliveries to vendor_profile correctly.
        cls.vendor_profile = VendorProfile.objects.create(
            user=cls.vendor_user,
            shop_name='Test Shop',
            is_approved=True,
        )

        # ── Driver ──────────────────────────────────────────────────────────
        cls.driver_user = User.objects.create_user(
            username='driver_test',
            email='driver@test.local',
            password='driverpass123',
            role='DRIVER',
        )
        # is_active=True so assign_driver's get_object_or_404(is_active=True) passes
        # is_approved=True so IsDriverRole / IsVendorOrDriverOrAdmin passes
        cls.delivery_driver = DeliveryDriver.objects.create(
            user=cls.driver_user,
            phone_number='+250700000001',
            vehicle_type='Motorcycle',
            vehicle_plate='RAC001A',
            is_active=True,
            is_approved=True,
            current_status='AVAILABLE',
            is_online=True,
            is_available=True,
        )

        # ── Order ────────────────────────────────────────────────────────────
        cls.order = Order.objects.create(
            customer=cls.vendor_user,   # customer can be any user for this test
            shipping_address='Test address, Kigali',
            total_amount=5000,
            status='PENDING',
        )

        # ── Delivery in REQUESTED state ──────────────────────────────────────
        cls.delivery = Delivery.objects.create(
            order=cls.order,
            vendor=cls.vendor_profile,
            status='REQUESTED',
            pickup_address='Vendor address',
            delivery_address='Customer address',
        )

    # ------------------------------------------------------------------
    # Test 1: assign_driver FK integrity
    # ------------------------------------------------------------------

    def test_assign_driver_stores_delivery_driver_fk(self):
        """
        POST /api/delivery/deliveries/{id}/assign_driver/
        The resulting Delivery.driver must be a DeliveryDriver whose .user
        matches the driver user — not a raw User FK.
        """
        vendor_client = _client(self.vendor_user)
        url = f'/api/delivery/deliveries/{self.delivery.id}/assign_driver/'
        # assign_driver now accepts User.id (consistent with DriverProfileSerializer.id)
        resp = vendor_client.post(url, {'driver': self.driver_user.pk}, format='json')

        self.assertEqual(resp.status_code, 200, msg=f'assign_driver failed: {resp.data}')

        self.delivery.refresh_from_db()

        # delivery.driver is a DeliveryDriver instance
        self.assertIsNotNone(self.delivery.driver, 'Delivery.driver must not be None after assignment')
        self.assertIsInstance(self.delivery.driver, DeliveryDriver,
                              'Delivery.driver must be a DeliveryDriver, not a User')

        # The DeliveryDriver's user must be the driver user
        self.assertEqual(
            self.delivery.driver.user_id, self.driver_user.pk,
            'Delivery.driver.user must equal the driver user — pk mismatch would break get_queryset',
        )

        # Delivery.driver_id (the FK column) must equal DeliveryDriver.pk, not User.pk
        self.assertEqual(
            self.delivery.driver_id, self.delivery_driver.pk,
            'Delivery.driver_id must equal DeliveryDriver.pk, not User.pk',
        )

    # ------------------------------------------------------------------
    # Test 2: driver sees their delivery via GET /api/delivery/deliveries/
    # ------------------------------------------------------------------

    def test_driver_list_returns_assigned_delivery(self):
        """
        GET /api/delivery/deliveries/ authenticated as the driver must return
        the assigned delivery (not an empty list).
        get_queryset → filter(driver__user=request.user)
        """
        # Ensure the delivery is assigned to this driver
        self.delivery.driver = self.delivery_driver
        self.delivery.status = 'ASSIGNED'
        self.delivery.save(update_fields=['driver', 'status'])

        driver_client = _client(self.driver_user)
        resp = driver_client.get('/api/delivery/deliveries/')

        self.assertEqual(resp.status_code, 200, msg=f'list failed: {resp.data}')

        # Handle both paginated and non-paginated responses
        results = resp.data.get('results', resp.data)
        self.assertIsInstance(results, list)
        self.assertEqual(len(results), 1, f'Expected 1 delivery, got {len(results)}')
        self.assertEqual(results[0]['id'], self.delivery.id)

    def test_driver_list_with_driver_me_param_returns_assigned_delivery(self):
        """
        ?driver=me is a no-op hint; JWT scoping already filters by user.
        Must return the same row as the bare list endpoint.
        """
        self.delivery.driver = self.delivery_driver
        self.delivery.status = 'ASSIGNED'
        self.delivery.save(update_fields=['driver', 'status'])

        driver_client = _client(self.driver_user)
        resp = driver_client.get('/api/delivery/deliveries/?driver=me')

        self.assertEqual(resp.status_code, 200, msg=f'list?driver=me failed: {resp.data}')

        results = resp.data.get('results', resp.data)
        self.assertIsInstance(results, list)
        self.assertEqual(len(results), 1, f'Expected 1 delivery with ?driver=me, got {len(results)}')
        self.assertEqual(results[0]['id'], self.delivery.id)

    def test_unassigned_driver_gets_empty_list(self):
        """
        A driver with no assigned deliveries must get 200 [] — not 403.
        """
        other_driver_user = User.objects.create_user(
            username='other_driver', email='other@test.local', password='x', role='DRIVER',
        )
        DeliveryDriver.objects.create(
            user=other_driver_user, phone_number='+250700000002',
            vehicle_type='Car', vehicle_plate='RAC002A',
            is_active=True, is_approved=True, current_status='AVAILABLE',
        )

        client = _client(other_driver_user)
        resp = client.get('/api/delivery/deliveries/')

        self.assertEqual(resp.status_code, 200, msg=f'Unassigned driver list failed: {resp.data}')
        results = resp.data.get('results', resp.data)
        self.assertEqual(results, [], f'Expected empty list for unassigned driver, got {results}')

    # ------------------------------------------------------------------
    # Test 3: GET /PATCH /api/delivery/drivers/me/
    # ------------------------------------------------------------------

    def test_drivers_me_get(self):
        """
        GET /api/delivery/drivers/me/ must return the driver's own profile (200).
        """
        driver_client = _client(self.driver_user)
        resp = driver_client.get('/api/delivery/drivers/me/')

        self.assertEqual(resp.status_code, 200, msg=f'drivers/me/ GET failed: {resp.data}')
        # id in the response is User.pk (consistent with DriverProfileSerializer)
        self.assertEqual(resp.data['id'], self.driver_user.pk,
                         'drivers/me/ id must be User.pk')
        # user field must also be User.pk
        self.assertEqual(resp.data['user'], self.driver_user.pk,
                         'drivers/me/ user field must be User.pk')

    def test_drivers_me_patch_is_online(self):
        """
        PATCH /api/delivery/drivers/me/ with is_online=false must set
        is_available=False and current_status='OFFLINE'.
        """
        driver_client = _client(self.driver_user)
        resp = driver_client.patch(
            '/api/delivery/drivers/me/',
            {'is_online': False},
            format='json',
        )

        self.assertEqual(resp.status_code, 200, msg=f'drivers/me/ PATCH failed: {resp.data}')
        self.assertFalse(resp.data['is_online'])
        self.assertFalse(resp.data['is_available'])
        self.assertEqual(resp.data['current_status'], 'OFFLINE')

        # Persisted to DB
        self.delivery_driver.refresh_from_db()
        self.assertFalse(self.delivery_driver.is_online)
        self.assertFalse(self.delivery_driver.is_available)

    def test_drivers_me_patch_is_available(self):
        """
        PATCH /api/delivery/drivers/me/ with is_available=true must bring
        the driver back ONLINE and AVAILABLE.
        """
        # Start offline
        self.delivery_driver.is_online = False
        self.delivery_driver.is_available = False
        self.delivery_driver.current_status = 'OFFLINE'
        self.delivery_driver.save(update_fields=['is_online', 'is_available', 'current_status', 'updated_at'])

        driver_client = _client(self.driver_user)
        resp = driver_client.patch(
            '/api/delivery/drivers/me/',
            {'is_available': True},
            format='json',
        )

        self.assertEqual(resp.status_code, 200, msg=f'drivers/me/ PATCH (available) failed: {resp.data}')
        self.assertTrue(resp.data['is_online'])
        self.assertTrue(resp.data['is_available'])
        self.assertEqual(resp.data['current_status'], 'AVAILABLE')

    def test_drivers_me_returns_404_without_driver_profile(self):
        """
        A DRIVER-role user with no DeliveryDriver row must get 404 from
        drivers/me/ — not a 500 RelatedObjectDoesNotExist crash.
        """
        bare_user = User.objects.create_user(
            username='bare_driver', email='bare@test.local', password='x', role='DRIVER',
        )
        resp = _client(bare_user).get('/api/delivery/drivers/me/')
        self.assertEqual(resp.status_code, 404)

    # ------------------------------------------------------------------
    # Test 4: vendor cannot see deliveries assigned to the driver
    # ------------------------------------------------------------------

    def test_vendor_cannot_see_other_vendors_deliveries(self):
        """
        Vendor queryset is scoped to vendor=user.vendor_profile.
        A second vendor must not see the first vendor's deliveries.
        """
        second_vendor_user = User.objects.create_user(
            username='vendor2', email='vendor2@test.local', password='x', role='VENDOR',
        )
        VendorProfile.objects.create(
            user=second_vendor_user, shop_name='Shop 2', is_approved=True,
        )

        resp = _client(second_vendor_user).get('/api/delivery/deliveries/')
        self.assertEqual(resp.status_code, 200)
        results = resp.data.get('results', resp.data)
        self.assertEqual(results, [], 'Second vendor must not see first vendor deliveries')
