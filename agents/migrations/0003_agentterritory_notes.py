from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('agents', '0002_agent_commission'),
    ]

    operations = [
        migrations.AddField(
            model_name='agentterritory',
            name='notes',
            field=models.TextField(blank=True, default=''),
        ),
    ]
