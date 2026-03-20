from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0017_user_agent_contract_fields'),
    ]

    operations = [
        migrations.AlterField(
            model_name='vendorsubscription',
            name='package',
            field=models.CharField(
                choices=[
                    ('BASIC',      'VIP Basic - 3,000 RWF/month'),
                    ('STANDARD',   'VIP Standard - 5,000 RWF/month'),
                    ('PREMIUM',    'VIP Premium - 10,000 RWF/month'),
                    ('FREE_TRIAL', 'Free Trial - 0 RWF'),
                ],
                default='STANDARD',
                max_length=20,
            ),
        ),
    ]
