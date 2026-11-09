"""Register six more website templates (restaurant-cafe, pharmacy-health,
tech-gadgets, beauty-glow, imigongo-artisan, street-bold).

Runs the same idempotent seed as 0002: missing templates are created and
existing ones keep an admin's is_active / is_default choices.
"""

from django.db import migrations

from store_templates.catalog import seed_store_templates

NEW_SLUGS = ['restaurant-cafe', 'pharmacy-health', 'tech-gadgets',
             'beauty-glow', 'imigongo-artisan', 'street-bold']


def seed(apps, schema_editor):
    seed_store_templates(apps.get_model('store_templates', 'StoreTemplate'))


def unseed(apps, schema_editor):
    StoreTemplate = apps.get_model('store_templates', 'StoreTemplate')
    ShopTemplateAssignment = apps.get_model('store_templates', 'ShopTemplateAssignment')
    ShopTemplateAssignment.objects.filter(template__slug__in=NEW_SLUGS).delete()
    StoreTemplate.objects.filter(slug__in=NEW_SLUGS).delete()


class Migration(migrations.Migration):

    dependencies = [('store_templates', '0002_seed_templates')]

    operations = [migrations.RunPython(seed, unseed)]
