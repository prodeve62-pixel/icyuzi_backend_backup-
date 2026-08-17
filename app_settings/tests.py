"""Tests for the runtime maintenance switch and the start-up database gate."""
import socket
import time
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connections
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.utils import OperationalError
from django.test import TestCase
from rest_framework.test import APIClient, APITestCase

from .models import PlatformSettings

User = get_user_model()

URL = '/api/settings/maintenance/'


class MaintenanceModeTests(APITestCase):
    def setUp(self):
        self.client = APIClient()
        self.admin = User.objects.create_user(
            username='boss', email='boss@icyuzi.rw', password='pw', role='ADMIN')
        self.customer = User.objects.create_user(
            username='buyer', email='buyer@icyuzi.rw', password='pw', role='CUSTOMER')

    def _as(self, user):
        client = APIClient()
        client.force_authenticate(user=user)
        return client

    # ── Reading ────────────────────────────────────────────────────────────
    def test_get_is_public_and_defaults_to_live(self):
        """The edge middleware calls this anonymously for every visitor."""
        res = self.client.get(URL)
        self.assertEqual(res.status_code, 200)
        self.assertIs(res.data['enabled'], False)
        self.assertIsNone(res.data['since'])

    def test_payload_carries_the_key_the_deployed_middleware_reads(self):
        """
        The live edge middleware reads `maintenance_mode`; this endpoint's own
        name for it is `enabled`. Dropping either key silently stops the
        maintenance notice working for one of the two readers.
        """
        client = self._as(self.admin)
        for expected in (True, False):
            client.post(URL, {'enabled': expected}, format='json')
            body = self.client.get(URL).data
            self.assertIs(body['enabled'], expected)
            self.assertIs(body['maintenance_mode'], expected)

    # ── Writing ────────────────────────────────────────────────────────────
    def test_anonymous_cannot_flip_the_switch(self):
        res = self.client.post(URL, {'enabled': True}, format='json')
        self.assertIn(res.status_code, (401, 403))
        self.assertIs(PlatformSettings.get_solo().maintenance_mode, False)

    def test_customer_cannot_flip_the_switch(self):
        res = self._as(self.customer).post(URL, {'enabled': True}, format='json')
        self.assertEqual(res.status_code, 403)
        self.assertIs(PlatformSettings.get_solo().maintenance_mode, False)

    def test_admin_turns_maintenance_on_and_off(self):
        client = self._as(self.admin)

        res = client.post(URL, {'enabled': True}, format='json')
        self.assertEqual(res.status_code, 200)
        self.assertIs(res.data['enabled'], True)
        self.assertIsNotNone(res.data['since'])

        obj = PlatformSettings.get_solo()
        self.assertIs(obj.maintenance_mode, True)
        self.assertEqual(obj.maintenance_updated_by, self.admin)

        # Anonymous visitors — i.e. the middleware — see the new state.
        self.assertIs(self.client.get(URL).data['enabled'], True)

        res = client.post(URL, {'enabled': False}, format='json')
        self.assertEqual(res.status_code, 200)
        self.assertIs(res.data['enabled'], False)
        self.assertIsNone(res.data['since'])
        self.assertIs(PlatformSettings.get_solo().maintenance_mode, False)

    def test_started_at_is_not_restarted_by_a_repeat_on(self):
        client = self._as(self.admin)
        client.post(URL, {'enabled': True}, format='json')
        first = PlatformSettings.get_solo().maintenance_started_at

        client.post(URL, {'enabled': True}, format='json')
        self.assertEqual(PlatformSettings.get_solo().maintenance_started_at, first)

    def test_missing_or_junk_enabled_is_rejected(self):
        """A typo must never be readable as 'yes, take the site down'."""
        client = self._as(self.admin)
        for payload in ({}, {'enabled': 'maybe'}, {'enabled': None}):
            res = client.post(URL, payload, format='json')
            self.assertEqual(res.status_code, 400, payload)
        self.assertIs(PlatformSettings.get_solo().maintenance_mode, False)


class WaitForDbCommandTests(TestCase):
    """`wait_for_db` gates container start, so both outcomes must be exact."""

    def test_returns_immediately_when_the_database_answers(self):
        out = StringIO()
        started = time.monotonic()
        call_command('wait_for_db', '--timeout', '5', '--interval', '1', stdout=out)
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertIn('reachable', out.getvalue())

    def test_announces_the_host_it_is_waiting_on(self):
        """
        This line is how you tell a Custom Start Command is overriding
        railway.toml: if it is absent from the deploy log, wait_for_db never
        ran. It also shows which host DATABASE_URL resolved to.
        """
        out = StringIO()
        call_command('wait_for_db', '--timeout', '5', stdout=out)
        self.assertIn('wait_for_db: waiting up to', out.getvalue())

    def test_failure_says_whether_dns_resolved(self):
        """A name that doesn't resolve and a database that won't accept
        connections need different fixes, so the error must separate them."""
        boom = OperationalError('nope')
        host = {'HOST': 'mysql.railway.internal', 'PORT': '3306'}
        with patch.dict(connections['default'].settings_dict, host), \
                patch.object(BaseDatabaseWrapper, 'ensure_connection', side_effect=boom), \
                patch('socket.getaddrinfo', side_effect=socket.gaierror('Name or service not known')):
            with self.assertRaises(CommandError) as ctx:
                call_command(
                    'wait_for_db', '--timeout', '0.2', '--interval', '0.1',
                    stdout=StringIO(), stderr=StringIO(),
                )
        self.assertIn('does not resolve', str(ctx.exception))

    def test_gives_up_with_the_last_error_instead_of_hanging(self):
        """A database that never comes back must fail the boot, not stall it."""
        boom = OperationalError('name or service not known')
        with patch.object(BaseDatabaseWrapper, 'ensure_connection', side_effect=boom):
            with self.assertRaises(CommandError) as ctx:
                call_command(
                    'wait_for_db', '--timeout', '0.2', '--interval', '0.1',
                    stdout=StringIO(), stderr=StringIO(),
                )
        self.assertIn('name or service not known', str(ctx.exception))
