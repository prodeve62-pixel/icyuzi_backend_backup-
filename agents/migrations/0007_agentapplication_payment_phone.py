from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('agents', '0006_agent_application_and_referral'),
    ]

    operations = [
        migrations.AddField(
            model_name='agentapplication',
            name='payment_phone',
            field=models.CharField(blank=True, default='', max_length=20),
        ),
        migrations.AlterField(
            model_name='agentapplication',
            name='payment_transaction_id',
            field=models.CharField(blank=True, default='', max_length=100),
        ),
    ]
