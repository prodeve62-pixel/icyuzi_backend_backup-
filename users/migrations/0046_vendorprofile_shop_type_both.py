from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0045_vendorprofile_latitude_longitude'),
    ]

    operations = [
        migrations.AlterField(
            model_name='vendorprofile',
            name='shop_type',
            field=models.CharField(
                choices=[
                    ('RETAIL', 'Retail'),
                    ('WHOLESALE', 'Wholesale'),
                    ('BOTH', 'Retail & Wholesale'),
                ],
                default='RETAIL',
                max_length=20,
            ),
        ),
    ]
