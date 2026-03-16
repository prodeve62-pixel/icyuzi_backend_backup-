from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0013_user_role_add_staff_choices'),
    ]

    operations = [
        # max_length must grow from 10 → 15 to fit 'CATALOG_MANAGER' (15 chars).
        # This runs ALTER TABLE users_user MODIFY role VARCHAR(15) ... on MySQL.
        migrations.AlterField(
            model_name='user',
            name='role',
            field=models.CharField(
                choices=[
                    ('CUSTOMER',        'Customer'),
                    ('VENDOR',          'Vendor'),
                    ('ADMIN',           'Admin'),
                    ('MODERATOR',       'Moderator'),
                    ('SUPPORT',         'Support'),
                    ('FINANCE',         'Finance'),
                    ('CATALOG_MANAGER', 'Catalog Manager'),
                ],
                default='CUSTOMER',
                max_length=15,
            ),
        ),
    ]
