from django.db import migrations, models


class Migration(migrations.Migration):
    """Add business-type discriminator + two external URL fields to
    VendorProfile so the homepage's premium-brand showcase can render
    type-specific CTAs (Hotel: Booking + Catalogue, others: Visit Shop, etc.).
    Also creates the VendorSocialLink table so a vendor can register multiple
    social media presences (Instagram, Facebook, TikTok…).

    All scalar fields default to safe values — ADD COLUMN is metadata-only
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
        migrations.CreateModel(
            name='VendorSocialLink',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('platform', models.CharField(
                    choices=[
                        ('INSTAGRAM', 'Instagram'),
                        ('FACEBOOK', 'Facebook'),
                        ('TWITTER', 'X / Twitter'),
                        ('TIKTOK', 'TikTok'),
                        ('YOUTUBE', 'YouTube'),
                        ('LINKEDIN', 'LinkedIn'),
                        ('WHATSAPP', 'WhatsApp'),
                        ('TELEGRAM', 'Telegram'),
                        ('OTHER', 'Other'),
                    ],
                    default='OTHER',
                    help_text='Drives the icon rendered on the public-facing card.',
                    max_length=15,
                )),
                ('url', models.URLField(max_length=500)),
                ('label', models.CharField(
                    blank=True, default='',
                    help_text='Optional display label (defaults to the platform name).',
                    max_length=80,
                )),
                ('order', models.PositiveIntegerField(default=0, help_text='Lower = displayed first.')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('vendor', models.ForeignKey(
                    on_delete=models.deletion.CASCADE,
                    related_name='social_links',
                    to='users.vendorprofile',
                )),
            ],
            options={
                'verbose_name': 'Vendor Social Link',
                'verbose_name_plural': 'Vendor Social Links',
                'ordering': ['order', 'id'],
            },
        ),
    ]
