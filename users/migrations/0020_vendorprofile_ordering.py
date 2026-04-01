from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0019_vendorprofile_visibility_index'),
    ]

    operations = [
        migrations.AlterModelOptions(
            name='vendorprofile',
            options={'ordering': ['-id']},
        ),
    ]
