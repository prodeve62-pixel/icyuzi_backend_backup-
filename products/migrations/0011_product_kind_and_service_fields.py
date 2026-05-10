"""
Phase 1 of the Products vs Services split — MySQL-safe rewrite.

The first attempt of this migration crashed in production with MySQL
error 1114 ("The table '#sql-...' is full") because Django's default
ALTER strategy on MySQL is ALGORITHM=COPY — which writes the entire
products_product table (including the wide 768-dim JSON `embedding`
column) into a temporary table that exhausted Railway's tmp tablespace.

This rewrite forces ALGORITHM=INSTANT for the column adds (metadata-only
on MySQL 8.0.12+, zero temp space, milliseconds per statement) and
ALGORITHM=INPLACE, LOCK=NONE for the index. If a partially-applied
earlier attempt already created some columns/the index, those are
detected via INFORMATION_SCHEMA and skipped — the migration is safe to
re-run.

SQLite (local dev) goes through the standard schema editor; temp space
is not a concern there.
"""
from django.db import migrations, models


# (column_name, mysql_column_definition) — order preserved.
_MYSQL_COLUMNS = [
    ('kind',             "VARCHAR(16) NOT NULL DEFAULT 'PHYSICAL'"),
    ('delivery_days',    "INT UNSIGNED NULL"),
    ('revisions',        "INT UNSIGNED NULL"),
    ('requires_quote',   "TINYINT(1) NOT NULL DEFAULT 0"),
    ('packages',         "JSON NULL"),
    ('faqs',             "JSON NULL"),
    ('service_features', "JSON NULL"),
    ('portfolio_media',  "JSON NULL"),
]
_INDEX_NAME = 'product_kind_active_idx'
_TABLE = 'products_product'


def _existing_columns_mysql(cur):
    cur.execute(
        """
        SELECT COLUMN_NAME
        FROM INFORMATION_SCHEMA.COLUMNS
        WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s
        """,
        [_TABLE],
    )
    return {row[0] for row in cur.fetchall()}


def _index_exists_mysql(cur, name):
    cur.execute(
        """
        SELECT 1 FROM INFORMATION_SCHEMA.STATISTICS
        WHERE TABLE_SCHEMA = DATABASE()
          AND TABLE_NAME   = %s
          AND INDEX_NAME   = %s
        LIMIT 1
        """,
        [_TABLE, name],
    )
    return cur.fetchone() is not None


def _add_column_with_fallback(cur, col, type_):
    """
    Try ALGORITHM=INSTANT first (MySQL 8.0.12+). If the server doesn't
    support INSTANT for this particular operation, fall back to INPLACE.
    Both avoid the COPY temp-table that triggered ER_RECORD_FILE_FULL.
    """
    base = f"ALTER TABLE {_TABLE} ADD COLUMN {col} {type_}"
    for algo in ('INSTANT', 'INPLACE'):
        try:
            cur.execute(f"{base}, ALGORITHM={algo}, LOCK=NONE")
            return
        except Exception:
            continue
    # Last resort — let MySQL choose. May be COPY but at this point we've
    # tried the cheap routes; surface any error to the migrate command.
    cur.execute(base)


def forwards(apps, schema_editor):
    conn = schema_editor.connection

    # ── MySQL path: raw SQL with INSTANT, idempotent. ─────────────────
    if conn.vendor == 'mysql':
        with conn.cursor() as cur:
            existing = _existing_columns_mysql(cur)
            for col, type_ in _MYSQL_COLUMNS:
                if col in existing:
                    continue
                _add_column_with_fallback(cur, col, type_)

            if not _index_exists_mysql(cur, _INDEX_NAME):
                try:
                    cur.execute(
                        f"ALTER TABLE {_TABLE} "
                        f"ADD INDEX {_INDEX_NAME} (kind, is_active), "
                        f"ALGORITHM=INPLACE, LOCK=NONE"
                    )
                except Exception:
                    cur.execute(
                        f"ALTER TABLE {_TABLE} "
                        f"ADD INDEX {_INDEX_NAME} (kind, is_active)"
                    )
        return

    # ── SQLite / other backends: standard schema editor. ──────────────
    Product = apps.get_model('products', 'Product')

    def _named(name, field):
        field.set_attributes_from_name(name)
        return field

    fields = [
        _named('kind', models.CharField(
            max_length=16,
            choices=[('PHYSICAL', 'Physical Product'), ('SERVICE', 'Service')],
            default='PHYSICAL',
        )),
        _named('delivery_days',    models.PositiveIntegerField(null=True, blank=True)),
        _named('revisions',        models.PositiveIntegerField(null=True, blank=True)),
        _named('requires_quote',   models.BooleanField(default=False)),
        _named('packages',         models.JSONField(null=True, blank=True)),
        _named('faqs',             models.JSONField(null=True, blank=True)),
        _named('service_features', models.JSONField(null=True, blank=True)),
        _named('portfolio_media',  models.JSONField(null=True, blank=True)),
    ]
    existing_names = {
        f.name for f in Product._meta.get_fields() if hasattr(f, 'name')
    }
    for field in fields:
        if field.name in existing_names:
            continue
        schema_editor.add_field(Product, field)

    schema_editor.add_index(
        Product,
        models.Index(fields=['kind', 'is_active'], name=_INDEX_NAME),
    )


def backwards(apps, schema_editor):
    conn = schema_editor.connection
    if conn.vendor == 'mysql':
        with conn.cursor() as cur:
            if _index_exists_mysql(cur, _INDEX_NAME):
                cur.execute(f"ALTER TABLE {_TABLE} DROP INDEX {_INDEX_NAME}")
            existing = _existing_columns_mysql(cur)
            for col, _ in reversed(_MYSQL_COLUMNS):
                if col not in existing:
                    continue
                try:
                    cur.execute(
                        f"ALTER TABLE {_TABLE} DROP COLUMN {col}, "
                        f"ALGORITHM=INSTANT, LOCK=NONE"
                    )
                except Exception:
                    cur.execute(f"ALTER TABLE {_TABLE} DROP COLUMN {col}")
        return

    Product = apps.get_model('products', 'Product')
    try:
        schema_editor.remove_index(
            Product,
            models.Index(fields=['kind', 'is_active'], name=_INDEX_NAME),
        )
    except Exception:
        pass
    for col, _ in reversed(_MYSQL_COLUMNS):
        try:
            schema_editor.remove_field(Product, Product._meta.get_field(col))
        except Exception:
            pass


class Migration(migrations.Migration):

    dependencies = [
        ('products', '0010_product_embedding_and_fulltext'),
    ]

    # SeparateDatabaseAndState: the database side runs our MySQL-safe SQL;
    # the state side keeps Django's model history in sync so subsequent
    # migrations and `manage.py makemigrations` see the new fields.
    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunPython(forwards, backwards),
            ],
            state_operations=[
                migrations.AddField(
                    model_name='product',
                    name='kind',
                    field=models.CharField(
                        choices=[
                            ('PHYSICAL', 'Physical Product'),
                            ('SERVICE',  'Service'),
                        ],
                        default='PHYSICAL',
                        max_length=16,
                    ),
                ),
                migrations.AddField(
                    model_name='product',
                    name='delivery_days',
                    field=models.PositiveIntegerField(blank=True, null=True),
                ),
                migrations.AddField(
                    model_name='product',
                    name='revisions',
                    field=models.PositiveIntegerField(blank=True, null=True),
                ),
                migrations.AddField(
                    model_name='product',
                    name='requires_quote',
                    field=models.BooleanField(default=False),
                ),
                migrations.AddField(
                    model_name='product',
                    name='packages',
                    field=models.JSONField(blank=True, null=True),
                ),
                migrations.AddField(
                    model_name='product',
                    name='faqs',
                    field=models.JSONField(blank=True, null=True),
                ),
                migrations.AddField(
                    model_name='product',
                    name='service_features',
                    field=models.JSONField(blank=True, null=True),
                ),
                migrations.AddField(
                    model_name='product',
                    name='portfolio_media',
                    field=models.JSONField(blank=True, null=True),
                ),
                migrations.AddIndex(
                    model_name='product',
                    index=models.Index(
                        fields=['kind', 'is_active'],
                        name=_INDEX_NAME,
                    ),
                ),
            ],
        ),
    ]
