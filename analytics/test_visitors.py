"""Web visitor counting: per-browser dedupe, bots, unique visitors, Cloudflare."""
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from analytics import cloudflare
from analytics.admin_dashboard import _unique_visitors_in, _visits_in
from analytics.models import SiteVisit

User = get_user_model()
URL = '/api/analytics/track-visit/'
PHONE = 'Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/120 Mobile Safari/537.36'


class _InlineThread:
    def __init__(self, target, args=(), daemon=None):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


@mock.patch('analytics.views.threading.Thread', _InlineThread)
@mock.patch('analytics.views._db_connection.close', lambda: None)
class TrackVisitTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient(HTTP_USER_AGENT=PHONE)

    def post(self, ip='41.186.1.1', **body):
        return self.client.post(URL, body, format='json', REMOTE_ADDR=ip)

    def test_many_browsers_behind_one_ip_each_count(self):
        # A carrier's CGNAT: same public IP, different phones.
        for i in range(5):
            self.post(visitor_id=f'phone-{i:04d}-abcdef', host='icyuzi.rw', path='/')
        self.assertEqual(SiteVisit.objects.count(), 5)
        self.assertEqual(SiteVisit.objects.values('visitor_id').distinct().count(), 5)

    def test_same_browser_is_deduped(self):
        for _ in range(3):
            self.post(visitor_id='same-browser-123456')
        self.assertEqual(SiteVisit.objects.count(), 1)

    def test_records_host_and_path(self):
        self.post(visitor_id='abcdefgh1234', host='Kicks.ICYUZI.rw', path='/air-runner-3')
        v = SiteVisit.objects.get()
        self.assertEqual((v.host, v.path), ('kicks.icyuzi.rw', '/air-runner-3'))

    def test_without_id_falls_back_to_ip(self):
        self.post()
        self.post()
        self.post(ip='41.186.9.9')
        self.assertEqual(SiteVisit.objects.count(), 2)

    def test_junk_visitor_id_is_ignored(self):
        self.post(visitor_id="'; drop table--")
        self.assertEqual(SiteVisit.objects.get().visitor_id, '')

    def test_bots_are_not_visitors(self):
        for ua in ('Mozilla/5.0 (compatible; Googlebot/2.1)', 'HeadlessChrome/120', 'curl/8.0'):
            r = APIClient(HTTP_USER_AGENT=ua).post(URL, {'visitor_id': 'botbotbot123'}, format='json')
            self.assertEqual(r.status_code, 204)
        self.assertEqual(SiteVisit.objects.count(), 0)


class UniqueVisitorTests(TestCase):
    def test_distinct_browsers_plus_legacy_rows(self):
        for vid in ('a' * 10, 'a' * 10, 'b' * 10, '', ''):
            SiteVisit.objects.create(visitor_id=vid)
        now = timezone.now()
        start, end = now - timedelta(hours=1), now + timedelta(hours=1)
        self.assertEqual(_visits_in(start, end), 5)
        self.assertEqual(_unique_visitors_in(start, end), 4)   # a, b + 2 legacy rows

    def test_overview_reports_visitors_and_visits(self):
        admin = User.objects.create_user(username='boss', password='x', role='ADMIN', is_superuser=True)
        SiteVisit.objects.create(visitor_id='x' * 10)
        SiteVisit.objects.create(visitor_id='x' * 10)
        c = APIClient()
        c.force_authenticate(admin)
        today = timezone.now().date().isoformat()
        cache.clear()
        with override_settings(CLOUDFLARE_API_TOKEN='', CLOUDFLARE_ZONE_ID=''):
            r = c.get('/api/admin/dashboard/overview/', {'start_date': today, 'end_date': today})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data['web_visitors'], 1)
        self.assertEqual(r.data['web_visits'], 2)
        self.assertIsNone(r.data['cloudflare'])


def _cf_response(payload):
    resp = mock.Mock()
    resp.json.return_value = payload
    return resp


@override_settings(CLOUDFLARE_API_TOKEN='t', CLOUDFLARE_ZONE_ID='zone123')
class CloudflareTests(TestCase):
    def setUp(self):
        cache.clear()
        self.now = timezone.now()

    def test_recent_window_uses_hourly_and_parses(self):
        ok = {'data': {'viewer': {'zones': [{'g': [
            {'uniq': {'uniques': 3074}, 'sum': {'requests': 78818, 'pageViews': 4676}}]}]}}, 'errors': None}
        with mock.patch('analytics.cloudflare.requests.post', return_value=_cf_response(ok)) as post:
            r = cloudflare.fetch_traffic(self.now - timedelta(hours=24), self.now, now=self.now)
            cloudflare.fetch_traffic(self.now - timedelta(hours=24), self.now, now=self.now)   # cached
        self.assertEqual(r, {'unique_visitors': 3074, 'requests': 78818, 'page_views': 4676, 'granularity': 'hourly'})
        self.assertEqual(post.call_count, 1)
        self.assertIn('httpRequests1hGroups', post.call_args.kwargs['json']['query'])
        self.assertEqual(post.call_args.kwargs['headers']['Authorization'], 'Bearer t')

    def test_old_window_uses_daily(self):
        ok = {'data': {'viewer': {'zones': [{'g': []}]}}, 'errors': None}
        with mock.patch('analytics.cloudflare.requests.post', return_value=_cf_response(ok)) as post:
            r = cloudflare.fetch_traffic(self.now - timedelta(days=10), self.now, now=self.now)
        self.assertIn('httpRequests1dGroups', post.call_args.kwargs['json']['query'])
        self.assertEqual(r['unique_visitors'], 0)
        self.assertEqual(r['granularity'], 'daily')

    def test_errors_return_none_and_never_raise(self):
        bad = {'data': None, 'errors': [{'message': 'not authorized'}]}
        with mock.patch('analytics.cloudflare.requests.post', return_value=_cf_response(bad)):
            self.assertIsNone(cloudflare.fetch_traffic(self.now - timedelta(hours=2), self.now, now=self.now))
        cache.clear()
        with mock.patch('analytics.cloudflare.requests.post', side_effect=TimeoutError):
            self.assertIsNone(cloudflare.fetch_traffic(self.now - timedelta(hours=2), self.now, now=self.now))

    @override_settings(CLOUDFLARE_API_TOKEN='')
    def test_not_configured(self):
        with mock.patch('analytics.cloudflare.requests.post') as post:
            self.assertIsNone(cloudflare.fetch_traffic(self.now - timedelta(hours=2), self.now))
        post.assert_not_called()
