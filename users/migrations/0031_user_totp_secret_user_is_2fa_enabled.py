from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0030_vendorprofile_whatsapp_order_count'),
    ]

    operations = [
        migrations.AddField(
            model_name='user',
            name='totp_secret',
            field=models.CharField(blank=True, max_length=32, null=True),
        ),
        migrations.AddField(
            model_name='user',
            name='is_2fa_enabled',
            field=models.BooleanField(default=False),
        ),
    ]
