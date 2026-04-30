from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0029_vendorprofile_whatsapp_clicks'),
    ]

    operations = [
        migrations.AddField(
            model_name='vendorprofile',
            name='whatsapp_order_count',
            field=models.IntegerField(default=0),
        ),
    ]
