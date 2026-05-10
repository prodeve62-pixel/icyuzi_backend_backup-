"""
Phase 1 of the Products vs Services split.

Adds a `kind` discriminator (defaults to 'PHYSICAL' so the ~800 existing
rows keep their current behaviour) plus six service-only fields that stay
NULL on physical products. No data migration needed — every new column is
either nullable or has a safe default.

Also adds an index on (kind, is_active) for the upcoming `?kind=SERVICE`
filter on listing pages.
"""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('products', '0010_product_embedding_and_fulltext'),
    ]

    operations = [
        migrations.AddField(
            model_name='product',
            name='kind',
            field=models.CharField(
                max_length=16,
                choices=[('PHYSICAL', 'Physical Product'), ('SERVICE', 'Service')],
                default='PHYSICAL',
            ),
        ),
        migrations.AddField(
            model_name='product',
            name='delivery_days',
            field=models.PositiveIntegerField(null=True, blank=True),
        ),
        migrations.AddField(
            model_name='product',
            name='revisions',
            field=models.PositiveIntegerField(null=True, blank=True),
        ),
        migrations.AddField(
            model_name='product',
            name='requires_quote',
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name='product',
            name='packages',
            field=models.JSONField(null=True, blank=True),
        ),
        migrations.AddField(
            model_name='product',
            name='faqs',
            field=models.JSONField(null=True, blank=True),
        ),
        migrations.AddField(
            model_name='product',
            name='service_features',
            field=models.JSONField(null=True, blank=True),
        ),
        migrations.AddField(
            model_name='product',
            name='portfolio_media',
            field=models.JSONField(null=True, blank=True),
        ),
        migrations.AddIndex(
            model_name='product',
            index=models.Index(fields=['kind', 'is_active'], name='product_kind_active_idx'),
        ),
    ]
