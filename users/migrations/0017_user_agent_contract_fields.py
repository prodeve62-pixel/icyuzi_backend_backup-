from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0016_user_phone_payment_number'),
    ]

    operations = [
        migrations.AddField(
            model_name='user',
            name='national_id',
            field=models.CharField(blank=True, max_length=20, null=True),
        ),
        migrations.AddField(
            model_name='user',
            name='address',
            field=models.CharField(blank=True, max_length=255, null=True),
        ),
        migrations.AddField(
            model_name='user',
            name='contract_signed_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='user',
            name='signature_data',
            field=models.TextField(blank=True, help_text='Base64-encoded digital signature image', null=True),
        ),
    ]
