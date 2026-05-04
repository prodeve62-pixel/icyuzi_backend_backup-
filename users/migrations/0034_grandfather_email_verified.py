"""
Grandfather every user that exists at deploy time by setting
email_verified=True. New users created after this migration default to
email_verified=False and must complete the email-verification flow
before they can log in.

Note: this is the SECOND grandfather migration touching verification
state. Migration 0032 set is_verified=True for everyone, which conflated
"vendor badge" with "email proven real" — that field has now been
re-narrowed to mean only the badge. This migration introduces the
correct field for the email-ownership signal.
"""
from django.db import migrations


def grandfather_existing_users(apps, schema_editor):
    User = apps.get_model('users', 'User')
    User.objects.filter(email_verified=False).update(email_verified=True)


def reverse_noop(apps, schema_editor):
    # We never want to flip verified-by-email users back to unverified
    # just because the migration is rolled back.
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0033_email_verified_field'),
    ]

    operations = [
        migrations.RunPython(grandfather_existing_users, reverse_noop),
    ]
