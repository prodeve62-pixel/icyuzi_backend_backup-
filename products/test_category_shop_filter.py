"""GET /api/categories/?has_shops=true — categories that contain SHOPS.

The shop directory's filter chips must offer only categories whose shop grid
is non-empty. The default (unfiltered) list stays product-oriented for the
homepage and the category dropdowns.
"""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.db import connection
from django.utils import timezone

from users.models import VendorProfile
from products.models import Category, Product, ProductImage

User = get_user_model()


class CategoryHasShopsFilter(TestCase):
    @classmethod
    def setUpTestData(cls):
        # A: has a visible shop AND products
        cls.cat_a = Category.objects.create(name_en='Phones', name_rw='A', slug='phones')
        # B: has products, but no shop is filed under it
        cls.cat_b = Category.objects.create(name_en='Beverages', name_rw='B', slug='bev')
        # C: has a shop but no products
        cls.cat_c = Category.objects.create(name_en='Services', name_rw='C', slug='svc')
        # D: nothing at all
        cls.cat_d = Category.objects.create(name_en='Empty', name_rw='D', slug='empty')

        def vendor(i, shop_category, approved=True, age_hours=0):
            u = User.objects.create_user(
                username=f'v{i}', email=f'v{i}@x.rw', password='x', role='VENDOR')
            vp = VendorProfile.objects.create(
                user=u, shop_name=f'Shop {i}', is_approved=approved,
                category=shop_category,
                subscription_expiry=timezone.now().date() + timedelta(days=30))
            if age_hours:
                VendorProfile.objects.filter(pk=vp.pk).update(
                    created_at=timezone.now() - timedelta(hours=age_hours))
            return u

        # Two visible shops in A, one in C.
        ua = vendor(1, cls.cat_a)
        vendor(2, cls.cat_a)
        vendor(3, cls.cat_c)

        # A hidden shop in D: never approved and outside the 24h trial window.
        vendor(4, cls.cat_d, approved=False, age_hours=48)

        # Products: 3 in A (one vendor, so product_count must not be inflated
        # by the two shops in A), 1 in B.
        for n in range(3):
            p = Product.objects.create(
                vendor=ua, category=cls.cat_a, name_en=f'PA{n}', name_rw='x',
                description_en='d', description_rw='d', price=100, stock=1)
            ProductImage.objects.create(product=p, image='products/x.jpg')

        ub = vendor(5, None)
        pb = Product.objects.create(
            vendor=ub, category=cls.cat_b, name_en='PB', name_rw='x',
            description_en='d', description_rw='d', price=100, stock=1)
        ProductImage.objects.create(product=pb, image='products/x.jpg')

    def _get(self, url):
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        rows = data['results'] if isinstance(data, dict) else data
        return {r['slug']: r for r in rows}

    def test_has_shops_returns_only_categories_containing_a_visible_shop(self):
        rows = self._get('/api/categories/?has_shops=true')
        self.assertEqual(set(rows), {'phones', 'svc'})

    def test_category_with_products_but_no_shop_is_excluded(self):
        """The exact bug: 'Beverages' has products, so it appeared as a chip,
        but no shop is filed under it — selecting it emptied the grid."""
        self.assertNotIn('bev', self._get('/api/categories/?has_shops=true'))

    def test_category_whose_only_shop_is_hidden_is_excluded(self):
        self.assertNotIn('empty', self._get('/api/categories/?has_shops=true'))

    def test_shop_without_products_still_gets_a_chip(self):
        """A services shop with an empty catalogue is still a shop."""
        rows = self._get('/api/categories/?has_shops=true')
        self.assertIn('svc', rows)
        self.assertEqual(rows['svc']['shop_count'], 1)
        self.assertEqual(rows['svc']['product_count'], 0)

    def test_counts_are_not_inflated_by_each_other(self):
        """product_count and shop_count come from different multi-valued
        relations. If shop_count were a second Count() instead of a subquery,
        the join would fan out and both numbers would be multiplied."""
        rows = self._get('/api/categories/?has_shops=true')
        self.assertEqual(rows['phones']['shop_count'], 2)
        self.assertEqual(rows['phones']['product_count'], 3)

    def test_ordered_by_shop_count_descending(self):
        resp = self.client.get('/api/categories/?has_shops=true')
        counts = [r['shop_count'] for r in resp.json()]
        self.assertEqual(counts, sorted(counts, reverse=True))

    def test_default_list_is_unchanged_and_still_has_homepage_products(self):
        """The homepage and every category dropdown use the unfiltered list —
        it must keep all categories and the homepage_products field."""
        rows = self._get('/api/categories/')
        self.assertEqual(set(rows), {'phones', 'bev', 'svc', 'empty'})
        self.assertIn('homepage_products', rows['phones'])
        self.assertIn('shop_count', rows['phones'])

    def test_shop_directory_payload_omits_homepage_products(self):
        rows = self._get('/api/categories/?has_shops=true')
        self.assertNotIn('homepage_products', rows['phones'])

    def test_has_shops_costs_fewer_queries_than_the_default_list(self):
        """homepage_products runs one random-ordered product query per
        category; the chip list must not pay for it."""
        self.client.get('/api/categories/?has_shops=true')
        with CaptureQueriesContext(connection) as lite:
            self.client.get('/api/categories/?has_shops=true')
        with CaptureQueriesContext(connection) as full:
            self.client.get('/api/categories/')
        self.assertLess(len(lite.captured_queries), len(full.captured_queries))

    def test_flag_accepts_the_usual_truthy_spellings(self):
        for val in ('true', 'True', '1', 'yes'):
            self.assertEqual(
                set(self._get(f'/api/categories/?has_shops={val}')), {'phones', 'svc'},
                f'has_shops={val} not honoured')
        for val in ('false', '0', ''):
            self.assertEqual(
                len(self._get(f'/api/categories/?has_shops={val}')), 4,
                f'has_shops={val} should not filter')
