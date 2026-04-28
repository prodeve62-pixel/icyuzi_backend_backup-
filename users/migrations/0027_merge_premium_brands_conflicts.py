from django.db import migrations


class Migration(migrations.Migration):
    """
    Merge migration: resolves three parallel leaf nodes that arose when
    the feature/trust-tracking-notifications branch and the
    claude/fix-serializer-booleans branch diverged after 0024_merge.

    Leaves being merged:
      0023_vendorprofile_has_accepted_terms  — branched before 0024, not picked
                                               up by our patched 0024 dependency
      0025_vendor_tier_and_targeted_premium_brand — no-op stub from current branch
      0026_targetedpremiumbrand              — real schema from feature branch

    No schema changes — Django just needs a single shared leaf to proceed.
    """

    dependencies = [
        ('users', '0023_vendorprofile_has_accepted_terms'),
        ('users', '0025_vendor_tier_and_targeted_premium_brand'),
        ('users', '0026_targetedpremiumbrand'),
    ]

    operations = []
