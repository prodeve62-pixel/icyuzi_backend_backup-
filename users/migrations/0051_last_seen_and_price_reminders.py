from django.db import migrations, models


class Migration(migrations.Migration):
    """User.last_seen_at — last signed-in API request (dashboard visits).
    VendorProfile.price_reminder_sent_at — last "are your prices still
    right?" email, so a shop isn't reminded too often."""

    dependencies = [
        ('users', '0050_vendor_accepts_pay_on_delivery'),
    ]

    operations = [
        migrations.AddField(
            model_name='user',
            name='last_seen_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='vendorprofile',
            name='price_reminder_sent_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
