"""
Cloudflare's own traffic numbers for icyuzi.rw, for the admin dashboard.

Cloudflare sees every request to the zone (pages, images, scripts, bots,
crawlers, shop subdomains), so its "unique visitors" — distinct IP addresses —
is always higher than our own count of browsers that actually ran the site
(SiteVisit). The dashboard shows both side by side; neither is "wrong".

Settings (env):
    CLOUDFLARE_API_TOKEN   API token with Zone → Analytics → Read on icyuzi.rw
    CLOUDFLARE_ZONE_ID     the zone id (Cloudflare dashboard → icyuzi.rw → Overview, right column)

Unset → fetch_traffic() returns None and the dashboard hides the card.

GraphQL Analytics API, without dimensions, so Cloudflare aggregates the whole
window into one row — that is what makes `uniques` match its dashboard
(summing hourly uniques would count a returning visitor once per hour).
Hourly data only goes back ~3 days on the free plan; older windows use the
daily dataset, which counts by whole UTC days.
"""
import logging
from datetime import timedelta

import requests
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

log = logging.getLogger(__name__)

GRAPHQL_URL = 'https://api.cloudflare.com/client/v4/graphql'
HOURLY_RETENTION = timedelta(days=3)
CACHE_SECONDS = 10 * 60
TIMEOUT_SECONDS = 6


def _config():
    token = getattr(settings, 'CLOUDFLARE_API_TOKEN', '') or ''
    zone = getattr(settings, 'CLOUDFLARE_ZONE_ID', '') or ''
    return token.strip(), zone.strip()


def is_configured():
    token, zone = _config()
    return bool(token and zone)


def _hour_floor(dt):
    return dt.replace(minute=0, second=0, microsecond=0)


def _build_query(zone, start, end, now):
    """Pick the dataset for the window. Returns (query, dataset_key, label)."""
    end = min(end, now)
    if start >= now - HOURLY_RETENTION + timedelta(minutes=5):
        frm = _hour_floor(start).strftime('%Y-%m-%dT%H:%M:%SZ')
        to = end.strftime('%Y-%m-%dT%H:%M:%SZ')
        return (
            '{ viewer { zones(filter:{zoneTag:"%s"}) { g: httpRequests1hGroups(limit:1, '
            'filter:{datetime_geq:"%s", datetime_lt:"%s"}) '
            '{ uniq { uniques } sum { requests pageViews } } } } }' % (zone, frm, to),
            'hourly',
        )
    return (
        '{ viewer { zones(filter:{zoneTag:"%s"}) { g: httpRequests1dGroups(limit:1, '
        'filter:{date_geq:"%s", date_leq:"%s"}) '
        '{ uniq { uniques } sum { requests pageViews } } } } }'
        % (zone, start.date().isoformat(), end.date().isoformat()),
        'daily',
    )


def fetch_traffic(start, end, *, now=None):
    """{unique_visitors, requests, page_views, granularity} or None.

    Never raises: a Cloudflare outage or a bad token must not break the admin
    dashboard. Cached per window for 10 minutes.
    """
    token, zone = _config()
    if not (token and zone):
        return None
    now = now or timezone.now()
    query, granularity = _build_query(zone, start, end, now)
    key = f'cf_traffic:{zone}:{hash(query)}'
    cached = cache.get(key)
    if cached is not None:
        return cached or None   # {} = remembered failure

    result = None
    try:
        resp = requests.post(
            GRAPHQL_URL,
            json={'query': query},
            headers={'Authorization': f'Bearer {token}'},
            timeout=TIMEOUT_SECONDS,
        )
        body = resp.json()
        if body.get('errors'):
            log.warning('cloudflare analytics: %s', body['errors'][0].get('message'))
        else:
            rows = body['data']['viewer']['zones'][0]['g']
            row = rows[0] if rows else {'uniq': {'uniques': 0}, 'sum': {'requests': 0, 'pageViews': 0}}
            result = {
                'unique_visitors': int(row['uniq']['uniques'] or 0),
                'requests': int(row['sum']['requests'] or 0),
                'page_views': int(row['sum']['pageViews'] or 0),
                'granularity': granularity,
            }
    except Exception as exc:   # network, JSON, unexpected shape
        log.warning('cloudflare analytics failed: %s', exc)

    # Cache failures briefly too, so a broken token doesn't add a 6 s wait
    # to every dashboard load.
    cache.set(key, result or {}, CACHE_SECONDS if result else 60)
    return result


def fetch_details(start, end, *, now=None):
    """Per-day (or per-hour, for windows Cloudflare keeps hourly) series plus
    top countries and browser families, for the dashboard's Cloudflare panel.

    {series: [{date, unique_visitors, page_views, requests}], countries: [...],
     browsers: [...], granularity} or None. Same never-raise / cache rules as
    fetch_traffic().
    """
    token, zone = _config()
    if not (token and zone):
        return None
    now = now or timezone.now()
    end = min(end, now)
    hourly = start >= now - HOURLY_RETENTION + timedelta(minutes=5) and (end - start) <= timedelta(days=2)
    if hourly:
        frm = _hour_floor(start).strftime('%Y-%m-%dT%H:%M:%SZ')
        to = end.strftime('%Y-%m-%dT%H:%M:%SZ')
        series_q = ('s: httpRequests1hGroups(limit:100, orderBy:[datetime_ASC], '
                    'filter:{datetime_geq:"%s", datetime_lt:"%s"}) '
                    '{ dimensions { t: datetime } uniq { uniques } sum { pageViews requests } }' % (frm, to))
        maps_q = ('m: httpRequests1hGroups(limit:1, filter:{datetime_geq:"%s", datetime_lt:"%s"}) '
                  '{ sum { countryMap { clientCountryName requests } browserMap { uaBrowserFamily pageViews } } }'
                  % (frm, to))
    else:
        d1, d2 = start.date().isoformat(), end.date().isoformat()
        series_q = ('s: httpRequests1dGroups(limit:400, orderBy:[date_ASC], '
                    'filter:{date_geq:"%s", date_leq:"%s"}) '
                    '{ dimensions { t: date } uniq { uniques } sum { pageViews requests } }' % (d1, d2))
        maps_q = ('m: httpRequests1dGroups(limit:1, filter:{date_geq:"%s", date_leq:"%s"}) '
                  '{ sum { countryMap { clientCountryName requests } browserMap { uaBrowserFamily pageViews } } }'
                  % (d1, d2))
    query = '{ viewer { zones(filter:{zoneTag:"%s"}) { %s %s } } }' % (zone, series_q, maps_q)
    key = f'cf_details:{zone}:{hash(query)}'
    cached = cache.get(key)
    if cached is not None:
        return cached or None

    result = None
    try:
        resp = requests.post(GRAPHQL_URL, json={'query': query},
                             headers={'Authorization': f'Bearer {token}'}, timeout=TIMEOUT_SECONDS)
        body = resp.json()
        if body.get('errors'):
            log.warning('cloudflare details: %s', body['errors'][0].get('message'))
        else:
            z = body['data']['viewer']['zones'][0]
            maps = (z.get('m') or [{}])[0].get('sum') or {}
            result = {
                'granularity': 'hourly' if hourly else 'daily',
                'series': [{
                    't': row['dimensions']['t'],
                    'unique_visitors': int(row['uniq']['uniques'] or 0),
                    'page_views': int(row['sum']['pageViews'] or 0),
                    'requests': int(row['sum']['requests'] or 0),
                } for row in z.get('s') or []],
                'countries': sorted(
                    ({'label': c['clientCountryName'], 'value': int(c['requests'] or 0)}
                     for c in maps.get('countryMap') or []),
                    key=lambda r: -r['value'])[:10],
                'browsers': sorted(
                    ({'label': b['uaBrowserFamily'], 'value': int(b['pageViews'] or 0)}
                     for b in maps.get('browserMap') or []),
                    key=lambda r: -r['value'])[:12],
            }
    except Exception as exc:
        log.warning('cloudflare details failed: %s', exc)
    cache.set(key, result or {}, CACHE_SECONDS if result else 60)
    return result
