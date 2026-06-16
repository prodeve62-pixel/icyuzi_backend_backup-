"""Clean up expiry dates on rejected/revoked subscriptions.

Before this migration, rejecting a subscription left both the row's
start_date / end_date AND the vendor's subscription_expiry intact.
That made the admin UI render a misleading future 'Expires at' line on
rejected rows and — worse — left _public_shop_q() treating the shop as
still active because subscription_expiry was still in the future.

This migration brings the data into line with the new reject() and
revoke endpoint behaviour:

  1. Every VendorSubscription whose status is REJECTED or REVOKED has
     its start_date and end_date cleared.

  2. Every VendorProfile.subscription_expiry that came from such a row
     (i.e. the vendor has no remaining APPROVED + is_active=True
     subscription) is set to NULL, so the shop slides into the expired
     state immediately for the public storefront, the buy CTAs are
     hidden, and order customer-info redaction kicks in.

Idempotent. Safe to run multiple times; the .update(...) calls are
no-ops when the data is already clean.
"""

from django.db import migrations


def clear_rejected_dates(apps, schema_editor):
    VendorSubscription = apps.get_model('users', 'VendorSubscription')
    VendorProfile = apps.get_model('users', 'VendorProfile')

    # 1. Clear date windows on every rejected / revoked subscription row.
    closed = VendorSubscription.objects.filter(
        status__in=('REJECTED', 'REVOKED'),
    )
    closed.update(start_date=None, end_date=None, is_active=False)

    # 2. Drop subscription_expiry on any vendor who no longer has an
    #    APPROVED + is_active row backing it. We walk the queryset here
    #    rather than using a subquery so the migration stays readable
    #    and works on every supported database backend.
    vendors_with_expiry = VendorProfile.objects.exclude(subscription_expiry__isnull=True)
    for vendor in vendors_with_expiry.iterator():
        has_active = VendorSubscription.objects.filter(
            vendor=vendor,
            status='APPROVED',
            is_active=True,
        ).exists()
        if not has_active:
            vendor.subscription_expiry = None
            vendor.save(update_fields=['subscription_expiry'])


def noop_reverse(apps, schema_editor):
    # Data cleanup — no sensible reverse. Migrations.RunPython.noop would
    # let `migrate users 0042` succeed; we want that, so use it.
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0042_vendorprofile_is_featured'),
    ]

    operations = [
        migrations.RunPython(clear_rejected_dates, noop_reverse),
    ]
