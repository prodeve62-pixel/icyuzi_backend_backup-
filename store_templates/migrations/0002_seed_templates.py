"""Register the existing design plus the first five website templates.

Idempotent and reversible. Existing shops get no assignment row, so they keep
the existing design until they choose another.
"""

from django.db import migrations

from store_templates.catalog import TEMPLATES, seed_store_templates


def seed(apps, schema_editor):
    seed_store_templates(apps.get_model('store_templates', 'StoreTemplate'))


def unseed(apps, schema_editor):
    StoreTemplate = apps.get_model('store_templates', 'StoreTemplate')
    ShopTemplateAssignment = apps.get_model('store_templates', 'ShopTemplateAssignment')
    slugs = [row['slug'] for row in TEMPLATES]
    ShopTemplateAssignment.objects.filter(template__slug__in=slugs).delete()
    StoreTemplate.objects.filter(slug__in=slugs).delete()


class Migration(migrations.Migration):

    dependencies = [('store_templates', '0001_initial')]

    operations = [migrations.RunPython(seed, unseed)]
