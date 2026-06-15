from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0041_retire_basic_tier'),
    ]

    operations = [
        migrations.AddField(
            model_name='vendorprofile',
            name='is_featured',
            field=models.BooleanField(default=False),
        ),
    ]
