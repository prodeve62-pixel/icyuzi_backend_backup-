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

The same rules and sending code (products/price_reminders.py) back the admin
Broadcast page's "Price reminders" panel, so an admin can preview and send
by hand without ever double-emailing a shop the job already reached.
"""
from django.core.management.base import BaseCommand
from django.utils import timezone

from products.price_reminders import due_shops, send_reminder, stale_summary


class Command(BaseCommand):
    help = 'Email shops whose product prices have not been confirmed recently.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='List the shops without sending.')
        parser.add_argument('--limit', type=int, default=0, help='Send to at most this many shops.')

    def handle(self, *args, dry_run=False, limit=0, **opts):
        now = timezone.now()
        sent = failed = 0
        for shop in due_shops(now).iterator():
            if dry_run:
                total, _oldest, _listed = stale_summary(shop, now)
                self.stdout.write(f"would remind #{shop.pk} {shop.shop_name!r} <{shop.user.email}>: {total} stale")
                sent += 1
            else:
                outcome = send_reminder(shop, now)
                if outcome == 'sent':
                    sent += 1
                elif outcome == 'failed':
                    failed += 1
                    self.stderr.write(f"failed #{shop.pk} {shop.user.email}")
            if limit and sent >= limit:
                break

        verb = 'would send' if dry_run else 'sent'
        self.stdout.write(self.style.SUCCESS(f"price reminders: {verb} {sent}, failed {failed}"))
