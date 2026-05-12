from django.db import migrations, models


class Migration(migrations.Migration):
    """Add VendorProfile.total_visits — atomic counter for premium-brand
    visitor interactions. Bumped by POST /api/vendors/<id>/track-brand-visit/
    on every product / service / website / booking / social click that
    originates from the homepage Trusted Brands carousel or the shop detail
    page external-links row. Surfaced on the card as a "👁 1,234 visits" pill.

    Default of 0 makes this safe to add to the existing 800+ vendor rows —
    ADD COLUMN with a literal default is metadata-only on MySQL 8.
    """

    dependencies = [
        ('users', '0036_vendorprofile_business_links'),
    ]

    operations = [
        migrations.AddField(
            model_name='vendorprofile',
            name='total_visits',
            field=models.PositiveIntegerField(default=0),
        ),
    ]
