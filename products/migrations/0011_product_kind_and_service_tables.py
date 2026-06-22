from django.db import migrations, models, connection
import django.db.models.deletion


def _set_innodb_lock_timeout(apps, schema_editor):
    # MySQL/MariaDB only — SQLite ignores this entirely.
    if connection.vendor == 'mysql':
        schema_editor.execute("SET SESSION innodb_lock_wait_timeout = 5")


def _add_column_if_missing(schema_editor, table, column, col_ddl):
    """Add a column only if it doesn't already exist.

    MySQL: queries information_schema; uses ALGORITHM=COPY to satisfy the
    restriction that ADD COLUMN on a table with a FULLTEXT index cannot use
    INSTANT/INPLACE.

    SQLite: uses PRAGMA table_info() for the existence check; the plain
    ALTER TABLE … ADD COLUMN form (no ALGORITHM hint) is used instead.
    """
    vendor = schema_editor.connection.vendor
    with schema_editor.connection.cursor() as cur:
        if vendor == 'mysql':
            cur.execute(
                "SELECT 1 FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() "
                "  AND TABLE_NAME = %s AND COLUMN_NAME = %s",
                [table, column],
            )
            exists = cur.fetchone() is not None
        else:
            # SQLite: PRAGMA table_info returns one row per column
            cur.execute("PRAGMA table_info(%s)" % table)
            exists = any(row[1] == column for row in cur.fetchall())

    if not exists:
        if vendor == 'mysql':
            schema_editor.execute(
                "ALTER TABLE `%s` ADD COLUMN `%s` %s, ALGORITHM=COPY"
                % (table, column, col_ddl)
            )
        else:
            # SQLite plain ADD COLUMN (no algorithm hint, double-quote identifiers)
            schema_editor.execute(
                'ALTER TABLE "%s" ADD COLUMN "%s" %s'
                % (table, column, col_ddl)
            )


def forwards_add_product_columns(apps, schema_editor):
    t = 'products_product'
    _add_column_if_missing(schema_editor, t, 'kind',
                           "VARCHAR(10) NOT NULL DEFAULT 'PHYSICAL'")
    _add_column_if_missing(schema_editor, t, 'service_delivery_days',
                           'INT UNSIGNED NULL')
    _add_column_if_missing(schema_editor, t, 'service_revisions',
                           'INT UNSIGNED NULL')
    _add_column_if_missing(schema_editor, t, 'service_location',
                           "VARCHAR(120) NOT NULL DEFAULT ''")
    # MySQL forbids server-side DEFAULT values on TEXT/BLOB/JSON/GEOMETRY
    # columns, so about_en/about_rw are added NULL. The Django model's
    # `default=''` still kicks in for new rows created through the ORM;
    # legacy rows simply get NULL (read as None) until backfilled.
    _add_column_if_missing(schema_editor, t, 'about_en',
                           "LONGTEXT NULL")
    _add_column_if_missing(schema_editor, t, 'about_rw',
                           "LONGTEXT NULL")


class Migration(migrations.Migration):
    """
    Replace the metadata JSONField with explicit columns + related tables.

    ADD COLUMN operations use ALGORITHM=COPY. INSTANT/INPLACE would be faster
    on a plain table, but MySQL rejects both when the target table has any
    FULLTEXT index — and products_product picked one up in migration 0010
    (the embedding/fulltext addition). COPY rebuilds the table once per
    column added; on the typical few-hundred-row products table this still
    completes in a few seconds total. Existence is checked via
    information_schema since MySQL has no ADD COLUMN IF NOT EXISTS syntax.

    The `kind` index (db_index=True on the model) is deferred. Create it
    manually after deployment — CREATE INDEX is allowed INPLACE even when
    FULLTEXT indexes exist on the table:

        CREATE INDEX products_product_kind_e07a73_idx
        ON products_product (kind) ALGORITHM=INPLACE, LOCK=NONE;
    """

    atomic = False  # MySQL DDL auto-commits; transactions don't help here

    dependencies = [
        ('products', '0010_product_embedding_and_fulltext'),
    ]

    operations = [
        # Fail fast if something else holds a metadata lock.
        migrations.RunPython(
            _set_innodb_lock_timeout,
            migrations.RunPython.noop,
        ),

        # SeparateDatabaseAndState: the Python function handles the actual DDL
        # (with the information_schema existence check); the state_operations
        # list tells Django what the schema looks like afterwards.
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunPython(
                    forwards_add_product_columns,
                    migrations.RunPython.noop,
                ),
            ],
            state_operations=[
                migrations.AddField(
                    model_name='product',
                    name='kind',
                    field=models.CharField(
                        choices=[('PHYSICAL', 'Physical Product'), ('SERVICE', 'Service')],
                        default='PHYSICAL', max_length=10,
                    ),
                ),
                migrations.AddField(
                    model_name='product',
                    name='service_delivery_days',
                    field=models.PositiveIntegerField(blank=True, null=True),
                ),
                migrations.AddField(
                    model_name='product',
                    name='service_revisions',
                    field=models.PositiveIntegerField(blank=True, null=True),
                ),
                migrations.AddField(
                    model_name='product',
                    name='service_location',
                    field=models.CharField(blank=True, default='', max_length=120),
                ),
                migrations.AddField(
                    model_name='product',
                    name='about_en',
                    field=models.TextField(blank=True, default=''),
                ),
                migrations.AddField(
                    model_name='product',
                    name='about_rw',
                    field=models.TextField(blank=True, default=''),
                ),
            ],
        ),

        # New related tables — CREATE TABLE is always fast.
        migrations.CreateModel(
            name='ProductSpec',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('label', models.CharField(max_length=60)),
                ('value', models.CharField(max_length=120)),
                ('order', models.PositiveSmallIntegerField(default=0)),
                ('product', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='specs',
                    to='products.product',
                )),
            ],
            options={'ordering': ['order', 'id']},
        ),
        migrations.CreateModel(
            name='ProductHighlight',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('text', models.CharField(max_length=80)),
                ('order', models.PositiveSmallIntegerField(default=0)),
                ('product', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='highlights',
                    to='products.product',
                )),
            ],
            options={'ordering': ['order', 'id']},
        ),
        migrations.CreateModel(
            name='ProductLanguage',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=50)),
                ('order', models.PositiveSmallIntegerField(default=0)),
                ('product', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='languages',
                    to='products.product',
                )),
            ],
            options={'ordering': ['order', 'id']},
        ),
        migrations.CreateModel(
            name='ServicePackage',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=20)),
                ('price', models.PositiveIntegerField()),
                ('delivery_days', models.PositiveIntegerField(blank=True, null=True)),
                ('revisions', models.PositiveIntegerField(blank=True, null=True)),
                ('order', models.PositiveSmallIntegerField(default=0)),
                ('product', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='packages',
                    to='products.product',
                )),
            ],
            options={'ordering': ['order', 'id']},
        ),
        migrations.CreateModel(
            name='ServicePackageFeature',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('text', models.CharField(max_length=80)),
                ('order', models.PositiveSmallIntegerField(default=0)),
                ('package', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='features',
                    to='products.servicepackage',
                )),
            ],
            options={'ordering': ['order', 'id']},
        ),
        migrations.CreateModel(
            name='ServiceFaq',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('q_en', models.CharField(blank=True, default='', max_length=200)),
                ('a_en', models.TextField(blank=True, default='')),
                ('q_rw', models.CharField(blank=True, default='', max_length=200)),
                ('a_rw', models.TextField(blank=True, default='')),
                ('order', models.PositiveSmallIntegerField(default=0)),
                ('product', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='faqs',
                    to='products.product',
                )),
            ],
            options={'ordering': ['order', 'id']},
        ),
        migrations.CreateModel(
            name='ServicePortfolioItem',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('image_url', models.URLField(max_length=500)),
                ('title', models.CharField(blank=True, default='', max_length=120)),
                ('subtitle', models.CharField(blank=True, default='', max_length=200)),
                ('order', models.PositiveSmallIntegerField(default=0)),
                ('product', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='portfolio',
                    to='products.product',
                )),
            ],
            options={'ordering': ['order', 'id']},
        ),
    ]
