"""Contract + query-budget tests for GET /api/shops/ (the shop directory).

Field list derived by grepping `shop.<field>` / card-prop access across the
frontend's src/components/home/, src/components/product/ShopCard.js and
src/app/shops/ — i.e. what the live UI reads, not what the serializer emits.
"""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.db import connection
from django.utils import timezone

from users.models import VendorProfile, VendorSubscription
from products.models import Product, Category, ProductImage

User = get_user_model()

FRONTEND_SHOP_FIELDS = {
    'id', 'shop_name', 'handle', 'profile_image', 'cover_image',
    'description_en', 'description_rw', 'shop_type', 'is_wholesale',
    'is_verified', 'is_active_subscription', 'subscription_status',
    'plan_name', 'latest_subscription', 'product_count', 'total_views',
    'view_count', 'category', 'category_name_en', 'category_name_rw',
    'category_slug', 'province_name_en', 'province_name_rw',
    'district_name_en', 'district_name_rw', 'sector_name_en', 'sector_name_rw',
}


def _make_shop(i, approved=True):
    u = User.objects.create_user(
        username=f'v{i}', email=f'v{i}@x.rw', password='x', role='VENDOR')
    vp = VendorProfile.objects.create(
        user=u, shop_name=f'Shop {i}', is_approved=approved, handle=f'shop{i}',
        subscription_expiry=timezone.now().date() + timedelta(days=30))
    cat, _ = Category.objects.get_or_create(
        slug='p', defaults={'name_en': 'P', 'name_rw': 'P'})
    p = Product.objects.create(
        vendor=u, category=cat, name_en=f'P{i}', name_rw='x',
        description_en='d', description_rw='d', price=1000, stock=5)
    ProductImage.objects.create(product=p, image='products/x.jpg', is_main=True)
    return vp


class ShopListContract(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.shop = _make_shop(0)
        VendorSubscription.objects.create(
            vendor=cls.shop, package='PREMIUM', status='APPROVED', months=1)

    def _card(self):
        resp = self.client.get('/api/shops/')
        self.assertEqual(resp.status_code, 200)
        results = resp.json()['results']
        self.assertTrue(results)
        return results[0]

    def test_no_frontend_field_is_lost(self):
        missing = FRONTEND_SHOP_FIELDS - set(self._card())
        self.assertFalse(missing, f'shop list lost fields the frontend reads: {missing}')

    def test_tier_badge_data_survives(self):
        """The /shops page reads shop.latest_subscription.package for the
        tier badge, and plan_name for the label. Both must still resolve —
        they are now read from the prefetch cache rather than re-queried."""
        card = self._card()
        self.assertIsNotNone(card['latest_subscription'])
        self.assertEqual(card['latest_subscription']['package'], 'PREMIUM')
        self.assertEqual(card['plan_name'], 'VIP')

    def test_cached_lookup_matches_the_queried_lookup(self):
        """ShopCardSerializer resolves subscriptions from the prefetch cache;
        it must produce exactly what the parent's query-based version did."""
        from users.serializers import VendorProfileSerializer, ShopCardSerializer
        full = VendorProfileSerializer(self.shop, context={'request': None}).data
        card = self._card()
        for f in ('plan_name', 'subscription_status', 'is_active_subscription'):
            self.assertEqual(card[f], full[f], f'{f} diverged from the full serializer')
        self.assertEqual(
            card['latest_subscription']['package'],
            full['latest_subscription']['package'],
        )

    def test_shop_with_no_subscription_returns_none_not_error(self):
        _make_shop(99)
        resp = self.client.get('/api/shops/')
        cards = {c['shop_name']: c for c in resp.json()['results']}
        self.assertIsNone(cards['Shop 99']['latest_subscription'])

    def test_detail_keeps_the_full_profile(self):
        resp = self.client.get(f'/api/shops/{self.shop.id}/')
        self.assertEqual(resp.status_code, 200)
        vp = resp.json()
        for f in ('top_products', 'social_links', 'vendor_rating',
                  'completed_orders', 'total_visits', 'follower_count'):
            self.assertIn(f, vp, f'shop detail lost {f}')


class ShopListQueryBudget(TestCase):
    @classmethod
    def setUpTestData(cls):
        for i in range(50):
            vp = _make_shop(i)
            VendorSubscription.objects.create(
                vendor=vp, package='PREMIUM', status='APPROVED', months=1)

    def _count(self, url):
        self.client.get(url)
        with CaptureQueriesContext(connection) as ctx:
            resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        return len(ctx.captured_queries), len(resp.json()['results'])

    def test_query_count_does_not_scale_with_page_size(self):
        few, n_few = self._count('/api/shops/?page_size=5')
        many, n_many = self._count('/api/shops/?page_size=50')
        self.assertGreater(n_many, n_few)
        self.assertLessEqual(
            many, few + 2,
            f'shop list query count scales with page size ({few} for {n_few}, '
            f'{many} for {n_many}) — an N+1 has been reintroduced',
        )

    def test_within_budget(self):
        n, count = self._count('/api/shops/?page_size=50')
        self.assertEqual(count, 50)
        self.assertLess(n, 15, f'{n} queries for 50 shops — budget is <15 (was 603)')
