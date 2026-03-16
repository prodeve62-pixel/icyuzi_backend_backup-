from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0012_vendorprofile_view_count'),
    ]

    operations = [
        migrations.AlterField(
            model_name='user',
            name='role',
            field=models.CharField(
                choices=[
                    ('CUSTOMER',  'Customer'),
                    ('VENDOR',    'Vendor'),
                    ('ADMIN',     'Admin'),
                    ('MODERATOR', 'Moderator'),
                    ('SUPPORT',   'Support'),
                    ('FINANCE',   'Finance'),
                ],
                default='CUSTOMER',
                max_length=10,
            ),
        ),
    ]
