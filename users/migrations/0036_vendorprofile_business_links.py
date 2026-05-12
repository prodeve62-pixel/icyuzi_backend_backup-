from django.db import migrations, models


class Migration(migrations.Migration):
    """Add business-type discriminator + three external URL fields to
    VendorProfile so the homepage's premium-brand showcase can render
    type-specific CTAs (Hotel: Website + Catalogue, others: Visit Shop, etc.).

    All four fields default to safe values — ADD COLUMN is metadata-only
    on MySQL 8+, the users_vendorprofile table has no FULLTEXT index, so
    no ALGORITHM=COPY workaround is needed here.
    """

    dependencies = [
        ('users', '0035_vendorprofile_metrics'),
    ]

    operations = [
        migrations.AddField(
            model_name='vendorprofile',
            name='business_type',
            field=models.CharField(
                choices=[
                    ('HOTEL', 'Hotel / Hospitality'),
                    ('RESTAURANT', 'Restaurant / Café'),
                    ('SUPERMARKET', 'Supermarket / Grocery'),
                    ('RETAIL', 'Retail Shop'),
                    ('SERVICE', 'Service Provider'),
                    ('OTHER', 'Other'),
                ],
                default='OTHER',
                help_text='Drives the action buttons on the premium-brands showcase.',
                max_length=15,
            ),
        ),
        migrations.AddField(
            model_name='vendorprofile',
            name='website_url',
            field=models.URLField(
                blank=True,
                default='',
                help_text='Official website. Shown as "Visit Website" on premium-brand cards.',
                max_length=500,
            ),
        ),
        migrations.AddField(
            model_name='vendorprofile',
            name='booking_url',
            field=models.URLField(
                blank=True,
                default='',
                help_text='Direct booking / reservation URL. Used for hotels and restaurants.',
                max_length=500,
            ),
        ),
        migrations.AddField(
            model_name='vendorprofile',
            name='social_url',
            field=models.URLField(
                blank=True,
                default='',
                help_text='Instagram / Facebook / LinkedIn page URL.',
                max_length=500,
            ),
        ),
    ]
