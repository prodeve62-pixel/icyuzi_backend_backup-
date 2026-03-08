from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0009_vendorprofile_payment_name'),
    ]

    operations = [
        migrations.AddField(
            model_name='vendorprofile',
            name='phone_number',
            field=models.CharField(blank=True, max_length=15, null=True),
        ),
    ]
