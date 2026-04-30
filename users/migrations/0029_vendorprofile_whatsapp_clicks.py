from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0028_alter_user_role_alter_vendorprofile_vendor_tier'),
    ]

    operations = [
        migrations.AddField(
            model_name='vendorprofile',
            name='whatsapp_clicks',
            field=models.IntegerField(default=0),
        ),
    ]
