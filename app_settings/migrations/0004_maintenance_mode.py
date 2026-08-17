import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("app_settings", "0003_alter_platformsettings_id"),
    ]

    operations = [
        migrations.AddField(
            model_name="platformsettings",
            name="maintenance_mode",
            field=models.BooleanField(
                default=False,
                help_text="When on, visitors see the /maintenance notice instead of the site.",
            ),
        ),
        migrations.AddField(
            model_name="platformsettings",
            name="maintenance_started_at",
            field=models.DateTimeField(
                blank=True,
                default=None,
                help_text="When maintenance mode was last switched on.",
                null=True,
            ),
        ),
        migrations.AddField(
            model_name="platformsettings",
            name="maintenance_updated_by",
            field=models.ForeignKey(
                blank=True,
                default=None,
                help_text="Last admin who flipped the maintenance switch.",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
    ]
