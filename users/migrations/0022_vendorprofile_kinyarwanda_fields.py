import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0021_vendorsubscription_months_discount'),
    ]

    operations = [
        # created_at: records when the VendorProfile itself was created so the
        # 24-hour free-trial window is independent of user.date_joined.
        # Existing rows get the current time as a one-off default.
        migrations.AddField(
            model_name='vendorprofile',
            name='created_at',
            field=models.DateTimeField(auto_now_add=True, default=django.utils.timezone.now),
            preserve_default=False,
        ),
        # has_accepted_kinyarwanda_terms: tracks acceptance of the Icyuzi
        # Kinyarwanda Agreement by the vendor.
        migrations.AddField(
            model_name='vendorprofile',
            name='has_accepted_kinyarwanda_terms',
            field=models.BooleanField(default=False),
        ),
        # Index on created_at to support the _public_shop_q() free-trial filter:
        # WHERE created_at >= (NOW() - INTERVAL 24 HOUR)
        migrations.AddIndex(
            model_name='vendorprofile',
            index=models.Index(fields=['created_at'], name='vendor_created_at_idx'),
        ),
    ]
