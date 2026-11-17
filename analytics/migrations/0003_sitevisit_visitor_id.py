from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('analytics', '0002_sitevisit'),
    ]

    operations = [
        migrations.AddField(
            model_name='sitevisit',
            name='visitor_id',
            field=models.CharField(blank=True, db_index=True, default='', max_length=64),
        ),
        migrations.AddField(
            model_name='sitevisit',
            name='host',
            field=models.CharField(blank=True, default='', max_length=100),
        ),
        migrations.AddField(
            model_name='sitevisit',
            name='path',
            field=models.CharField(blank=True, default='', max_length=255),
        ),
    ]
