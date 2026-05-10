"""
Single JSONField on Product — `metadata` — holds all structured
product/service data (specs, highlights, service packages, portfolio,
FAQs). Designed for an exceptionally tight production MySQL: the
forwards path tries ALGORITHM=INSTANT first (metadata-only on
MySQL 8.0.12+, sub-second, near-zero disk), then INPLACE, then the
default COPY as a last resort.

The earlier Phase-1 attempt with 8 new columns + an index failed twice
on Railway with disk-full errors. This single nullable JSON column is
the smallest possible footprint that still gives us a structured place
to put specs/packages/etc.

Idempotent — INFORMATION_SCHEMA tells us whether the column already
exists, so a retry after a partial failure is safe.

SQLite (local dev) goes through the standard schema editor path.
"""
from django.db import migrations, models


_TABLE = 'products_product'
_COLUMN = 'metadata'


def _column_exists_mysql(cur):
    cur.execute(
        """
        SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE()
          AND TABLE_NAME   = %s
          AND COLUMN_NAME  = %s
        LIMIT 1
        """,
        [_TABLE, _COLUMN],
    )
    return cur.fetchone() is not None


def forwards(apps, schema_editor):
    conn = schema_editor.connection

    if conn.vendor == 'mysql':
        with conn.cursor() as cur:
            if _column_exists_mysql(cur):
                return
            base = f"ALTER TABLE {_TABLE} ADD COLUMN {_COLUMN} JSON NULL"
            last_err = None
            for algo in ('INSTANT', 'INPLACE'):
                try:
                    cur.execute(f"{base}, ALGORITHM={algo}, LOCK=NONE")
                    return
                except Exception as e:
                    last_err = e
                    continue
            # Last resort — bare ALTER; whatever MySQL picks (may COPY).
            # If even this fails, the error surfaces and the deploy stops,
            # which is the correct behaviour: don't silently desync schema.
            cur.execute(base)
        return

    # SQLite / other backends: schema editor handles it natively.
    Product = apps.get_model('products', 'Product')
    field = models.JSONField(null=True, blank=True)
    field.set_attributes_from_name(_COLUMN)
    if not any(getattr(f, 'name', None) == _COLUMN for f in Product._meta.get_fields()):
        schema_editor.add_field(Product, field)


def backwards(apps, schema_editor):
    conn = schema_editor.connection
    if conn.vendor == 'mysql':
        with conn.cursor() as cur:
            if not _column_exists_mysql(cur):
                return
            try:
                cur.execute(
                    f"ALTER TABLE {_TABLE} DROP COLUMN {_COLUMN}, "
                    f"ALGORITHM=INSTANT, LOCK=NONE"
                )
            except Exception:
                cur.execute(f"ALTER TABLE {_TABLE} DROP COLUMN {_COLUMN}")
        return

    Product = apps.get_model('products', 'Product')
    try:
        schema_editor.remove_field(Product, Product._meta.get_field(_COLUMN))
    except Exception:
        pass


class Migration(migrations.Migration):

    dependencies = [
        ('products', '0010_product_embedding_and_fulltext'),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunPython(forwards, backwards),
            ],
            state_operations=[
                migrations.AddField(
                    model_name='product',
                    name='metadata',
                    field=models.JSONField(blank=True, null=True),
                ),
            ],
        ),
    ]
