from django.db import migrations, models


class Migration(migrations.Migration):
    """Add vendor-level public-facing stats: years of experience and typical
    response time. Surfaced on product/service detail pages (stats strip and
    'Responds in N mins' pill)."""

    dependencies = [
        ('users', '0034_grandfather_email_verified'),
    ]

    operations = [
        migrations.AddField(
            model_name='vendorprofile',
            name='experience_years',
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='vendorprofile',
            name='response_time_minutes',
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
    ]
