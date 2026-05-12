from django.db import migrations


class Migration(migrations.Migration):
    """
    Merge migration: resolves the two parallel 0037 leaf nodes created when
    0037_vendorprofile_total_visits and 0037_vendorsociallink were both
    branched off 0036_vendorprofile_business_links independently. No schema
    changes — Django just needs a single shared leaf to proceed.
    """

    dependencies = [
        ('users', '0037_vendorprofile_total_visits'),
        ('users', '0037_vendorsociallink'),
    ]

    operations = []
