from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0022_vendorprofile_kinyarwanda_fields'),
    ]

    operations = [
        # has_accepted_terms: tracks whether the vendor has accepted the
        # Icyuzi Market Vendor Partner Agreement via POST /api/vendor/accept-contract/.
        # Defaults to False; set to True by the accept_vendor_contract view.
        migrations.AddField(
            model_name='vendorprofile',
            name='has_accepted_terms',
            field=models.BooleanField(default=False),
        ),
    ]
