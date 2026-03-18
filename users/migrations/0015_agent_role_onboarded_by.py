import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0014_user_role_catalog_manager'),
    ]

    operations = [
        # Add AGENT to role choices (no max_length change needed — 'AGENT' is 5 chars,
        # already fits within max_length=15)
        migrations.AlterField(
            model_name='user',
            name='role',
            field=models.CharField(
                choices=[
                    ('CUSTOMER',        'Customer'),
                    ('VENDOR',          'Vendor'),
                    ('ADMIN',           'Admin'),
                    ('MODERATOR',       'Moderator'),
                    ('SUPPORT',         'Support'),
                    ('FINANCE',         'Finance'),
                    ('CATALOG_MANAGER', 'Catalog Manager'),
                    ('AGENT',           'Field Agent'),
                ],
                default='CUSTOMER',
                max_length=15,
            ),
        ),
        # Add onboarded_by FK to VendorProfile
        migrations.AddField(
            model_name='vendorprofile',
            name='onboarded_by',
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name='onboarded_vendors',
                to=settings.AUTH_USER_MODEL,
            ),
        ),
    ]
