"""
Phase 2 of the AI assistant — hybrid search infrastructure.

Adds:
  * Product.embedding (nullable JSONField) — Gemini text-embedding-004 vectors,
    backfilled by `manage.py embed_products`.
  * Product.embedding_updated_at — re-embed bookkeeping.
  * MySQL FULLTEXT indexes on (name_en, description_en) and
    (name_rw, description_rw) for the FTS-first half of hybrid search.

The FULLTEXT operations are wrapped in `RunSQL` and apply ONLY when the
active database is MySQL/MariaDB. Local SQLite dev is supported via a
no-op fallback so `manage.py migrate` doesn't error out.
"""
from django.db import migrations, models


def _create_fulltext_indexes(apps, schema_editor):
    if schema_editor.connection.vendor != 'mysql':
        return
    with schema_editor.connection.cursor() as cur:
        cur.execute(
            "ALTER TABLE products_product "
            "ADD FULLTEXT INDEX product_ft_en (name_en, description_en)"
        )
        cur.execute(
            "ALTER TABLE products_product "
            "ADD FULLTEXT INDEX product_ft_rw (name_rw, description_rw)"
        )


def _drop_fulltext_indexes(apps, schema_editor):
    if schema_editor.connection.vendor != 'mysql':
        return
    with schema_editor.connection.cursor() as cur:
        cur.execute("ALTER TABLE products_product DROP INDEX product_ft_en")
        cur.execute("ALTER TABLE products_product DROP INDEX product_ft_rw")


class Migration(migrations.Migration):

    dependencies = [
        ('products', '0009_product_original_price'),
    ]

    operations = [
        migrations.AddField(
            model_name='product',
            name='embedding',
            field=models.JSONField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='product',
            name='embedding_updated_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.RunPython(
            _create_fulltext_indexes,
            reverse_code=_drop_fulltext_indexes,
        ),
    ]
