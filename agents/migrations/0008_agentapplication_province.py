from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('agents', '0007_agentapplication_payment_phone'),
    ]

    operations = [
        migrations.AddField(
            model_name='agentapplication',
            name='province',
            field=models.CharField(blank=True, default='', max_length=100),
        ),
    ]
