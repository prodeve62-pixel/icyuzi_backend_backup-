"""Query budget + payload contract for the two home-page card feeds.

`/api/products/home-categories/` and `/api/products/popular/` render the same
product card as the list and feed grids, but they are custom actions, so
`get_serializer_class()` did not hand them `ProductListSerializer` when the
list/feed paths were converted. They kept the full `ProductSerializer`, whose
nested vendor profile runs ~9 queries per product and ships a 4.4 KB profile
with every card.

Measured against production before the fix: home-categories returned 22
categories x 8 products = 168 cards, 1.08 MB of JSON, and took 13.9 s to build
on a cold cache. The existing `ListQueryBudget` did not catch it because it
only covers `/api/products/` and `/api/products/feed/`.

The budgets below are deliberately generous. What matters is that the query
count does NOT scale with the number of cards returned.
"""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from users.models import VendorProfile
from products.models import Product, Category, ProductImage

User = get_user_model()

# Keys the home rows and product cards actually read off a product.
# CategoryProductRows.jsx: name_en/name_rw, price, images, view_count,
# vendor_shop_name, vendor_profile.shop_name; productHref() needs id.
HOME_CARD_FIELDS = {
    'id', 'name_en', 'name_rw', 'price', 'images', 'view_count',
    'vendor_shop_name', 'vendor_profile',
}

# Per-row collections that belong on the detail endpoint, never on a card.
HEAVY_VENDOR_FIELDS = {
    'top_products', 'total_visits', 'visit_breakdown', 'social_links',
    'follower_count', 'completed_orders', 'vendor_rating',
}

LOCMEM = {
    'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'home-feed-budget',
    }
}


@override_settings(CACHES=LOCMEM)
class HomeFeedBudget(TestCase):
    """One vendor per product — the worst case for the nested vendor profile."""

    N_VENDORS = 12

    @classmethod
    def setUpTestData(cls):
        cls.cat = Category.objects.create(name_en='Phones', name_rw='T', slug='phones')
        cls.cat2 = Category.objects.create(name_en='Shoes', name_rw='I', slug='shoes')
        for v in range(cls.N_VENDORS):
            u = User.objects.create_user(
                username=f'v{v}', email=f'v{v}@x.rw', password='x', role='VENDOR')
            VendorProfile.objects.create(
                user=u, shop_name=f'Shop {v}', handle=f'shop{v}', is_approved=True,
                subscription_expiry=timezone.now().date() + timedelta(days=30))
            # Two products per vendor, one in each category, so both categories
            # clear the 5-product floor home_categories requires.
            for i, cat in enumerate((cls.cat, cls.cat2)):
                prod = Product.objects.create(
                    vendor=u, category=cat, name_en=f'P{v}-{i}', name_rw='x',
                    description_en='d', description_rw='d', price=1000, stock=5,
                    view_count=v, embedding=[0.1] * 768)
                ProductImage.objects.create(
                    product=prod, image='products/x.jpg', is_main=True)

    def setUp(self):
        cache.clear()

    def _measure(self, url):
        """Query count for one uncached build of `url`, plus its payload."""
        cache.clear()
        with CaptureQueriesContext(connection) as ctx:
            resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        return len(ctx.captured_queries), resp.json()

    # ── home-categories ──────────────────────────────────────────────────

    def test_home_categories_query_count_does_not_scale_with_card_count(self):
        few, _ = self._measure('/api/products/home-categories/')

        # Double the catalogue; the query count must not follow it.
        for v in range(self.N_VENDORS, self.N_VENDORS * 2):
            u = User.objects.create_user(
                username=f'w{v}', email=f'w{v}@x.rw', password='x', role='VENDOR')
            VendorProfile.objects.create(
                user=u, shop_name=f'Shop {v}', handle=f'wshop{v}', is_approved=True,
                subscription_expiry=timezone.now().date() + timedelta(days=30))
            for i, cat in enumerate((self.cat, self.cat2)):
                prod = Product.objects.create(
                    vendor=u, category=cat, name_en=f'W{v}-{i}', name_rw='x',
                    description_en='d', description_rw='d', price=1000, stock=5,
                    view_count=v, embedding=[0.1] * 768)
                ProductImage.objects.create(
                    product=prod, image='products/x.jpg', is_main=True)

        many, _ = self._measure('/api/products/home-categories/')
        self.assertLessEqual(
            many, few + 2,
            f'query count scales with catalogue size ({few} -> {many}) — the '
            f'full ProductSerializer is back on home-categories',
        )

    def test_home_categories_stays_within_query_budget(self):
        n_queries, rows = self._measure('/api/products/home-categories/')
        cards = [p for row in rows for p in row['products']]
        self.assertTrue(cards, 'home-categories returned no products')
        self.assertLess(
            n_queries, 30,
            f'{n_queries} queries for {len(cards)} cards — budget is <30',
        )

    def test_home_categories_card_keeps_the_fields_the_rows_read(self):
        _, rows = self._measure('/api/products/home-categories/')
        card = rows[0]['products'][0]
        missing = HOME_CARD_FIELDS - set(card)
        self.assertFalse(missing, f'home-categories lost card fields: {missing}')
        self.assertIsNotNone(card['vendor_profile'])
        self.assertIn('shop_name', card['vendor_profile'])

    def test_home_categories_card_drops_the_per_row_collections(self):
        _, rows = self._measure('/api/products/home-categories/')
        vp = rows[0]['products'][0]['vendor_profile']
        leaked = HEAVY_VENDOR_FIELDS & set(vp)
        self.assertFalse(
            leaked, f'home-categories card ships detail-only vendor fields: {leaked}')

    # ── popular ──────────────────────────────────────────────────────────

    def test_popular_stays_within_query_budget(self):
        n_queries, cards = self._measure('/api/products/popular/')
        self.assertTrue(cards, 'popular returned no products')
        self.assertLess(
            n_queries, 30,
            f'{n_queries} queries for {len(cards)} cards — budget is <30',
        )

    def test_popular_card_drops_the_per_row_collections(self):
        _, cards = self._measure('/api/products/popular/')
        leaked = HEAVY_VENDOR_FIELDS & set(cards[0]['vendor_profile'])
        self.assertFalse(
            leaked, f'popular card ships detail-only vendor fields: {leaked}')

    # ── the cached second call must be cheap ─────────────────────────────

    def test_second_call_is_served_from_cache(self):
        self.client.get('/api/products/home-categories/')
        with CaptureQueriesContext(connection) as ctx:
            resp = self.client.get('/api/products/home-categories/')
        self.assertEqual(resp.status_code, 200)
        self.assertLessEqual(
            len(ctx.captured_queries), 1,
            'the 5-minute cache is not being hit on the second request',
        )
