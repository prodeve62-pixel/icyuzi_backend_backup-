"""
Email shops whose prices haven't been confirmed for a while.

    python manage.py send_price_reminders            # send
    python manage.py send_price_reminders --dry-run  # list who would get one

Run it once a day (Railway cron). Each run picks shops that

  - are publicly visible (products.views._public_shop_q),
  - have an email address,
  - have at least one active product whose price is older than
    PRICE_AGING_DAYS (30), and
  - weren't reminded in the last PRICE_REMINDER_EVERY_DAYS (14),

so a shop hears from us at most every two weeks, and only while something is
actually out of date. The email lists those products with two buttons:
"All prices are still correct" (a signed link, no sign-in, confirms only) and
"Update prices" (the dashboard's quick price editor).
"""
from datetime import timedelta

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.core.management.base import BaseCommand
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


class Command(BaseCommand):
    help = 'Email shops whose product prices have not been confirmed recently.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='List the shops without sending.')
        parser.add_argument('--limit', type=int, default=0, help='Send to at most this many shops.')

    def handle(self, *args, dry_run=False, limit=0, **opts):
        now = timezone.now()
        cutoff = aging_cutoff(now)
        every = int(getattr(settings, 'PRICE_REMINDER_EVERY_DAYS', 14))
        reminded_before = now - timedelta(days=every)

        stale_q = Q(is_active=True) & (Q(price_confirmed_at__lt=cutoff) | Q(price_confirmed_at__isnull=True))
        shops = (
            VendorProfile.objects.filter(_public_shop_q())
            .filter(Q(price_reminder_sent_at__isnull=True) | Q(price_reminder_sent_at__lt=reminded_before))
            .exclude(user__email='')
            .exclude(user__email__isnull=True)
            .select_related('user')
            .order_by('pk')
        )

        sent = skipped = 0
        for shop in shops.iterator():
            stale = Product.objects.filter(stale_q, vendor_id=shop.user_id)
            total = stale.count()
            if not total:
                continue
            listed = list(stale.order_by('price_confirmed_at', 'id')[:MAX_LISTED])
            if dry_run:
                self.stdout.write(f"would remind #{shop.pk} {shop.shop_name!r} <{shop.user.email}>: {total} stale")
                sent += 1
            else:
                subject, text, html = build_reminder(shop, listed, total, now)
                msg = EmailMultiAlternatives(subject=subject, body=text,
                                             from_email=settings.DEFAULT_FROM_EMAIL, to=[shop.user.email])
                msg.attach_alternative(html, 'text/html')
                try:
                    delivered = msg.send(fail_silently=False) > 0
                except Exception as exc:
                    self.stderr.write(f"failed #{shop.pk} {shop.user.email}: {exc}")
                    delivered = False
                if delivered:
                    VendorProfile.objects.filter(pk=shop.pk).update(price_reminder_sent_at=now)
                    sent += 1
                else:
                    skipped += 1
            if limit and sent >= limit:
                break

        verb = 'would send' if dry_run else 'sent'
        self.stdout.write(self.style.SUCCESS(f"price reminders: {verb} {sent}, failed {skipped}"))
