"""
Report shop handles that can't be used as a subdomain (<handle>.icyuzi.rw).

Usage:
    python manage.py report_unsafe_handles           # table
    python manage.py report_unsafe_handles --csv     # CSV on stdout

Read-only: nothing is renamed. Each row carries a suggested DNS-safe
replacement that is unique against every other handle (and every other
suggestion), so the list can be handed to support to agree renames with the
vendors. Until a shop is renamed it keeps working at
https://www.icyuzi.rw/store/<old_handle> — see users/handles.shop_url().

Exit status is 0 either way; the count is on the last line.
"""
import csv
import re

from django.core.management.base import BaseCommand

from users.handles import RESERVED_HANDLES, handle_problem, is_dns_safe_handle
from users.models import VendorProfile


def suggest_handle(raw, taken):
    """Closest DNS-safe handle to `raw` that isn't in `taken`."""
    base = re.sub(r'[^a-z0-9-]+', '-', (raw or '').strip().lstrip('@').lower())
    base = re.sub(r'-{2,}', '-', base).strip('-')[:63].strip('-')
    if len(base) < 3:
        base = f'{base}-shop'.strip('-') if base else 'shop'
    if base in RESERVED_HANDLES or not is_dns_safe_handle(base):
        base = f'{base[:58].strip("-")}-shop'

    candidate, n = base, 2
    while candidate in taken or not is_dns_safe_handle(candidate):
        suffix = f'-{n}'
        candidate = f'{base[:63 - len(suffix)].strip("-")}{suffix}'
        n += 1
    return candidate


class Command(BaseCommand):
    help = 'List shop handles that are not valid subdomains, with a suggested replacement.'

    def add_arguments(self, parser):
        parser.add_argument('--csv', action='store_true', help='Write CSV to stdout.')

    def handle(self, *args, **options):
        shops = list(
            VendorProfile.objects
            .exclude(handle__isnull=True).exclude(handle='')
            .order_by('pk')
            .values_list('pk', 'shop_name', 'handle')
        )
        taken = {h for _, _, h in shops}
        rows = []
        for pk, name, handle in shops:
            problem = handle_problem(handle)
            if not problem:
                continue
            suggestion = suggest_handle(handle, taken)
            taken.add(suggestion)
            rows.append((pk, name or '', handle, problem, suggestion))

        if options['csv']:
            writer = csv.writer(self.stdout)
            writer.writerow(['vendor_profile_id', 'shop_name', 'handle', 'problem', 'suggested_handle'])
            writer.writerows(rows)
        else:
            for pk, name, handle, problem, suggestion in rows:
                self.stdout.write(f'#{pk:<6} {handle!r:<32} → {suggestion:<32} {name} — {problem}')

        style = self.style.WARNING if rows else self.style.SUCCESS
        self.stderr.write(style(f'{len(rows)} of {len(shops)} handles are not DNS-safe.'))
