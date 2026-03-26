from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('app_settings', '0001_initial'),
    ]

    operations = [
        migrations.AlterField(
            model_name='platformsettings',
            name='android_apk_url',
            field=models.URLField(
                blank=True,
                null=True,
                default=None,
                help_text='Google Drive (or other) link to the latest Android APK.',
            ),
        ),
        migrations.AlterField(
            model_name='platformsettings',
            name='app_version',
            field=models.CharField(
                max_length=50,
                blank=True,
                null=True,
                default=None,
                help_text='Human-readable version string, e.g. "1.0.3".',
            ),
        ),
    ]
