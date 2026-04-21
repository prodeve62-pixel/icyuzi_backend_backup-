from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0020_vendorprofile_ordering'),
    ]

    operations = [
        migrations.AddField(
            model_name='vendorsubscription',
            name='months',
            field=models.PositiveSmallIntegerField(default=1),
        ),
        migrations.AddField(
            model_name='vendorsubscription',
            name='discount_percent',
            field=models.DecimalField(decimal_places=2, default=0, max_digits=5),
        ),
    ]
