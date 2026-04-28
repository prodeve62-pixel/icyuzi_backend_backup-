from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0024_merge_0023_migrations'),
    ]

    operations = [
        migrations.AddField(
            model_name='vendorprofile',
            name='vendor_tier',
            field=models.CharField(
                choices=[('REGULAR', 'Regular'), ('PREMIUM', 'Premium / Business')],
                default='REGULAR',
                max_length=10,
            ),
        ),
        # Widen the package column to accommodate 'BUSINESS' (8 chars < existing max_length=20, no op needed)
        # Update choices metadata on VendorSubscription.package so admin reflects BUSINESS option.
        migrations.AlterField(
            model_name='vendorsubscription',
            name='package',
            field=models.CharField(
                choices=[
                    ('BASIC',      'VIP Basic - 3,000 RWF/month'),
                    ('STANDARD',   'VIP Standard - 5,000 RWF/month'),
                    ('PREMIUM',    'VIP Premium - 10,000 RWF/month'),
                    ('BUSINESS',   'Business Premium - 40,000 RWF/month'),
                    ('FREE_TRIAL', 'Free Trial - 0 RWF'),
                ],
                default='STANDARD',
                max_length=20,
            ),
        ),
    ]
