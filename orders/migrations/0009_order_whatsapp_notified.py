from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('orders', '0008_order_processing_statushistory'),
    ]

    operations = [
        migrations.AddField(
            model_name='order',
            name='whatsapp_notified',
            field=models.BooleanField(default=False),
        ),
    ]
