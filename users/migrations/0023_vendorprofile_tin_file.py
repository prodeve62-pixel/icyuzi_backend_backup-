from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0022_vendorprofile_kinyarwanda_fields'),
    ]

    operations = [
        migrations.AddField(
            model_name='vendorprofile',
            name='tin_file',
            field=models.FileField(blank=True, null=True, upload_to='vendors/tin/'),
        ),
    ]
