"""
Price reminder emails — who is due, and sending one.

Shared by `manage.py send_price_reminders` (the daily scheduled job) and the
admin Broadcast page's "Price reminders" panel (products/price_views.py), so
both follow exactly the same rules:

  - a shop is due when it is publicly visible, has an email address, has at
    least one active product unconfirmed for PRICE_AGING_DAYS (30), and was not
    reminded in the last PRICE_REMINDER_EVERY_DAYS (14);
  - sending first *claims* the shop by stamping price_reminder_sent_at with a
    conditional UPDATE that only succeeds while the shop is still due. Two
    admins clicking at once, or the button racing the scheduled job, can't
    email a shop twice; a failed send gives the claim back.
"""
from datetime import timedelta

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db.models import Q
from django.utils import timezone
from django.utils.html import escape

from products.models import Product
from products.price_freshness import aging_cutoff, aging_days, price_age_days
from products.price_views import make_confirm_token
from products.views import _public_shop_q
from users.models import VendorProfile

MAX_LISTED = 15


def _rwf(value):
    try:
        return f"{float(value):,.0f} RWF"
    except (TypeError, ValueError):
        return f"{value} RWF"


def _frontend():
    return (getattr(settings, 'FRONTEND_URL', '') or 'https://www.icyuzi.rw').rstrip('/')


def build_reminder(shop, stale_products, total_stale, now):
    """(subject, text, html) for one shop."""
    token = make_confirm_token(shop)
    confirm_url = f"{_frontend()}/prices/confirm?token={token}"
    editor_url = f"{_frontend()}/dashboard/vendor/prices"
    name = shop.shop_name or 'your shop'
    days = aging_days()

    rows_html = ''.join(
        '<tr>'
        f'<td style="padding:8px 0;border-bottom:1px solid #eee">{escape(p.name_en or p.name_rw or "Product")}</td>'
        f'<td style="padding:8px 0;border-bottom:1px solid #eee;text-align:right;white-space:nowrap">{_rwf(p.price)}</td>'
        f'<td style="padding:8px 0 8px 12px;border-bottom:1px solid #eee;text-align:right;color:#888;white-space:nowrap">'
        f'{price_age_days(p.price_confirmed_at, now) or "?"} days ago</td>'
        '</tr>'
        for p in stale_products
    )
    more = total_stale - len(stale_products)
    more_html = f'<p style="font-size:13px;color:#666;margin:8px 0 0">…and {more} more.</p>' if more > 0 else ''

    subject = f"{name}: are these prices still correct?"
    html = (
        '<div style="background:#f5f6f8;padding:24px 12px;font-family:Arial,Helvetica,sans-serif;color:#111">'
        '<div style="max-width:560px;margin:0 auto;background:#fff;border-radius:12px;padding:28px">'
        f'<h1 style="font-size:20px;margin:0 0 12px">Are your prices still correct?</h1>'
        f'<p style="font-size:15px;margin:0 0 6px">Hello {escape(name)},</p>'
        f'<p style="font-size:15px;margin:0 0 16px">{total_stale} of your prices haven’t been confirmed in over {days} days. '
        'Shoppers see a note asking them to check prices with you until you confirm them.</p>'
        '<p style="font-size:14px;margin:0 0 16px;color:#555">Muraho! Ibiciro bimwe ntibyemejwe mu minsi irenga '
        f'{days}. Emeza ko bikiri byo, cyangwa ubihindure.</p>'
        f'<table width="100%" cellspacing="0" cellpadding="0" style="font-size:14px">{rows_html}</table>{more_html}'
        '<p style="margin:24px 0 0">'
        f'<a href="{escape(confirm_url)}" style="display:inline-block;background:#111;color:#fff;text-decoration:none;'
        'padding:12px 20px;border-radius:8px;font-weight:bold;margin:0 8px 8px 0">Yes, all prices are correct</a>'
        f'<a href="{escape(editor_url)}" style="display:inline-block;border:1px solid #111;color:#111;text-decoration:none;'
        'padding:11px 20px;border-radius:8px;font-weight:bold;margin:0 0 8px">Update prices</a>'
        '</p>'
        f'<p style="font-size:12px;color:#888;margin:16px 0 0">The first button confirms every active product’s '
        f'current price without signing in. It works for {getattr(settings, "PRICE_CONFIRM_LINK_DAYS", 21)} days.</p>'
        '<p style="font-size:12px;color:#888;margin:24px 0 0">Icyuzi Market &middot; icyuzi.rw</p>'
        '</div></div>'
    )
    lines = "\n".join(
        f"  - {p.name_en or p.name_rw or 'Product'}: {_rwf(p.price)} "
        f"(confirmed {price_age_days(p.price_confirmed_at, now) or '?'} days ago)"
        for p in stale_products
    )
    text = (
        f"Hello {name},\n\n"
        f"{total_stale} of your prices haven't been confirmed in over {days} days:\n\n{lines}\n"
        + (f"  ...and {more} more.\n" if more > 0 else "")
        + f"\nAll prices still correct? Confirm them here (no sign-in needed):\n{confirm_url}\n\n"
        f"Need to change some? Update them here:\n{editor_url}\n\n— Icyuzi Market\n"
    )
    return subject, text, html



def every_days():
    return int(getattr(settings, 'PRICE_REMINDER_EVERY_DAYS', 14))


def _stale_q(now):
    cutoff = aging_cutoff(now)
    return Q(is_active=True) & (Q(price_confirmed_at__lt=cutoff) | Q(price_confirmed_at__isnull=True))


def _cooldown_q(now):
    reminded_before = now - timedelta(days=every_days())
    return Q(price_reminder_sent_at__isnull=True) | Q(price_reminder_sent_at__lt=reminded_before)


def _with_email(qs):
    return qs.exclude(user__email='').exclude(user__email__isnull=True)


def shops_with_stale_prices(now=None):
    """Every reachable public shop with at least one out-of-date price, due or not."""
    now = now or timezone.now()
    stale_vendor_ids = Product.objects.filter(_stale_q(now)).values('vendor_id')
    return (
        _with_email(VendorProfile.objects.filter(_public_shop_q()))
        .filter(user_id__in=stale_vendor_ids)
        .select_related('user')
        .order_by('pk')
    )


def due_shops(now=None):
    """Shops a reminder should go to now (stale prices and not reminded recently)."""
    now = now or timezone.now()
    return shops_with_stale_prices(now).filter(_cooldown_q(now))


def stale_summary(shop, now=None):
    """(count, oldest_days, listed products) for one shop."""
    now = now or timezone.now()
    stale = Product.objects.filter(_stale_q(now), vendor_id=shop.user_id)
    listed = list(stale.order_by('price_confirmed_at', 'id')[:MAX_LISTED])
    oldest = price_age_days(listed[0].price_confirmed_at, now) if listed else None
    return stale.count(), oldest, listed


def claim(shop, now):
    """Reserve this shop's reminder slot. False when another sender got there first."""
    return bool(
        VendorProfile.objects.filter(pk=shop.pk).filter(_cooldown_q(now))
        .update(price_reminder_sent_at=now)
    )


def release(shop, previous):
    VendorProfile.objects.filter(pk=shop.pk).update(price_reminder_sent_at=previous)


def send_reminder(shop, now=None):
    """Claim, build and send one shop's reminder. Returns 'sent', 'skipped' or 'failed'."""
    now = now or timezone.now()
    previous = shop.price_reminder_sent_at
    total, _oldest, listed = stale_summary(shop, now)
    if not total:
        return 'skipped'
    if not claim(shop, now):
        return 'skipped'
    subject, text, html = build_reminder(shop, listed, total, now)
    msg = EmailMultiAlternatives(subject=subject, body=text,
                                 from_email=settings.DEFAULT_FROM_EMAIL, to=[shop.user.email])
    msg.attach_alternative(html, 'text/html')
    try:
        delivered = msg.send(fail_silently=False) > 0
    except Exception:
        delivered = False
    if not delivered:
        release(shop, previous)
        return 'failed'
    return 'sent'
