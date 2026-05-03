"""
Grandfather every user that exists at the time this migration runs by
setting is_verified=True. From this point forward, is_verified is
redefined to mean "user has proven ownership of their email address."
New users created after this migration default to is_verified=False
and must complete the verification flow before they can log in.
"""
from django.db import migrations


def grandfather_existing_users(apps, schema_editor):
    User = apps.get_model('users', 'User')
    User.objects.filter(is_verified=False).update(is_verified=True)


def reverse_noop(apps, schema_editor):
    # Intentionally no-op. We never want to flip verified users back to
    # unverified just because the migration is rolled back.
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0031_user_totp_secret_user_is_2fa_enabled'),
    ]

    operations = [
        migrations.RunPython(grandfather_existing_users, reverse_noop),
    ]
