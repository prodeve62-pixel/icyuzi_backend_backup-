"""Premium website designs.

Adds StoreTemplate.is_premium and marks six designs premium (VIP / Enterprise
plans only). Admins can change which designs are premium afterwards from
/dashboard/admin/store-designs. Shops already using one keep it.
"""

from django.db import migrations, models

PREMIUM_SLUGS = ['premium-brand', 'beauty-glow', 'imigongo-artisan',
                 'electro-showroom', 'hotel-stay', 'tour-safari']


def mark_premium(apps, schema_editor):
    StoreTemplate = apps.get_model('store_templates', 'StoreTemplate')
    # Never the default design: new shops start on it for free.
    StoreTemplate.objects.filter(slug__in=PREMIUM_SLUGS, is_default=False).update(is_premium=True)


class Migration(migrations.Migration):

    dependencies = [('store_templates', '0004_industry_templates')]

    operations = [
        migrations.AddField(
            model_name='storetemplate',
            name='is_premium',
            field=models.BooleanField(
                default=False,
                help_text='Premium designs need a VIP or Enterprise plan. Other designs need any '
                          'paid plan; the standard design is free for everyone.'),
        ),
        migrations.RunPython(mark_premium, migrations.RunPython.noop),
    ]
