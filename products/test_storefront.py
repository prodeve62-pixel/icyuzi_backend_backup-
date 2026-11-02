"""Smoke test for the storefront endpoint — runs on the SQLite test settings."""
from datetime import date, time, timedelta

import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings

from django.contrib.auth import get_user_model
from rest_framework.test import APIClient, APITestCase
from django.utils import timezone

from products.models import Category, Product, ProductImage, VendorReview
from users.models import (
    VendorBusinessHour, VendorFaq, VendorFollower, VendorHighlight,
    VendorPolicy, VendorProfile, VendorPromotion, VendorSocialLink,
)
from products.storefront import SHOP_TZ, compute_open_now
from products.storefront_cache import invalidate_storefront

User = get_user_model()

# Smallest valid GIF — enough for ImageField validation in upload tests.
_GIF_BYTES = (
    b'GIF87a\x01\x00\x01\x00\x80\x01\x00\x00\x00\x00\xff\xff\xff'
    b',\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02L\x01\x00;'
)


# Upload tests write real files. Without a temp MEDIA_ROOT they land in the
# repo's media/ directory and get committed by accident.
@override_settings(MEDIA_ROOT=tempfile.mkdtemp(prefix='icyuzi-test-media-'))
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

    def _make_product(self, name, price, original=None, views=0, with_image=True):
        """Create a product. `with_image=False` simulates a mid-upload row,
        which every customer-facing surface must hide."""
        product = Product.objects.create(
            vendor=self.vendor, category=self.cat, name_en=name, name_rw=name,
            price=price, original_price=original, stock=3, view_count=views,
        )
        if with_image:
            ProductImage.objects.create(product=product, image='products/x.jpg', is_main=True)
        return product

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
        # A product with several images must still count once per category.
        multi = self._make_product('Mukura Jersey', 30000, views=5)
        ProductImage.objects.create(product=multi, image='products/y.jpg')
        ProductImage.objects.create(product=multi, image='products/z.jpg')
        self._make_product('Training Kit', 25000, views=2)
        VendorFaq.objects.create(vendor=self.shop, question_en='Delivery?', answer_en='Yes')
        VendorHighlight.objects.create(vendor=self.shop, icon='TRUCK', title_en='Fast Delivery')
        VendorPolicy.objects.create(vendor=self.shop, kind='RETURNS', title_en='7 days')
        VendorSocialLink.objects.create(vendor=self.shop, platform='INSTAGRAM', url='https://ig/x')
        VendorBusinessHour.objects.create(
            vendor=self.shop, day=timezone.now().astimezone(SHOP_TZ).weekday(),
            opens_at=time(0, 0), closes_at=time(0, 0))  # open around the clock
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
        self.assertEqual(body['categories'][0]['product_count'], 4)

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

    def test_vendor_can_edit_social_links(self):
        """The storefront renders "Connect With Us", so the vendor must be able
        to fill it without an admin — same rule as every other section."""
        from users.models import VendorSocialLink
        url = f'/api/shops/{self.shop.pk}/storefront/content/'
        self.client.force_authenticate(self.vendor)

        res = self.client.put(url, {'social_links': [
            {'platform': 'INSTAGRAM', 'url': 'https://instagram.com/madeinrwanda', 'order': 0},
            {'platform': 'TIKTOK', 'url': 'https://tiktok.com/@madeinrwanda', 'label': 'Our TikTok', 'order': 1},
        ]}, format='json')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(
            [(l.platform, l.label) for l in self.shop.social_links.all()],
            [('INSTAGRAM', ''), ('TIKTOK', 'Our TikTok')],
        )

        # Rows keep their id across an edit, and dropped rows are removed.
        kept = self.shop.social_links.first()
        res = self.client.put(url, {'social_links': [
            {'id': kept.id, 'platform': 'INSTAGRAM', 'url': 'https://instagram.com/mir', 'order': 0},
        ]}, format='json')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(self.shop.social_links.count(), 1)
        self.assertEqual(self.shop.social_links.first().id, kept.id)

        # And the public payload reflects it.
        self.client.force_authenticate(None)
        body = self.client.get(f'/api/shops/{self.shop.pk}/storefront/').data
        self.assertEqual(len(body['social_links']), 1)
        self.assertTrue(body['sections']['social'])

    def test_social_links_are_owner_only(self):
        url = f'/api/shops/{self.shop.pk}/storefront/content/'
        self.client.force_authenticate(self.customer)
        res = self.client.put(url, {'social_links': [
            {'platform': 'FACEBOOK', 'url': 'https://facebook.com/spoof'},
        ]}, format='json')
        self.assertEqual(res.status_code, 403)
        self.assertEqual(self.shop.social_links.count(), 0)

    def test_vendor_can_set_banner_perks(self):
        """The two reassurance chips beside the offer ("Free Delivery in
        Kigali") belong to the promotion, so they save with it."""
        from users.models import VendorPromotion
        url = f'/api/shops/{self.shop.pk}/storefront/content/'
        self.client.force_authenticate(self.vendor)

        res = self.client.put(url, {'promotions': [{
            'placement': 'BANNER',
            'badge_en': '20% OFF',
            'title_en': 'ON TEAM JERSEYS',
            'subtitle_en': 'THIS WEEKEND ONLY!',
            'perk_1_icon': 'TRUCK', 'perk_1_label_en': 'Free Delivery in Kigali',
            'perk_2_icon': 'SHIELD', 'perk_2_label_en': 'Quality Guaranteed',
        }]}, format='json')
        self.assertEqual(res.status_code, 200, res.data)

        promo = VendorPromotion.objects.get(vendor=self.shop)
        self.assertEqual(promo.perk_1_label_en, 'Free Delivery in Kigali')
        self.assertEqual(promo.perk_2_icon, 'SHIELD')

        # And they reach the storefront payload the banner reads.
        self.client.force_authenticate(None)
        body = self.client.get(f'/api/shops/{self.shop.pk}/storefront/').data
        banner = body['promotions'][0]
        self.assertEqual(banner['perk_1_label_en'], 'Free Delivery in Kigali')
        self.assertEqual(banner['perk_2_label_en'], 'Quality Guaranteed')

    def test_banner_perks_are_optional(self):
        """A promotion without them is still valid — the banner just closes up."""
        url = f'/api/shops/{self.shop.pk}/storefront/content/'
        self.client.force_authenticate(self.vendor)
        res = self.client.put(url, {'promotions': [
            {'placement': 'BANNER', 'title_en': 'Sale'},
        ]}, format='json')
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(self.shop.promotions.first().perk_1_label_en, '')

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

    def test_rails_are_suppressed_for_a_tiny_catalogue(self):
        """Below MIN_PRODUCTS_FOR_RAILS the grid alone is the storefront."""
        for n in range(3):
            self._make_product(f'Item {n}', 1000 + n)
        body = self.client.get(f'/api/shops/{self.shop.pk}/storefront/').json()
        self.assertEqual(body['featured_products'], [])
        self.assertEqual(body['latest_products'], [])
        self.assertFalse(body['sections']['featured'])
        self.assertFalse(body['sections']['latest'])

    def test_new_arrivals_never_repeats_a_featured_product(self):
        for n in range(8):
            self._make_product(f'Item {n}', 1000 + n, views=n)
        body = self.client.get(f'/api/shops/{self.shop.pk}/storefront/').json()
        featured = {p['id'] for p in body['featured_products']}
        latest = {p['id'] for p in body['latest_products']}
        self.assertTrue(featured)
        self.assertEqual(featured & latest, set())

    def test_imageless_products_are_hidden_from_rails_and_categories(self):
        """A product mid-upload must not appear as a blank featured card."""
        for n in range(5):
            self._make_product(f'No image {n}', 2000 + n, with_image=False)
        body = self.client.get(f'/api/shops/{self.shop.pk}/storefront/').json()
        self.assertEqual(body['featured_products'], [])
        self.assertEqual(body['latest_products'], [])
        self.assertEqual(body['categories'], [])

    def test_featured_never_swallows_a_small_catalogue(self):
        """Featured is a selection, not the grid repeated — New Arrivals must
        still have products left to show."""
        for n in range(6):
            self._make_product(f'Item {n}', 1000 + n, views=n)
        body = self.client.get(f'/api/shops/{self.shop.pk}/storefront/').json()
        self.assertEqual(len(body['featured_products']), 3)
        self.assertTrue(body['latest_products'])

    def test_content_sync_preserves_row_ids_and_uploaded_files(self):
        """Editing a promotion's text must not discard its banner image.

        The editor sends rows back with their id; a delete-all-then-recreate
        save would mint a new PK and orphan the uploaded file.
        """
        promo = VendorPromotion.objects.create(
            vendor=self.shop, placement='BANNER', title_en='Old title',
            image='vendors/promotions/banner.jpg')
        self.client.force_authenticate(self.vendor)
        res = self.client.put(
            f'/api/shops/{self.shop.pk}/storefront/content/',
            {'promotions': [{'id': promo.pk, 'placement': 'BANNER', 'title_en': 'New title'}]},
            format='json')
        self.assertEqual(res.status_code, 200)
        promo.refresh_from_db()
        self.assertEqual(promo.title_en, 'New title')
        self.assertEqual(promo.image.name, 'vendors/promotions/banner.jpg')
        self.assertEqual(self.shop.promotions.count(), 1)

    def test_content_sync_ignores_a_row_id_from_another_shop(self):
        other_user = User.objects.create_user(username='other2', email='o2@x.rw', password='pw', role='VENDOR')
        other = VendorProfile.objects.create(
            user=other_user, shop_name='Other', payment_phone='0788', address='x',
            handle='other2', is_approved=True,
            subscription_expiry=date.today() + timedelta(days=30))
        foreign = VendorFaq.objects.create(vendor=other, question_en='Theirs', answer_en='Theirs')

        self.client.force_authenticate(self.vendor)
        res = self.client.put(
            f'/api/shops/{self.shop.pk}/storefront/content/',
            {'faqs': [{'id': foreign.pk, 'question_en': 'Mine', 'answer_en': 'Mine'}]},
            format='json')
        self.assertEqual(res.status_code, 200)
        foreign.refresh_from_db()
        # Untouched, and the row landed on the caller's own shop as a new one.
        self.assertEqual(foreign.question_en, 'Theirs')
        self.assertEqual(foreign.vendor_id, other.pk)
        self.assertEqual([f.question_en for f in self.shop.faqs.all()], ['Mine'])

    def test_content_sync_can_move_a_weekday_to_a_new_row(self):
        """Deletes must run before inserts or unique(vendor, day) collides."""
        old = VendorBusinessHour.objects.create(
            vendor=self.shop, day=2, opens_at=time(8, 0), closes_at=time(17, 0))
        self.client.force_authenticate(self.vendor)
        res = self.client.put(
            f'/api/shops/{self.shop.pk}/storefront/content/',
            {'business_hours': [{'day': 2, 'opens_at': '09:00', 'closes_at': '18:00'}]},
            format='json')
        self.assertEqual(res.status_code, 200)
        self.assertFalse(VendorBusinessHour.objects.filter(pk=old.pk).exists())
        row = self.shop.business_hours.get()
        self.assertEqual((row.day, row.opens_at), (2, time(9, 0)))

    def test_content_sync_rejects_a_duplicated_weekday(self):
        self.client.force_authenticate(self.vendor)
        res = self.client.put(
            f'/api/shops/{self.shop.pk}/storefront/content/',
            {'business_hours': [{'day': 1, 'is_closed': True}, {'day': 1, 'is_closed': False}]},
            format='json')
        self.assertEqual(res.status_code, 400)
        self.assertEqual(self.shop.business_hours.count(), 0)

    def test_gallery_caption_edit_is_owner_scoped(self):
        from users.models import VendorGalleryImage
        img = VendorGalleryImage.objects.create(vendor=self.shop, image='vendors/gallery/a.jpg')
        url = f'/api/shops/{self.shop.pk}/gallery/{img.pk}/'

        self.client.force_authenticate(self.customer)
        self.assertEqual(self.client.patch(url, {'caption_en': 'Hack'}, format='json').status_code, 403)

        self.client.force_authenticate(self.vendor)
        res = self.client.patch(url, {'caption_en': 'Our storefront', 'order': 3}, format='json')
        self.assertEqual(res.status_code, 200)
        img.refresh_from_db()
        self.assertEqual((img.caption_en, img.order), ('Our storefront', 3))

    def test_promotion_image_upload_is_owner_scoped(self):
        promo = VendorPromotion.objects.create(vendor=self.shop, placement='BANNER', title_en='Sale')
        url = f'/api/shops/{self.shop.pk}/promotions/{promo.pk}/image/'

        self.client.force_authenticate(self.customer)
        self.assertEqual(self.client.post(url, {}, format='multipart').status_code, 403)

        self.client.force_authenticate(self.vendor)
        self.assertEqual(self.client.post(url, {}, format='multipart').status_code, 400)

        upload = SimpleUploadedFile('b.gif', _GIF_BYTES, content_type='image/gif')
        res = self.client.post(url, {'image': upload}, format='multipart')
        self.assertEqual(res.status_code, 200)
        promo.refresh_from_db()
        self.assertTrue(promo.image.name)


class StorefrontMobileContractTests(APITestCase):
    """Fields the mobile client reads that the web client does not.

    Both defects here were found by pointing a second client at the same
    payload: the web app happens not to read these, so nothing caught them.
    """

    def setUp(self):
        self.client = APIClient()
        self.vendor = User.objects.create_user(
            username='mobowner', email='mv@x.rw', password='pw', role='VENDOR')
        self.cat = Category.objects.create(name_en='Shoes', name_rw='Inkweto', slug='shoes')
        self.shop = VendorProfile.objects.create(
            user=self.vendor, shop_name='Kigali Kicks', handle='kigalikicks',
            is_approved=True, subscription_expiry=date.today() + timedelta(days=30),
            category=self.cat,
        )
        # A sibling store so related_stores is non-empty.
        self.other_vendor = User.objects.create_user(
            username='sibling', email='sib@x.rw', password='pw', role='VENDOR')
        self.sibling = VendorProfile.objects.create(
            user=self.other_vendor, shop_name='Nyabugogo Kicks', handle='nyabugogokicks',
            is_approved=True, subscription_expiry=date.today() + timedelta(days=30),
            category=self.cat,
        )

    def _payload(self):
        res = self.client.get(f'/api/shops/{self.shop.pk}/storefront/')
        self.assertEqual(res.status_code, 200)
        return res.json()

    # ── related stores carry their openness ──────────────────────────
    def test_related_store_rows_say_whether_they_are_open(self):
        """Without these a client that defaults to "closed" marks the whole
        rail closed — every row here has already passed _public_shop_q()."""
        rows = self._payload()['related_stores']
        self.assertTrue(rows, 'expected a sibling store')
        row = rows[0]
        self.assertIn('is_approved', row)
        self.assertIn('subscription_status', row)
        self.assertTrue(row['is_approved'])
        self.assertEqual(row['subscription_status'], 'Active')

    def test_related_store_openness_costs_no_extra_query(self):
        """The two fields must read columns already loaded. If this starts
        scaling with the number of related stores, an N+1 has crept in."""
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        self.client.get(f'/api/shops/{self.shop.pk}/storefront/')  # warm the cache path
        invalidate_storefront(self.shop.pk)
        with CaptureQueriesContext(connection) as few:
            self.client.get(f'/api/shops/{self.shop.pk}/storefront/')

        for i in range(5):
            user = User.objects.create_user(
                username=f'sib{i}', email=f'sib{i}@x.rw', password='pw', role='VENDOR')
            VendorProfile.objects.create(
                user=user, shop_name=f'Store {i}', handle=f'store{i}',
                is_approved=True, subscription_expiry=date.today() + timedelta(days=30),
                category=self.cat)
        invalidate_storefront(self.shop.pk)
        with CaptureQueriesContext(connection) as many:
            body = self.client.get(f'/api/shops/{self.shop.pk}/storefront/').json()

        self.assertGreater(len(body['related_stores']), 1)
        self.assertLessEqual(
            len(many.captured_queries), len(few.captured_queries) + 2,
            'related-store openness is querying per row',
        )

    def test_subscription_status_matches_the_profile_serializer(self):
        """One visibility rule, two readers. If they diverge, a store reads
        open in one payload and closed in the other."""
        from users.serializers import VendorProfileSerializer

        row = next(r for r in self._payload()['related_stores'] if r['id'] == self.sibling.pk)
        self.assertEqual(
            row['subscription_status'],
            VendorProfileSerializer(self.sibling).data['subscription_status'],
        )

    # ── announcements carry the names the client reads ───────────────
    def test_announcement_exposes_message_and_link_aliases(self):
        VendorPromotion.objects.create(
            vendor=self.shop, placement='ANNOUNCEMENT',
            title_en='Free delivery this week', title_rw='Ubwikorezi ku buntu',
            cta_url='https://icyuzi.rw/shops',
        )
        invalidate_storefront(self.shop.pk)
        announcements = self._payload()['announcements']
        self.assertEqual(len(announcements), 1)
        row = announcements[0]
        # The aliases the mobile client reads …
        self.assertEqual(row['message_en'], 'Free delivery this week')
        self.assertEqual(row['message_rw'], 'Ubwikorezi ku buntu')
        self.assertEqual(row['link'], 'https://icyuzi.rw/shops')
        # … alongside the original names the web client and editor use.
        self.assertEqual(row['title_en'], 'Free delivery this week')
        self.assertEqual(row['cta_url'], 'https://icyuzi.rw/shops')

    def test_promo_banners_are_not_padded_with_announcement_aliases(self):
        """The aliases exist for one placement; a banner has no use for them."""
        VendorPromotion.objects.create(
            vendor=self.shop, placement='BANNER', title_en='20% off')
        invalidate_storefront(self.shop.pk)
        banner = self._payload()['promotions'][0]
        self.assertNotIn('message_en', banner)
        self.assertNotIn('link', banner)

    # ── things the brief asked us to confirm ─────────────────────────
    def test_open_now_is_null_when_the_shop_set_no_hours(self):
        """Not False — a client showing a Closed pill for every shop that
        never configured hours would be lying about most of the catalogue."""
        self.assertIsNone(self._payload()['open_now'])

    def test_storefront_is_readable_anonymously(self):
        self.client.force_authenticate(user=None)
        self.assertEqual(
            self.client.get(f'/api/shops/{self.shop.pk}/storefront/').status_code, 200)


class ComputeOpenNowTests(APITestCase):
    """Opening hours are Kigali wall-clock times; the server runs on UTC."""

    WEEK = [{'day': d, 'opens_at': '08:00:00', 'closes_at': '18:00:00', 'is_closed': False}
            for d in range(7)]

    @staticmethod
    def utc(day, hour, minute=0):
        # 2026-11-02 is a Monday; Kigali is UTC+2.
        from datetime import datetime, timezone as tz
        return datetime(2026, 11, 2 + day, hour, minute, tzinfo=tz.utc)

    def test_opening_hour_uses_kigali_time(self):
        # 08:30 in Kigali is 06:30 UTC — a UTC clock would still say closed.
        self.assertTrue(compute_open_now(self.WEEK, self.utc(0, 6, 30)))
        # 07:30 in Kigali: not open yet.
        self.assertFalse(compute_open_now(self.WEEK, self.utc(0, 5, 30)))

    def test_closing_hour_uses_kigali_time(self):
        # 18:30 in Kigali is 16:30 UTC — a UTC clock would still say open.
        self.assertFalse(compute_open_now(self.WEEK, self.utc(0, 16, 30)))
        self.assertTrue(compute_open_now(self.WEEK, self.utc(0, 15, 30)))

    def test_closed_day(self):
        week = [dict(r, is_closed=(r['day'] == 0)) for r in self.WEEK]
        self.assertFalse(compute_open_now(week, self.utc(0, 10)))

    def test_day_without_a_row_is_unknown_not_closed(self):
        week = [r for r in self.WEEK if r['day'] != 0]
        self.assertIsNone(compute_open_now(week, self.utc(0, 10)))

    def test_window_crossing_midnight(self):
        bar = [{'day': d, 'opens_at': '18:00', 'closes_at': '02:00', 'is_closed': False}
               for d in range(7)]
        self.assertTrue(compute_open_now(bar, self.utc(0, 21)))      # Mon 23:00
        self.assertTrue(compute_open_now(bar, self.utc(0, 23, 30)))  # Tue 01:30
        self.assertFalse(compute_open_now(bar, self.utc(1, 1)))      # Tue 03:00

    def test_kigali_weekday_differs_from_utc_late_at_night(self):
        # 23:00 UTC Sunday is 01:00 Monday in Kigali; only Monday is closed.
        week = [dict(r, is_closed=(r['day'] == 0), opens_at='00:00', closes_at='00:00')
                for r in self.WEEK]
        self.assertFalse(compute_open_now(week, self.utc(-1, 23)))

    def test_no_hours(self):
        self.assertIsNone(compute_open_now([], self.utc(0, 10)))
