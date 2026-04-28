from django.db import migrations


class Migration(migrations.Migration):
    """
    Merge migration: resolves the two parallel 0023 leaf nodes created when
    0023_vendorprofile_has_accepted_terms and 0023_vendorprofile_tin_file
    were both branched off 0022_vendorprofile_kinyarwanda_fields independently.
    No schema changes — Django just needs a single shared leaf to proceed.
    """

    dependencies = [
        ('users', '0023_vendorprofile_has_accepted_terms'),
        ('users', '0023_vendorprofile_tin_file'),
    ]

    operations = []
