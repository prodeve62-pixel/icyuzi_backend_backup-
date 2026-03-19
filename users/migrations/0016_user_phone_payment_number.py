from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0015_agent_role_onboarded_by'),
    ]

    operations = [
        # Widen existing phone_number from max_length=15 to 20
        migrations.AlterField(
            model_name='user',
            name='phone_number',
            field=models.CharField(blank=True, max_length=20, null=True),
        ),
        # Add new payment_number field
        migrations.AddField(
            model_name='user',
            name='payment_number',
            field=models.CharField(
                blank=True,
                help_text='MTN MoMo or Airtel Money number for commission payouts',
                max_length=20,
                null=True,
            ),
        ),
    ]
