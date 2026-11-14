from django.db import migrations, models


class Migration(migrations.Migration):
    """Cash on delivery on the shop website is opt-in. Every existing shop
    starts with it off; MoMo stays available everywhere."""

    dependencies = [
        ("users", "0049_promotion_perks"),
    ]

    operations = [
        migrations.AddField(
            model_name="vendorprofile",
            name="accepts_pay_on_delivery",
            field=models.BooleanField(
                default=False,
                help_text='Offer "Pay on delivery" at checkout on the shop website.',
            ),
        ),
    ]
