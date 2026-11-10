"""Register eight industry templates (farm-fresh, electro-showroom,
service-pro, hotel-stay, tour-safari, auto-hardware, home-living, kids-play).

Same idempotent seed as 0002/0003: missing templates are created, admin
is_active / is_default choices are never overwritten.
"""

from django.db import migrations

from store_templates.catalog import seed_store_templates

NEW_SLUGS = ['farm-fresh', 'electro-showroom', 'service-pro', 'hotel-stay',
             'tour-safari', 'auto-hardware', 'home-living', 'kids-play']


def seed(apps, schema_editor):
    seed_store_templates(apps.get_model('store_templates', 'StoreTemplate'))


def unseed(apps, schema_editor):
    StoreTemplate = apps.get_model('store_templates', 'StoreTemplate')
    ShopTemplateAssignment = apps.get_model('store_templates', 'ShopTemplateAssignment')
    ShopTemplateAssignment.objects.filter(template__slug__in=NEW_SLUGS).delete()
    StoreTemplate.objects.filter(slug__in=NEW_SLUGS).delete()


class Migration(migrations.Migration):

    dependencies = [('store_templates', '0003_more_templates')]

    operations = [migrations.RunPython(seed, unseed)]
