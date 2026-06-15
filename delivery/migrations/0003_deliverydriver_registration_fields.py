from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('delivery', '0002_deliverydriver_is_online_is_available'),
    ]

    operations = [
        migrations.AddField(
            model_name='deliverydriver',
            name='address',
            field=models.TextField(blank=True, default=''),
        ),
        migrations.AddField(
            model_name='deliverydriver',
            name='national_id_image',
            field=models.ImageField(blank=True, null=True, upload_to='drivers/id/'),
        ),
        migrations.AddField(
            model_name='deliverydriver',
            name='vehicle_paper',
            field=models.FileField(blank=True, null=True, upload_to='drivers/papers/'),
        ),
        migrations.AddField(
            model_name='deliverydriver',
            name='is_approved',
            field=models.BooleanField(default=False),
        ),
    ]
