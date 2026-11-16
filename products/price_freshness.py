"""
How long ago a product's price was confirmed by its shop.

Vendors leave prices untouched for months, and a shopper can't tell a price
set yesterday from one set last year. Every product therefore carries
`price_confirmed_at`: set when the price (or the "was" price) changes, and
when the vendor confirms their prices are still right — from the dashboard's
quick price editor or from the reminder email's one-click link.

    fresh  confirmed within PRICE_AGING_DAYS (30)
    aging  older than that — the product page asks shoppers to check with the seller
    stale  older than PRICE_STALE_DAYS (60) — a stronger "may be out of date" note

Nothing is hidden or demoted: the status is information for the shopper and a
nudge for the vendor (`manage.py send_price_reminders`).
"""
from datetime import timedelta

from django.conf import settings
from django.utils import timezone


def aging_days():
    return int(getattr(settings, 'PRICE_AGING_DAYS', 30))


def stale_days():
    return int(getattr(settings, 'PRICE_STALE_DAYS', 60))


def price_age_days(confirmed_at, now=None):
    if not confirmed_at:
        return None
    now = now or timezone.now()
    return max((now - confirmed_at).days, 0)


def price_status(confirmed_at, now=None):
    """'fresh' | 'aging' | 'stale', or None when there is no date at all."""
    days = price_age_days(confirmed_at, now)
    if days is None:
        return None
    if days >= stale_days():
        return 'stale'
    if days >= aging_days():
        return 'aging'
    return 'fresh'


def aging_cutoff(now=None):
    """Prices confirmed before this moment need the vendor's attention."""
    return (now or timezone.now()) - timedelta(days=aging_days())
