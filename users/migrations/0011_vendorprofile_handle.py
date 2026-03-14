from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0010_vendorprofile_phone_number'),
    ]

    operations = [
        migrations.AddField(
            model_name='vendorprofile',
            name='handle',
            field=models.CharField(blank=True, max_length=50, null=True, unique=True),
        ),
    ]
