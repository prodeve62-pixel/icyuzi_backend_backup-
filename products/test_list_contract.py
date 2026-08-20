"""Contract tests: the optimized list payload must not lose a field the
frontend reads, and the detail payload must keep the full vendor profile.

Field lists below were taken from the frontend by grepping actual property
access (`product.<x>` in components/product/ProductCard.js and
`vendor_profile?.<x>` across src/), so they describe what the live UI reads,
not what the serializer happens to emit.
"""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from users.models import VendorProfile
from products.models import Product, Category, ProductImage

User = get_user_model()

# Every vendor_profile key the frontend accesses anywhere.
FRONTEND_VENDOR_FIELDS = {
    'shop_name', 'handle', 'whatsapp_number', 'id', 'phone_number',
    'shop_type', 'is_active_subscription',
    'district_name_en', 'district_name_rw', 'description_rw', 'description_en',
    'user_id', 'total_views', 'product_count', 'province',
    'vendor_tier', 'is_verified', 'has_accepted_terms', 'experience_years',
    'created_at', 'address',
}

# Product keys ProductCard.js reads directly.
FRONTEND_PRODUCT_FIELDS = {
    'id', 'name_en', 'name_rw', 'images', 'vendor_id', 'vendor_profile',
}

# Deliberately absent from LIST payloads since August 2026: the vendor's
# mobile-money payout identity. A catalogue page published it for every vendor
# on the page, to anyone. Checkout reads it for the one vendor being paid from
# GET /api/shops/<vendor_user_id>/payment-details/, and the product DETAIL
# serializer still carries it. See products/test_perf_caching.py.
PAYOUT_FIELDS = {'vendor_email', 'vendor_payment_phone', 'vendor_payment_name'}
PAYOUT_VENDOR_PROFILE_FIELDS = {'email', 'payment_phone', 'payment_name'}


class ListContract(TestCase):
    @classmethod
    def setUpTestData(cls):
        cat = Category.objects.create(name_en='Phones', name_rw='T', slug='phones')
        u = User.objects.create_user(
            username='v', email='v@x.rw', password='x', role='VENDOR')
        VendorProfile.objects.create(
            user=u, shop_name='Shop', is_approved=True, handle='shop',
            subscription_expiry=timezone.now().date() + timedelta(days=30))
        cls.product = Product.objects.create(
            vendor=u, category=cat, name_en='P', name_rw='P',
            description_en='d', description_rw='d', price=1000,
            original_price=2000, stock=5, embedding=[0.1] * 768)
        ProductImage.objects.create(product=cls.product, image='products/x.jpg', is_main=True)

    def _card(self, url):
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        results = resp.json()['results']
        self.assertTrue(results, f'no results from {url}')
        return results[0]

    def test_list_keeps_every_field_the_full_serializer_emits(self):
        """The lean list serializer matches the detail payload at the top
        level, except for the payout fields it deliberately withholds."""
        from products.serializers import ProductSerializer, ProductListSerializer
        detail = set(ProductSerializer().fields)
        listed = set(ProductListSerializer().fields)
        self.assertEqual(
            detail - listed, PAYOUT_FIELDS,
            'ProductListSerializer dropped a field beyond the payout set',
        )
        self.assertFalse(
            listed - detail,
            'ProductListSerializer emits a field the detail serializer does not',
        )

    def test_list_withholds_the_vendor_payout_identity(self):
        for url in ('/api/products/?require_images=true', '/api/products/feed/'):
            card = self._card(url)
            leaked = PAYOUT_FIELDS & set(card)
            self.assertFalse(leaked, f'{url} published payout fields: {leaked}')

            leaked_vp = PAYOUT_VENDOR_PROFILE_FIELDS & set(card['vendor_profile'] or {})
            self.assertFalse(leaked_vp, f'{url} published payout fields in vendor_profile: {leaked_vp}')

    def test_card_fields_present_on_both_list_paths(self):
        for url in ('/api/products/?require_images=true', '/api/products/feed/'):
            card = self._card(url)
            missing = FRONTEND_PRODUCT_FIELDS - set(card)
            self.assertFalse(missing, f'{url} lost product fields: {missing}')

            vp = card['vendor_profile']
            self.assertIsNotNone(vp, f'{url} returned a null vendor_profile')
            missing_vp = FRONTEND_VENDOR_FIELDS - set(vp)
            self.assertFalse(missing_vp, f'{url} lost vendor_profile fields: {missing_vp}')

    def test_aggregates_match_the_unoptimized_values(self):
        """Annotated rating/review_count/sold_count must equal what the
        per-row query version produced."""
        from products.serializers import ProductSerializer
        expected = ProductSerializer(self.product, context={'request': None}).data
        for url in ('/api/products/?require_images=true', '/api/products/feed/'):
            card = self._card(url)
            for f in ('rating', 'review_count', 'sold_count', 'discount_percentage'):
                self.assertEqual(card[f], expected[f], f'{url}: {f} diverged')

    def test_aggregates_correct_with_real_reviews_and_orders(self):
        from products.models import Review
        for i in range(3):
            u = User.objects.create_user(
                username=f'c{i}', email=f'c{i}@x.rw', password='x', role='CUSTOMER')
            Review.objects.create(product=self.product, user=u, rating=i + 2)  # 2,3,4 -> avg 3.0
        card = self._card('/api/products/feed/')
        self.assertEqual(card['review_count'], 3)
        self.assertEqual(card['rating'], 3.0)

    def test_detail_still_uses_full_vendor_profile(self):
        resp = self.client.get(f'/api/products/{self.product.id}/')
        self.assertEqual(resp.status_code, 200)
        vp = resp.json()['vendor_profile']
        for f in ('completed_orders', 'vendor_rating', 'top_products',
                  'latest_subscription', 'social_links'):
            self.assertIn(f, vp, f'detail page lost {f}')

    def test_embedding_never_leaks_into_the_payload(self):
        card = self._card('/api/products/feed/')
        self.assertNotIn('embedding', card)

    def test_deferred_embedding_still_readable_when_asked_for(self):
        """defer() must not break the AI assistant's access to the column."""
        p = Product.objects.get(pk=self.product.pk)
        self.assertEqual(len(p.embedding), 768)


class ListQueryBudget(TestCase):
    """Regression guard: product listing must stay O(1) in queries, not O(n).

    Before the ProductListSerializer work a 24-product page ran 561 queries —
    roughly 23 per card — because the nested vendor profile and three
    aggregate fields each queried per row. On Railway's MySQL (~1-3 ms per
    round trip) that alone cost 0.6-1.7 s before any serialization.

    These budgets are deliberately generous. What matters is that the number
    does NOT scale with page size: if adding a product adds a query, a new
    N+1 has been introduced and this test should fail.
    """

    @classmethod
    def setUpTestData(cls):
        cat = Category.objects.create(name_en='Phones', name_rw='T', slug='phones')
        # One vendor per product — the worst case for the nested vendor profile.
        for v in range(24):
            u = User.objects.create_user(
                username=f'v{v}', email=f'v{v}@x.rw', password='x', role='VENDOR')
            VendorProfile.objects.create(
                user=u, shop_name=f'Shop {v}', is_approved=True,
                subscription_expiry=timezone.now().date() + timedelta(days=30))
            prod = Product.objects.create(
                vendor=u, category=cat, name_en=f'P{v}', name_rw='x',
                description_en='d', description_rw='d', price=1000, stock=5,
                embedding=[0.1] * 768)
            ProductImage.objects.create(product=prod, image='products/x.jpg', is_main=True)

    def _count(self, url):
        from django.test.utils import CaptureQueriesContext
        from django.db import connection
        self.client.get(url)  # warm the feed-id cache so we measure steady state
        with CaptureQueriesContext(connection) as ctx:
            resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        return len(ctx.captured_queries), len(resp.json()['results'])

    def test_list_query_count_does_not_scale_with_page_size(self):
        few, n_few = self._count('/api/products/?require_images=true&page_size=4')
        many, n_many = self._count('/api/products/?require_images=true&page_size=24')
        self.assertGreater(n_many, n_few, 'page_size did not change the result count')
        self.assertLessEqual(
            many, few + 2,
            f'query count scales with page size ({few} for {n_few} products, '
            f'{many} for {n_many}) — an N+1 has been reintroduced',
        )

    def test_list_stays_within_query_budget(self):
        n_queries, n_products = self._count('/api/products/?require_images=true&page_size=24')
        self.assertEqual(n_products, 24)
        self.assertLess(
            n_queries, 25,
            f'{n_queries} queries for 24 products — budget is <25 (was 555 before '
            f'ProductListSerializer)',
        )

    def test_feed_stays_within_query_budget(self):
        n_queries, n_products = self._count('/api/products/feed/?page_size=24')
        self.assertEqual(n_products, 24)
        self.assertLess(
            n_queries, 30,
            f'{n_queries} queries for 24 products — budget is <30 (was 561 before '
            f'ProductListSerializer)',
        )
