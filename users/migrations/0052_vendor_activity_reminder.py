from django.db import migrations, models


class Migration(migrations.Migration):
    """VendorProfile.activity_reminder_sent_at — last "we haven't seen you on
    your dashboard" email sent from the admin Seller Activity page, so a shop
    isn't nudged more than once a week."""

    dependencies = [
        ('users', '0051_last_seen_and_price_reminders'),
    ]

    operations = [
        migrations.AddField(
            model_name='vendorprofile',
            name='activity_reminder_sent_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
