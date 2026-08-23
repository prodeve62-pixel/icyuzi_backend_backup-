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

from .models import PlatformSettings, TeamMember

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


TEAM_URL = '/api/settings/team/'


class TeamMemberTests(APITestCase):
    """The About page's team strip, and who is allowed to change it.

    These names used to be a hardcoded array in the frontend, so a leaver or a
    misspelling meant a deploy. The contract now is: the public page reads this
    endpoint anonymously, and only an admin can write to it.
    """

    def setUp(self):
        self.client = APIClient()
        self.admin = User.objects.create_user(
            username='boss2', email='boss2@icyuzi.rw', password='pw', role='ADMIN')
        self.customer = User.objects.create_user(
            username='buyer2', email='buyer2@icyuzi.rw', password='pw', role='CUSTOMER')
        TeamMember.objects.create(
            name='Nizeyimana Elie', role_en='CEO & Founder',
            role_rw='Umuyobozi Mukuru', order=0,
            photo_url='https://media.icyuzi.rw/team/ceo.png')
        TeamMember.objects.create(
            name='Ishimwe Alain Helton', role_en='Chief Finance Officer',
            role_rw="Umuyobozi w'Imari", order=2)
        self.hidden = TeamMember.objects.create(
            name='Former Person', role_en='Left the company',
            order=9, is_active=False)

    # ── public read ──────────────────────────────────────────────────
    def test_anonymous_visitor_can_read_the_team(self):
        """The About page is served to logged-out visitors."""
        resp = self.client.get(TEAM_URL)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.json()), 2)

    def test_inactive_members_are_hidden_from_the_public(self):
        names = [m['name'] for m in self.client.get(TEAM_URL).json()]
        self.assertNotIn('Former Person', names)

    def test_members_come_back_in_display_order(self):
        order = [m['name'] for m in self.client.get(TEAM_URL).json()]
        self.assertEqual(order, ['Nizeyimana Elie', 'Ishimwe Alain Helton'])

    def test_admin_can_ask_for_hidden_members_too(self):
        """The management screen has to show someone in order to re-activate
        them; the public listing must not."""
        self.client.force_authenticate(self.admin)
        names = [m['name'] for m in self.client.get(TEAM_URL + '?all=1').json()]
        self.assertIn('Former Person', names)

    def test_all_flag_is_ignored_for_everyone_else(self):
        self.client.force_authenticate(self.customer)
        names = [m['name'] for m in self.client.get(TEAM_URL + '?all=1').json()]
        self.assertNotIn('Former Person', names)

    def test_photo_display_falls_back_to_the_pasted_url(self):
        member = self.client.get(TEAM_URL).json()[0]
        self.assertEqual(member['photo_display'], 'https://media.icyuzi.rw/team/ceo.png')

    # ── writes are admin-only ────────────────────────────────────────
    def test_anonymous_cannot_add_a_member(self):
        resp = self.client.post(TEAM_URL, {'name': 'Nobody', 'role_en': 'Intruder'})
        self.assertIn(resp.status_code, (401, 403))
        self.assertFalse(TeamMember.objects.filter(name='Nobody').exists())

    def test_customer_cannot_add_a_member(self):
        self.client.force_authenticate(self.customer)
        resp = self.client.post(TEAM_URL, {'name': 'Nobody', 'role_en': 'Intruder'})
        self.assertEqual(resp.status_code, 403)

    def test_customer_cannot_edit_or_delete(self):
        self.client.force_authenticate(self.customer)
        url = f'{TEAM_URL}{self.hidden.id}/'
        self.assertEqual(self.client.patch(url, {'name': 'Hacked'}).status_code, 403)
        self.assertEqual(self.client.delete(url).status_code, 403)
        self.hidden.refresh_from_db()
        self.assertEqual(self.hidden.name, 'Former Person')

    def test_admin_can_add_edit_and_remove(self):
        self.client.force_authenticate(self.admin)

        created = self.client.post(TEAM_URL, {
            'name': 'New Joiner', 'role_en': 'Operations', 'order': 3,
        })
        self.assertEqual(created.status_code, 201)
        new_id = created.json()['id']

        edited = self.client.patch(f'{TEAM_URL}{new_id}/', {'role_en': 'Head of Operations'})
        self.assertEqual(edited.status_code, 200)
        self.assertEqual(edited.json()['role_en'], 'Head of Operations')

        removed = self.client.delete(f'{TEAM_URL}{new_id}/')
        self.assertEqual(removed.status_code, 204)
        self.assertFalse(TeamMember.objects.filter(pk=new_id).exists())

    def test_a_misspelling_is_fixed_without_a_deploy(self):
        """The reason this table exists."""
        self.client.force_authenticate(self.admin)
        member = TeamMember.objects.get(role_en='Chief Finance Officer')
        resp = self.client.patch(f'{TEAM_URL}{member.id}/', {'name': 'Ishimwe Alain Helton'})
        self.assertEqual(resp.status_code, 200)
        member.refresh_from_db()
        self.assertEqual(member.name, 'Ishimwe Alain Helton')

    def test_a_member_cannot_be_saved_without_a_name_or_title(self):
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.post(TEAM_URL, {'name': '  ', 'role_en': 'x'}).status_code, 400)
        self.assertEqual(self.client.post(TEAM_URL, {'name': 'x', 'role_en': '  '}).status_code, 400)

    def test_editing_a_missing_member_is_a_404_not_a_500(self):
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.patch(f'{TEAM_URL}999999/', {'name': 'x'}).status_code, 404)
        self.assertEqual(self.client.delete(f'{TEAM_URL}999999/').status_code, 404)
