from django.db import migrations, models
import django.db.models.deletion


def _add_column_if_missing(schema_editor, table, column, col_ddl):
    """Add a column only if it doesn't already exist, MySQL-friendly.

    Uses ALGORITHM=COPY for the same reason as 0011 — the products_product
    table has a FULLTEXT index that disqualifies INSTANT/INPLACE for
    ADD COLUMN. See 0011 for the longer explanation.
    """
    with schema_editor.connection.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() "
            "  AND TABLE_NAME = %s AND COLUMN_NAME = %s",
            [table, column],
        )
        if cur.fetchone() is None:
            schema_editor.execute(
                "ALTER TABLE `%s` ADD COLUMN `%s` %s, ALGORITHM=COPY"
                % (table, column, col_ddl)
            )


def forwards_add_storefront_columns(apps, schema_editor):
    t = 'products_product'
    _add_column_if_missing(schema_editor, t, 'tagline_en',      "VARCHAR(160) NOT NULL DEFAULT ''")
    _add_column_if_missing(schema_editor, t, 'tagline_rw',      "VARCHAR(160) NOT NULL DEFAULT ''")
    _add_column_if_missing(schema_editor, t, 'video_url',       "VARCHAR(500) NOT NULL DEFAULT ''")
    _add_column_if_missing(schema_editor, t, 'service_type_en', "VARCHAR(60) NOT NULL DEFAULT ''")
    _add_column_if_missing(schema_editor, t, 'service_type_rw', "VARCHAR(60) NOT NULL DEFAULT ''")


class Migration(migrations.Migration):
    """
    Storefront polish fields. Same ALGORITHM=COPY + information_schema
    existence-check strategy as 0011 — INSTANT/INPLACE both rejected by
    MySQL because the products_product table has a FULLTEXT index.
    """

    atomic = False

    dependencies = [
        ('products', '0011_product_kind_and_service_tables'),
    ]

    operations = [
        migrations.RunSQL(
            "SET SESSION innodb_lock_wait_timeout = 5",
            migrations.RunSQL.noop,
        ),

        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunPython(
                    forwards_add_storefront_columns,
                    migrations.RunPython.noop,
                ),
            ],
            state_operations=[
                migrations.AddField(
                    model_name='product',
                    name='tagline_en',
                    field=models.CharField(blank=True, default='', max_length=160),
                ),
                migrations.AddField(
                    model_name='product',
                    name='tagline_rw',
                    field=models.CharField(blank=True, default='', max_length=160),
                ),
                migrations.AddField(
                    model_name='product',
                    name='video_url',
                    field=models.URLField(blank=True, default='', max_length=500),
                ),
                migrations.AddField(
                    model_name='product',
                    name='service_type_en',
                    field=models.CharField(blank=True, default='', max_length=60),
                ),
                migrations.AddField(
                    model_name='product',
                    name='service_type_rw',
                    field=models.CharField(blank=True, default='', max_length=60),
                ),
            ],
        ),

        migrations.CreateModel(
            name='ProductVariant',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('kind', models.CharField(choices=[('COLOR', 'Color'), ('STORAGE', 'Storage'), ('SIZE', 'Size')], max_length=10)),
                ('label', models.CharField(max_length=40)),
                ('value', models.CharField(blank=True, default='', max_length=40)),
                ('order', models.PositiveSmallIntegerField(default=0)),
                ('product', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='variants',
                    to='products.product',
                )),
            ],
            options={'ordering': ['kind', 'order', 'id']},
        ),
    ]
