"""Tests for the audience-addressed broadcast campaigns.

Covers the two things that changed when broadcasting moved off the Next.js
nodemailer route and onto this endpoint:

1. `audience` — the admin page's audience picker, resolved server-side.
2. `new_arrivals` — the marketplace digest of recently listed products.

Delivery itself is exercised through Django's locmem backend, which is what
`ResendEmailBackend` stands in for in production; both are driven by
`EmailMultiAlternatives.send()`, so asserting on `mail.outbox` asserts on the
same call path.
"""

import datetime
import re
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from products.models import Category, Product, ProductImage
from users.models import VendorProfile, VendorSubscription

User = get_user_model()

URL = '/api/admin/broadcast/email/'


class _InlineThread:
    """Run the campaign on the calling thread instead of in the background.

    The view sends from a daemon thread so the HTTP response returns at once.
    That is right in production and unusable in a test: the thread outlives
    the test method, so assertions race it and its writes land in the *next*
    test's `mail.outbox`. Worse, SQLite hands the background thread a separate
    connection and the writes deadlock ("database table is locked").

    Patching only the dispatch keeps every line of campaign code under test.
    """

    def __init__(self, target=None, daemon=None, **kwargs):
        self._target = target

    def start(self):
        if self._target:
            self._target()

    def join(self, timeout=None):
        pass


class InlineSendMixin:
    """Apply the inline dispatch for the whole test class."""

    def setUp(self):
        super().setUp()
        patcher = patch('notifications.email_broadcast.threading.Thread', _InlineThread)
        patcher.start()
        self.addCleanup(patcher.stop)
        mail.outbox = []


def _vendor(email, shop_name, handle, approved=True):
    user = User.objects.create_user(username=email, email=email,
                                    password='pw-12345', role='VENDOR')
    profile, _ = VendorProfile.objects.get_or_create(
        user=user, defaults={'shop_name': shop_name})
    profile.shop_name = shop_name
    profile.handle = handle
    profile.is_approved = approved
    profile.subscription_expiry = datetime.date.today() + datetime.timedelta(days=90)
    profile.save()
    return user, profile


def _product(vendor_user, category, name, price=5000, with_image=True):
    product = Product.objects.create(
        vendor=vendor_user, category=category, name_en=name, name_rw=name,
        price=price, stock=3,
    )
    if with_image:
        ProductImage.objects.create(product=product, image='products/x.jpg', is_main=True)
    return product


# locmem keeps EmailMultiAlternatives.send() on the real code path while
# collecting messages in mail.outbox instead of calling Resend.
@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class BroadcastAudienceTests(InlineSendMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.admin = User.objects.create_superuser(
            username='root@test.rw', email='root@test.rw', password='pw-12345',
            role='ADMIN')
        self.vendor_user, self.shop = _vendor('v@test.rw', 'Test Shop', 'testshop')
        self.customer = User.objects.create_user(
            username='c@test.rw', email='c@test.rw', password='pw-12345', role='CUSTOMER')
        self.client.force_authenticate(self.admin)

    def _post(self, **payload):
        body = {'campaign_type': 'standard', 'subject': 'Hi', 'message': 'Body text'}
        body.update(payload)
        return self.client.post(URL, body, format='json')

    def test_all_customers_reaches_only_customers(self):
        res = self._post(audience='all_customers')
        self.assertEqual(res.status_code, status.HTTP_202_ACCEPTED)
        self.assertEqual(res.data['queued'], 1)
        self.assertEqual([m.to[0] for m in mail.outbox], ['c@test.rw'])

    def test_all_vendors_reaches_only_vendors(self):
        res = self._post(audience='all_vendors')
        self.assertEqual([m.to[0] for m in mail.outbox], ['v@test.rw'])
        self.assertEqual(res.data['audience'], 'all_vendors')

    def test_all_users_reaches_everyone_with_an_address(self):
        res = self._post(audience='all_users')
        self.assertEqual(res.data['queued'], User.objects.exclude(email='').count())

    def test_specific_users_sends_only_to_the_listed_addresses(self):
        self._post(audience='specific_users', specific_user_emails=['someone@x.rw'])
        self.assertEqual([m.to[0] for m in mail.outbox], ['someone@x.rw'])

    def test_extra_emails_are_merged_into_any_audience(self):
        self._post(audience='all_customers', extra_emails=['extra@x.rw'])
        self.assertEqual(sorted(m.to[0] for m in mail.outbox), ['c@test.rw', 'extra@x.rw'])

    def test_an_address_is_never_mailed_twice(self):
        """The same person in the audience and in extra_emails gets one email."""
        self._post(audience='all_customers', extra_emails=['C@TEST.RW'])
        self.assertEqual(len(mail.outbox), 1)

    def test_malformed_extra_emails_are_dropped(self):
        self._post(audience='specific_users',
                   specific_user_emails=['good@x.rw', 'not-an-email', ''])
        self.assertEqual([m.to[0] for m in mail.outbox], ['good@x.rw'])

    def test_an_unknown_audience_is_rejected(self):
        res = self._post(audience='everyone_everywhere')
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(mail.outbox, [])

    def test_an_empty_audience_is_rejected_rather_than_sent_blind(self):
        res = self._post(audience='specific_users', specific_user_emails=[])
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)

    def test_subscribed_vendors_covers_paid_tiers_only(self):
        paid_user, paid_shop = _vendor('paid@test.rw', 'Paid Shop', 'paidshop')
        VendorSubscription.objects.create(vendor=paid_shop, package='PREMIUM', status='APPROVED')
        VendorSubscription.objects.create(vendor=self.shop, package='FREE_TRIAL', status='APPROVED')

        self._post(audience='subscribed_vendors')
        self.assertEqual([m.to[0] for m in mail.outbox], ['paid@test.rw'])

    def test_omitting_audience_keeps_the_original_vendor_behaviour(self):
        """Existing callers post no audience and must still reach vendors."""
        res = self._post()
        self.assertEqual(res.status_code, status.HTTP_202_ACCEPTED)
        self.assertNotIn('audience', res.data)
        self.assertEqual([m.to[0] for m in mail.outbox], ['v@test.rw'])

    def test_a_non_admin_cannot_broadcast(self):
        self.client.force_authenticate(self.customer)
        res = self._post(audience='all_users')
        self.assertIn(res.status_code,
                      (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN))
        self.assertEqual(mail.outbox, [])


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class NewArrivalsCampaignTests(InlineSendMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.admin = User.objects.create_superuser(
            username='root@test.rw', email='root@test.rw', password='pw-12345',
            role='ADMIN')
        self.category = Category.objects.create(name_en='Phones', name_rw='Telefoni', slug='phones')
        self.vendor_user, self.shop = _vendor('v@test.rw', 'Kigali Phones', 'kigaliphones')
        self.other_user, self.other_shop = _vendor('o@test.rw', 'Other Shop', 'othershop')
        self.customer = User.objects.create_user(
            username='c@test.rw', email='c@test.rw', password='pw-12345', role='CUSTOMER')
        self.product = _product(self.vendor_user, self.category, 'Shiny Phone', price=250000)
        self.client.force_authenticate(self.admin)

    def _post(self, **payload):
        body = {'campaign_type': 'new_arrivals', 'subject': 'New arrivals',
                'audience': 'all_customers'}
        body.update(payload)
        return self.client.post(URL, body, format='json')

    def test_digest_is_sent_and_lists_the_product(self):
        res = self._post()
        self.assertEqual(res.status_code, status.HTTP_202_ACCEPTED)
        self.assertEqual(len(mail.outbox), 1)

        message = mail.outbox[0]
        html = message.alternatives[0][0]
        self.assertIn('Shiny Phone', html)
        self.assertIn('250,000 RWF', html)
        self.assertIn('Kigali Phones', html)
        self.assertIn(f'/products/{self.product.pk}', html)

    def test_plain_text_alternative_is_not_empty(self):
        """Some clients show only the text part; it must stand on its own."""
        self._post()
        body = mail.outbox[0].body
        self.assertIn('Shiny Phone', body)
        self.assertIn('250,000 RWF', body)

    def test_shop_ids_restrict_which_stores_appear(self):
        _product(self.other_user, self.category, 'Other Item')
        self._post(shop_ids=[self.shop.pk])

        html = mail.outbox[0].alternatives[0][0]
        self.assertIn('Shiny Phone', html)
        self.assertNotIn('Other Item', html)

    def test_products_outside_the_window_are_excluded(self):
        Product.objects.filter(pk=self.product.pk).update(
            created_at=datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=60))
        res = self._post(days=7)
        # Nothing to show is a 400, not a cheerful empty email.
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(mail.outbox, [])

    def test_imageless_products_are_skipped(self):
        ProductImage.objects.all().delete()
        res = self._post()
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)

    def test_max_products_caps_the_grid(self):
        for i in range(10):
            _product(self.vendor_user, self.category, f'Extra {i}')
        self._post(max_products=3)

        html = mail.outbox[0].alternatives[0][0]
        shown = set(re.findall(r'/products/(\d+)', html))
        self.assertEqual(len(shown), 3)

    def test_out_of_range_options_are_clamped_not_rejected(self):
        res = self._post(days=99999, max_products=9999)
        self.assertEqual(res.status_code, status.HTTP_202_ACCEPTED)

    def test_audience_is_required(self):
        res = self.client.post(URL, {'campaign_type': 'new_arrivals',
                                     'subject': 'New arrivals'}, format='json')
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('audience', res.data)

    def test_an_admin_note_is_included_when_given(self):
        self._post(message='Hand-picked for you this week.')
        self.assertIn('Hand-picked for you this week.', mail.outbox[0].alternatives[0][0])

    def test_no_template_commentary_leaks_into_the_email(self):
        """A multi-line `{# … #}` is not a Django comment.

        Django's `{# #}` only works on a single line, so the block note at the
        top of the template rendered as visible text — recipients opened the
        digest and read the implementation notes instead of the products.
        `{% comment %}` is the multi-line form.
        """
        self._post()
        html = mail.outbox[0].alternatives[0][0]

        self.assertNotIn('{#', html)
        self.assertNotIn('#}', html)
        self.assertNotIn('{% comment', html)
        for phrase in ('marketplace digest', 'nested tables', 'Context:', 'Outlook'):
            self.assertNotIn(phrase, html, f'template commentary leaked: {phrase!r}')

    def test_the_document_starts_at_the_doctype(self):
        """Stray text before <html> is what Gmail showed instead of the body."""
        self._post()
        self.assertTrue(
            mail.outbox[0].alternatives[0][0].lstrip().startswith('<!DOCTYPE html>'))

    def test_the_html_part_carries_the_product_image(self):
        """The whole point of the rich version — text-only had no pictures."""
        self._post()
        html = mail.outbox[0].alternatives[0][0]
        self.assertIn('<img', html)
        self.assertIn('products/x.jpg', html)

    def test_each_product_gets_its_own_call_to_action(self):
        _product(self.vendor_user, self.category, 'Second Phone')
        self._post()
        html = mail.outbox[0].alternatives[0][0]
        self.assertEqual(html.count('View item'), 2)

    def test_the_shop_row_links_to_the_storefront(self):
        self._post()
        html = mail.outbox[0].alternatives[0][0]
        self.assertIn(f'https://{self.shop.handle}.icyuzi.rw', html)
        self.assertIn('Visit shop', html)

    def test_categories_are_offered_as_browse_links(self):
        self._post()
        html = mail.outbox[0].alternatives[0][0]
        self.assertIn('Browse by category', html)
        self.assertIn(f'category={self.category.slug}', html)

    def test_a_discount_is_shown_as_a_percentage_badge(self):
        product = Product.objects.get(pk=self.product.pk)
        product.original_price = 500000       # price is 250000
        product.save()

        self._post()
        html = mail.outbox[0].alternatives[0][0]
        self.assertIn('-50%', html)
        self.assertIn('500,000 RWF', html)

    def test_no_discount_badge_when_the_original_price_is_not_higher(self):
        self._post()
        self.assertNotIn('%<', mail.outbox[0].alternatives[0][0])

    def test_products_from_invisible_shops_are_excluded(self):
        """An unapproved, out-of-trial shop is not public and must not feature."""
        hidden_user, hidden_shop = _vendor('h@test.rw', 'Hidden Shop', 'hidden', approved=False)
        VendorProfile.objects.filter(pk=hidden_shop.pk).update(
            created_at=datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=10))
        _product(hidden_user, self.category, 'Hidden Item')

        self._post()
        self.assertNotIn('Hidden Item', mail.outbox[0].alternatives[0][0])


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
                   SHOP_ROOT_DOMAIN='icyuzi.rw')
class ShopWebsiteReminderTests(InlineSendMixin, APITestCase):
    """`shop_links`: remind each vendor of their own <handle>.icyuzi.rw site."""

    def setUp(self):
        super().setUp()
        self.admin = User.objects.create_superuser(
            username='root@test.rw', email='root@test.rw', password='pw-12345',
            role='ADMIN')
        self.client.force_authenticate(self.admin)

    def _send(self, **extra):
        body = {'campaign_type': 'shop_links',
                'subject': 'Your shop has its own website: {website}'}
        body.update(extra)
        res = self.client.post(URL, body, format='json')
        self.assertEqual(res.status_code, status.HTTP_202_ACCEPTED)
        return {m.to[0]: m for m in mail.outbox}

    def test_dns_safe_handle_gets_its_subdomain(self):
        _vendor('a@test.rw', 'Kigali Shoes', 'kigali-shoes')
        msg = self._send()['a@test.rw']
        html = msg.alternatives[0][0]
        self.assertEqual(msg.subject, 'Your shop has its own website: kigali-shoes.icyuzi.rw')
        self.assertIn('https://kigali-shoes.icyuzi.rw', html)
        self.assertIn('kigali-shoes.icyuzi.rw', msg.body)
        self.assertIn('Start using it today', html)
        self.assertIn('Mu Kinyarwanda', html)
        self.assertNotIn('Choose my shop handle', html)

    def test_grandfathered_handle_is_asked_to_choose_one(self):
        _vendor('b@test.rw', 'Old Shop', 'old_shop')   # underscore: not a hostname
        msg = self._send()['b@test.rw']
        html = msg.alternatives[0][0]
        self.assertIn('Choose my shop handle', html)
        self.assertIn('/dashboard/vendor/profile', html)
        self.assertNotIn('old_shop.icyuzi.rw', html)
        self.assertNotIn('old_shop.icyuzi.rw', msg.subject)

    def test_optional_admin_note_is_included(self):
        _vendor('c@test.rw', 'Note Shop', 'note-shop')
        msg = self._send(message='Thanks for selling with us!')['c@test.rw']
        self.assertIn('Thanks for selling with us!', msg.alternatives[0][0])
        self.assertIn('Thanks for selling with us!', msg.body)
