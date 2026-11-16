from django.db import migrations, models
from django.db.models import F


def backfill(apps, schema_editor):
    # Best signal available for products that predate the field: the last
    # time the row was saved. One UPDATE, no per-row loop.
    Product = apps.get_model('products', 'Product')
    Product.objects.filter(price_confirmed_at__isnull=True).update(price_confirmed_at=F('updated_at'))


class Migration(migrations.Migration):
    """When each product's price was last set or confirmed by its shop
    (products/price_freshness.py)."""

    dependencies = [
        ('products', '0015_vendorreview'),
    ]

    operations = [
        migrations.AddField(
            model_name='product',
            name='price_confirmed_at',
            field=models.DateTimeField(blank=True, db_index=True, null=True),
        ),
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
