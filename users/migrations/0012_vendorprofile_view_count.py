from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0011_vendorprofile_handle'),
    ]

    operations = [
        migrations.AddField(
            model_name='vendorprofile',
            name='view_count',
            field=models.PositiveIntegerField(default=0),
        ),
    ]
