from django.db import migrations, models


def migrate_basic_to_standard(apps, schema_editor):
    """
    The 3,000 RWF BASIC tier was retired in favour of the 5,000 RWF
    STANDARD tier (which is now branded as "Basic" in the UI).

    Convert every existing BASIC subscription — pending, approved, or
    rejected — to STANDARD. They keep their existing amount on the row
    (3,000 RWF for historical accounting) but their tier label and
    feature set move to the new entry-level tier on the next renewal.
    """
    VendorSubscription = apps.get_model('users', 'VendorSubscription')
    VendorSubscription.objects.filter(package='BASIC').update(package='STANDARD')


def reverse_migrate_basic(apps, schema_editor):
    # Best-effort reverse: there is no way to distinguish "originally
    # BASIC" from "originally STANDARD" after the forward migration runs,
    # so the reverse is a no-op. Restoring BASIC requires a backup.
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0040_vendorprofile_social_url_nullable'),
    ]

    operations = [
        migrations.RunPython(migrate_basic_to_standard, reverse_migrate_basic),
        migrations.AlterField(
            model_name='vendorsubscription',
            name='package',
            field=models.CharField(
                choices=[
                    ('STANDARD', 'Basic - 5,000 RWF/month'),
                    ('PREMIUM', 'VIP - 10,000 RWF/month'),
                    ('BUSINESS', 'Enterprise - 40,000 RWF/month'),
                    ('FREE_TRIAL', 'Free Trial - 0 RWF'),
                    ('BASIC', 'Basic (retired) - 3,000 RWF/month'),
                ],
                default='STANDARD',
                max_length=20,
            ),
        ),
    ]
