from django.db import migrations


class Migration(migrations.Migration):
    """
    No-op migration. The schema changes originally generated here
    (AddField vendor_tier, CreateModel TargetedPremiumBrand) are already
    applied to production via 0025_vendorprofile_vendor_tier and
    0026_targetedpremiumbrand (which came from a parallel branch).
    This file must exist as a merge point; 0027_merge_premium_brands_conflicts
    depends on it.
    """

    dependencies = [
        ('users', '0024_merge_0023_migrations'),
    ]

    operations = []
