from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0010_vendorprofile_phone_number'),
    ]

    operations = [
        migrations.AddField(
            model_name='vendorprofile',
            name='created_at',
            field=models.DateTimeField(auto_now_add=True, null=True),
        ),
    ]
