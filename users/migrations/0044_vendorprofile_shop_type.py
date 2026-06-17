from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0043_clear_rejected_subscription_dates'),
    ]

    operations = [
        migrations.AddField(
            model_name='vendorprofile',
            name='shop_type',
            field=models.CharField(
                choices=[('RETAIL', 'Retail'), ('WHOLESALE', 'Wholesale')],
                default='RETAIL',
                max_length=20,
            ),
        ),
    ]
