from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    """Create the VendorSocialLink table.

    A vendor may have zero or many social-media presences (Instagram, Facebook,
    TikTok, etc.). Each row stores the platform type, the destination URL, an
    optional human-readable label, and a display-order hint.

    This migration was separated from 0036_vendorprofile_business_links because
    the original 0037_alter_vendorsociallink_id failed — the table had never
    been created. This migration replaces that broken file and creates the table
    from scratch.
    """

    dependencies = [
        ('users', '0036_vendorprofile_business_links'),
    ]

    operations = [
        migrations.CreateModel(
            name='VendorSocialLink',
            fields=[
                ('id', models.AutoField(
                    auto_created=True,
                    primary_key=True,
                    serialize=False,
                    verbose_name='ID',
                )),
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
                    blank=True,
                    default='',
                    help_text='Optional display label (defaults to the platform name).',
                    max_length=80,
                )),
                ('order', models.PositiveIntegerField(
                    default=0,
                    help_text='Lower = displayed first.',
                )),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('vendor', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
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
