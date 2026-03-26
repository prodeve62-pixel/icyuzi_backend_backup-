from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('orders', '0005_order_payment_phone_order_payment_reference_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='order',
            name='order_source',
            field=models.CharField(
                choices=[('WEBSITE', 'Website'), ('WHATSAPP', 'WhatsApp'), ('MANUAL', 'Manual')],
                default='WEBSITE',
                max_length=20,
            ),
        ),
    ]
