from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0018_vendorsubscription_free_trial_package'),
    ]

    operations = [
        migrations.AddIndex(
            model_name='vendorprofile',
            index=models.Index(
                fields=['is_approved', 'subscription_expiry'],
                name='vendor_visibility_idx',
            ),
        ),
    ]
