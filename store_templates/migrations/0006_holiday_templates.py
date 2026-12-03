"""Register two seasonal templates: christmas-market and new-year-gala.

Same idempotent seed as 0002-0004: missing templates are created, admin
is_active / is_default / is_premium choices are never overwritten.
"""

from django.db import migrations

from store_templates.catalog import seed_store_templates

NEW_SLUGS = ['christmas-market', 'new-year-gala']


def seed(apps, schema_editor):
    seed_store_templates(apps.get_model('store_templates', 'StoreTemplate'))


def unseed(apps, schema_editor):
    StoreTemplate = apps.get_model('store_templates', 'StoreTemplate')
    ShopTemplateAssignment = apps.get_model('store_templates', 'ShopTemplateAssignment')
    ShopTemplateAssignment.objects.filter(template__slug__in=NEW_SLUGS).delete()
    StoreTemplate.objects.filter(slug__in=NEW_SLUGS).delete()


class Migration(migrations.Migration):

    dependencies = [('store_templates', '0005_storetemplate_is_premium')]

    operations = [migrations.RunPython(seed, unseed)]
