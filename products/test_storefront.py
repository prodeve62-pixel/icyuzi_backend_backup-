"""Smoke test for the storefront endpoint — runs on the SQLite test settings."""
from datetime import date, time, timedelta

from django.contrib.auth import get_user_model
from rest_framework.test import APIClient, APITestCase
from django.utils import timezone

from products.models import Category, Product, VendorReview
from users.models import (
    VendorBusinessHour, VendorFaq, VendorFollower, VendorHighlight,
    VendorPolicy, VendorProfile, VendorPromotion, VendorSocialLink,
)

User = get_user_model()


class StorefrontTests(APITestCase):
    def setUp(self):
        # JWT-only auth: DRF ignores Django sessions here, so authenticate
        # the APIClient directly rather than via client.force_login().
        self.client = APIClient()
        self.vendor = User.objects.create_user(
            username='shopowner', email='v@x.rw', password='pw', role='VENDOR')
        self.customer = User.objects.create_user(
            username='buyer', email='b@x.rw', password='pw', role='CUSTOMER')
        self.cat = Category.objects.create(name_en='Jerseys', name_rw='Amashati', slug='jerseys')
        self.shop = VendorProfile.objects.create(
            user=self.vendor, shop_name='Made in Rwanda', payment_phone='0788',
            address='KN 2 Ave', handle='madeinrwanda', is_approved=True,
            subscription_expiry=date.today() + timedelta(days=30),
            category=self.cat, founded_year=2021, slogan_en='Authentic sportswear',
            response_time_minutes=60, newsletter_enabled=True,
            video_url='https://youtu.be/abc',
        )

    def _make_product(self, name, price, original=None, views=0):
        return Product.objects.create(
            vendor=self.vendor, category=self.cat, name_en=name, name_rw=name,
            price=price, original_price=original, stock=3, view_count=views,
        )

    def test_empty_shop_hides_every_optional_section(self):
        res = self.client.get(f'/api/shops/{self.shop.pk}/storefront/')
        self.assertEqual(res.status_code, 200)
        sections = res.json()['sections']
        for key in ('gallery', 'faqs', 'highlights', 'hours', 'promotion',
                    'announcement', 'reviews', 'social'):
            self.assertFalse(sections[key], f'{key} should be hidden on an empty shop')
        self.assertTrue(sections['video'])  # video_url is set
        self.assertEqual(res.json()['gallery'], [])
        self.assertIsNone(res.json()['open_now'])

    def test_populated_shop_exposes_sections_and_labels(self):
        p1 = self._make_product('Rayon Jersey', 32000, original=40000, views=99)
        self._make_product('APR Jersey', 35000, views=10)
        VendorFaq.objects.create(vendor=self.shop, question_en='Delivery?', answer_en='Yes')
        VendorHighlight.objects.create(vendor=self.shop, icon='TRUCK', title_en='Fast Delivery')
        VendorPolicy.objects.create(vendor=self.shop, kind='RETURNS', title_en='7 days')
        VendorSocialLink.objects.create(vendor=self.shop, platform='INSTAGRAM', url='https://ig/x')
        VendorBusinessHour.objects.create(
            vendor=self.shop, day=timezone.localtime().weekday(),
            opens_at=time(0, 1), closes_at=time(23, 59))
        VendorPromotion.objects.create(
            vendor=self.shop, placement='BANNER', title_en='20% OFF',
            ends_at=timezone.now() + timedelta(days=2))
        VendorPromotion.objects.create(
            vendor=self.shop, placement='ANNOUNCEMENT', title_en='Free delivery',
            ends_at=timezone.now() - timedelta(days=1))  # expired → must not appear
        VendorReview.objects.create(vendor=self.shop, user=self.customer, rating=5, comment='Great')
        VendorFollower.objects.create(vendor=self.shop, user=self.customer)

        body = self.client.get(f'/api/shops/{self.shop.pk}/storefront/').json()
        s = body['sections']
        self.assertTrue(s['faqs'] and s['highlights'] and s['policies'] and s['social'])
        self.assertTrue(s['hours'] and s['promotion'] and s['reviews'])
        self.assertFalse(s['announcement'], 'expired announcement must not render')
        self.assertTrue(body['open_now'])
        self.assertEqual(body['follower_count'], 1)
        self.assertEqual(body['reviews']['summary']['average_rating'], 5)
        self.assertEqual(len(body['categories']), 1)
        self.assertEqual(body['categories'][0]['product_count'], 2)

        labels = {l['kind'] for row in body['featured_products'] if row['id'] == p1.id
                  for l in row['labels']}
        self.assertIn('DISCOUNT', labels)
        self.assertIn('NEW', labels)
        self.assertIn('BEST_SELLER', labels)

        stat_keys = {row['key'] for row in body['stats']}
        self.assertIn('rating', stat_keys)
        self.assertIn('years_in_business', stat_keys)
        self.assertIn('followers', stat_keys)

    def test_by_handle_matches_by_id(self):
        by_id = self.client.get(f'/api/shops/{self.shop.pk}/storefront/').json()
        by_handle = self.client.get('/api/shops/handle/MadeInRwanda/storefront/').json()
        self.assertEqual(by_id['shop']['id'], by_handle['shop']['id'])

    def test_follow_toggles_and_rejects_self_follow(self):
        self.client.force_authenticate(self.customer)
        r1 = self.client.post(f'/api/shops/{self.shop.pk}/follow/')
        self.assertEqual(r1.json(), {'following': True, 'follower_count': 1})
        r2 = self.client.post(f'/api/shops/{self.shop.pk}/follow/')
        self.assertEqual(r2.json(), {'following': False, 'follower_count': 0})
        self.client.force_authenticate(self.vendor)
        self.assertEqual(self.client.post(f'/api/shops/{self.shop.pk}/follow/').status_code, 400)

    def test_newsletter_requires_optin_and_dedupes(self):
        url = f'/api/shops/{self.shop.pk}/newsletter/'
        self.assertEqual(self.client.post(url, {'email': 'nope'}).status_code, 400)
        self.assertEqual(self.client.post(url, {'email': 'a@b.rw'}).status_code, 201)
        self.assertEqual(self.client.post(url, {'email': 'a@b.rw'}).status_code, 201)
        self.assertEqual(self.shop.newsletter_subscribers.count(), 1)
        self.shop.newsletter_enabled = False
        self.shop.save(update_fields=['newsletter_enabled'])
        self.assertEqual(self.client.post(url, {'email': 'c@d.rw'}).status_code, 400)

    def test_content_editor_is_owner_only_and_replaces_sections(self):
        url = f'/api/shops/{self.shop.pk}/storefront/content/'
        self.client.force_authenticate(self.customer)
        self.assertEqual(self.client.put(url, {}, format='json').status_code, 403)

        self.client.force_authenticate(self.vendor)
        VendorFaq.objects.create(vendor=self.shop, question_en='Old', answer_en='Old')
        VendorHighlight.objects.create(vendor=self.shop, icon='TRUCK', title_en='Keep me')
        res = self.client.put(
            url, {'faqs': [{'question_en': 'New', 'answer_en': 'A', 'order': 0}]},
            format='json')
        self.assertEqual(res.status_code, 200)
        self.assertEqual([f.question_en for f in self.shop.faqs.all()], ['New'])
        # Sections absent from the body are untouched.
        self.assertEqual(self.shop.highlights.count(), 1)

    def test_content_editor_rejects_bad_row_without_partial_write(self):
        self.client.force_authenticate(self.vendor)
        VendorFaq.objects.create(vendor=self.shop, question_en='Keep', answer_en='Keep')
        res = self.client.put(
            f'/api/shops/{self.shop.pk}/storefront/content/',
            {'business_hours': [{'day': 99}]}, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertEqual(self.shop.faqs.count(), 1)

    def test_gallery_delete_is_scoped_to_the_shop(self):
        other_user = User.objects.create_user(username='other', email='o@x.rw', password='pw', role='VENDOR')
        other = VendorProfile.objects.create(
            user=other_user, shop_name='Other', payment_phone='0788', address='x',
            handle='other', is_approved=True,
            subscription_expiry=date.today() + timedelta(days=30))
        from users.models import VendorGalleryImage
        img = VendorGalleryImage.objects.create(vendor=other, image='vendors/gallery/x.jpg')
        self.client.force_authenticate(self.vendor)
        res = self.client.delete(f'/api/shops/{self.shop.pk}/gallery/{img.pk}/')
        self.assertEqual(res.status_code, 404)
        self.assertTrue(VendorGalleryImage.objects.filter(pk=img.pk).exists())
