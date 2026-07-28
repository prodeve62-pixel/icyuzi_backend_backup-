"""
Product-card payload and chat endpoint hardening.

Covers two things the frontend and the deployment both depend on:

  * the card contract — every field the widget renders (link, availability,
    short description, wholesale gating) is present on the serialised product,
    so cards never silently degrade to a name and a price;
  * the abuse limits — per-IP throttling that can't be bypassed with a forged
    X-Forwarded-For, a message length cap, and access control on conversation
    history.

    python manage.py test --settings=config.test_settings assistant
"""
from __future__ import annotations

import json
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.conf import settings
from django.test import TestCase
from django.utils import timezone

from chat import tools
from chat.models import ChatMessage, ChatSession
from products.models import Category, Product
from users.models import VendorProfile

User = get_user_model()

CHAT_URL = '/api/chat/'


def _make_catalogue():
    category = Category.objects.create(name_en='Electronics', name_rw='Electronics', slug='electronics')
    owner = User.objects.create_user(username='shopowner', email='s@example.rw', password='x', role='VENDOR')
    VendorProfile.objects.create(
        user=owner, shop_name='Elie Tech', handle='elietech', category=category,
        is_approved=True, subscription_expiry=(timezone.now() + timedelta(days=30)).date(),
        address='Kigali', shop_type='RETAIL',
    )
    return category, owner


class ProductCardPayloadTests(TestCase):
    """`_product_to_dict` is the single card contract — every consumer uses it."""

    def setUp(self):
        self.category, self.owner = _make_catalogue()
        self.product = Product.objects.create(
            name_en='iPhone 11 64GB', name_rw='iPhone 11 64GB', price=380000,
            category=self.category, vendor=self.owner, stock=7, is_active=True,
            description_en='Apple iPhone 11 with 64GB storage and dual camera.',
            minimum_order_quantity=1,
        )

    def test_card_carries_every_rendered_field(self):
        card = tools._product_to_dict(self.product)
        for field in ('id', 'name', 'price_formatted', 'short_description',
                      'availability', 'in_stock', 'url', 'absolute_url',
                      'shop_name', 'minimum_order_quantity', 'is_wholesale'):
            self.assertIn(field, card, f'card is missing {field}')

    def test_url_is_relative_so_the_app_can_client_side_route(self):
        card = tools._product_to_dict(self.product)
        self.assertEqual(card['url'], f'/products/{self.product.id}')
        self.assertEqual(card['absolute_url'], f'https://icyuzi.rw/products/{self.product.id}')

    def test_availability_reflects_stock(self):
        self.assertEqual(tools._product_to_dict(self.product)['availability'], 'IN_STOCK')

        self.product.stock = 3
        self.assertEqual(tools._product_to_dict(self.product)['availability'], 'LOW_STOCK')

        self.product.stock = 0
        card = tools._product_to_dict(self.product)
        self.assertEqual(card['availability'], 'OUT_OF_STOCK')
        self.assertFalse(card['in_stock'])

    def test_short_description_is_trimmed_on_a_word_boundary(self):
        self.product.description_en = 'word ' * 60
        card = tools._product_to_dict(self.product)
        self.assertLessEqual(len(card['short_description']), 125)
        self.assertTrue(card['short_description'].endswith('…'))

    def test_short_description_falls_back_to_kinyarwanda(self):
        self.product.description_en = ''
        self.product.description_rw = 'Telefoni nziza cyane.'
        self.assertEqual(
            tools._product_to_dict(self.product)['short_description'],
            'Telefoni nziza cyane.',
        )

    def test_missing_description_is_none_not_a_crash(self):
        self.product.description_en = ''
        self.product.description_rw = ''
        self.assertIsNone(tools._product_to_dict(self.product)['short_description'])


class WholesaleGatingTests(TestCase):
    """Adding to the cart from chat must obey the same MOQ rule as the storefront."""

    def setUp(self):
        category = Category.objects.create(name_en='Home', name_rw='Home', slug='home')
        owner = User.objects.create_user(username='bulk', email='b@example.rw', password='x', role='VENDOR')
        VendorProfile.objects.create(
            user=owner, shop_name='Bulk Home', handle='bulkhome', category=category,
            is_approved=True, subscription_expiry=(timezone.now() + timedelta(days=30)).date(),
            address='Kigali', shop_type='WHOLESALE',
        )
        self.product = Product.objects.create(
            name_en='Dish Soap Carton', name_rw='Dish Soap Carton', price=24000,
            category=category, vendor=owner, stock=40, is_active=True,
            description_en='Carton of twelve bottles.', minimum_order_quantity=6,
        )

    def test_wholesale_fields_travel_with_the_card(self):
        card = tools._product_to_dict(self.product)
        self.assertEqual(card['minimum_order_quantity'], 6)
        self.assertTrue(card['is_wholesale'])
        self.assertEqual(card['shop_type'], 'WHOLESALE')

    def test_retail_product_is_not_flagged_wholesale(self):
        category, owner = _make_catalogue()
        retail = Product.objects.create(
            name_en='Phone', name_rw='Phone', price=1000, category=category,
            vendor=owner, stock=5, is_active=True, minimum_order_quantity=1,
        )
        card = tools._product_to_dict(retail)
        self.assertFalse(card['is_wholesale'])
        self.assertEqual(card['minimum_order_quantity'], 1)


class ChatThrottleTests(TestCase):
    """One IP must not be able to drain the credential pool.

    Exercises the real configured rate rather than overriding it: DRF caches
    `api_settings` at import, so an override_settings on REST_FRAMEWORK does
    not reach the throttle, and a test that silently ran at the production
    rate while claiming otherwise would be worse than no test.
    """

    RATE = int(
        settings.REST_FRAMEWORK['DEFAULT_THROTTLE_RATES']['assistant'].split('/')[0]
    )

    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    def _post(self, **headers):
        return self.client.post(
            CHAT_URL, data=json.dumps({'message': 'find me a phone'}),
            content_type='application/json', **headers,
        )

    def test_requests_are_throttled_per_ip(self):
        for i in range(self.RATE):
            self.assertEqual(self._post().status_code, 200, f'request {i + 1} should pass')
        self.assertEqual(self._post().status_code, 429)

    def test_forged_x_forwarded_for_cannot_reset_the_bucket(self):
        """NUM_PROXIES makes DRF read the entry the trusted proxy wrote.

        Without it, a client could send a fresh XFF per request and get an
        unlimited number of buckets, making every per-IP limit decorative.
        The last entry is the one Railway's proxy appends.
        """
        for _ in range(self.RATE):
            self._post(HTTP_X_FORWARDED_FOR='1.2.3.4, 10.0.0.5')
        # Different forged prefix, same real client → same bucket → blocked.
        self.assertEqual(
            self._post(HTTP_X_FORWARDED_FOR='9.9.9.9, 10.0.0.5').status_code, 429,
        )

    def test_a_genuinely_different_client_is_unaffected(self):
        for _ in range(self.RATE + 1):
            self._post(HTTP_X_FORWARDED_FOR='1.2.3.4, 10.0.0.5')
        self.assertEqual(
            self._post(HTTP_X_FORWARDED_FOR='1.2.3.4, 10.0.0.99').status_code, 200,
        )


class MessageLimitTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_oversized_message_is_rejected(self):
        response = self.client.post(
            CHAT_URL, data=json.dumps({'message': 'x' * 3000}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)

    def test_a_normal_message_is_accepted(self):
        response = self.client.post(
            CHAT_URL, data=json.dumps({'message': 'x' * 500}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)


class SessionHistoryTests(TestCase):
    """Reopening past conversations, and who is allowed to."""

    def setUp(self):
        cache.clear()
        self.owner = User.objects.create_user(
            username='shopper', email='shopper@example.rw', password='pw',
        )
        self.other = User.objects.create_user(
            username='stranger', email='stranger@example.rw', password='pw',
        )

    def _auth(self, user):
        """Bearer header for `user`.

        Only JWT auth is wired into DRF (config/settings.py
        DEFAULT_AUTHENTICATION_CLASSES), so Django's session-based
        `force_login` leaves `request.user` anonymous on API calls.
        """
        from rest_framework_simplejwt.tokens import RefreshToken
        return {'HTTP_AUTHORIZATION': f'Bearer {RefreshToken.for_user(user).access_token}'}

    def _session(self, user=None):
        session = ChatSession.objects.create(user=user)
        ChatMessage.objects.create(session=session, role='user', content='I want an iPhone 11')
        ChatMessage.objects.create(session=session, role='assistant', content='Here are some phones.')
        return session

    def test_transcript_is_returned_in_widget_shape(self):
        session = self._session()
        data = self.client.get(f'/api/chat/sessions/{session.id}/').json()
        self.assertEqual(data['title'], 'I want an iPhone 11')
        self.assertEqual([m['role'] for m in data['messages']], ['user', 'ai'])

    def test_a_malformed_uuid_is_404_not_500(self):
        self.assertEqual(self.client.get('/api/chat/sessions/not-a-uuid/').status_code, 404)

    def test_unknown_session_is_404(self):
        self.assertEqual(
            self.client.get('/api/chat/sessions/11111111-1111-4111-8111-111111111111/').status_code,
            404,
        )

    def test_another_users_session_is_not_readable(self):
        """And answers 404, not 403 — a 403 would confirm the session exists."""
        session = self._session(user=self.owner)
        self.assertEqual(
            self.client.get(f'/api/chat/sessions/{session.id}/', **self._auth(self.other)).status_code,
            404,
        )

    def test_anonymous_cannot_read_an_owned_session(self):
        session = self._session(user=self.owner)
        self.assertEqual(self.client.get(f'/api/chat/sessions/{session.id}/').status_code, 404)

    def test_the_owner_can_read_their_own_session(self):
        session = self._session(user=self.owner)
        self.assertEqual(
            self.client.get(f'/api/chat/sessions/{session.id}/', **self._auth(self.owner)).status_code,
            200,
        )

    def test_listing_returns_only_the_callers_sessions(self):
        self._session(user=self.owner)
        self._session(user=self.other)
        data = self.client.get('/api/chat/sessions/', **self._auth(self.owner)).json()
        self.assertEqual(len(data['sessions']), 1)
        self.assertFalse(data['anonymous'])

    def test_anonymous_listing_is_empty_not_an_error(self):
        """The browser tracks its own anonymous sessions; the server can't group them."""
        data = self.client.get('/api/chat/sessions/').json()
        self.assertEqual(data['sessions'], [])
        self.assertTrue(data['anonymous'])

    def test_delete_removes_the_conversation(self):
        session = self._session()
        self.assertEqual(self.client.delete(f'/api/chat/sessions/{session.id}/').status_code, 204)
        self.assertFalse(ChatSession.objects.filter(pk=session.pk).exists())

    def test_cannot_delete_another_users_session(self):
        session = self._session(user=self.owner)
        self.assertEqual(
            self.client.delete(f'/api/chat/sessions/{session.id}/', **self._auth(self.other)).status_code,
            404,
        )
        self.assertTrue(ChatSession.objects.filter(pk=session.pk).exists())
