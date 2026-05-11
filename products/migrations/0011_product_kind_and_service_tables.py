from django.db import migrations, models
import django.db.models.deletion


def _add_column_instant(schema_editor, table, column, col_ddl):
    """Add a column with ALGORITHM=INSTANT, skip silently if it already exists.

    MySQL has no ADD COLUMN IF NOT EXISTS (that's MariaDB-only). We check
    information_schema instead, which is fast and reliable.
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
                "ALTER TABLE `%s` ADD COLUMN `%s` %s, ALGORITHM=INSTANT"
                % (table, column, col_ddl)
            )


def forwards_add_product_columns(apps, schema_editor):
    t = 'products_product'
    _add_column_instant(schema_editor, t, 'kind',
                        "VARCHAR(10) NOT NULL DEFAULT 'PHYSICAL'")
    _add_column_instant(schema_editor, t, 'service_delivery_days',
                        'INT UNSIGNED NULL')
    _add_column_instant(schema_editor, t, 'service_revisions',
                        'INT UNSIGNED NULL')
    _add_column_instant(schema_editor, t, 'service_location',
                        "VARCHAR(120) NOT NULL DEFAULT ''")
    _add_column_instant(schema_editor, t, 'about_en',
                        "LONGTEXT NOT NULL DEFAULT ''")
    _add_column_instant(schema_editor, t, 'about_rw',
                        "LONGTEXT NOT NULL DEFAULT ''")


class Migration(migrations.Migration):
    """
    Replace the metadata JSONField with explicit columns + related tables.

    ADD COLUMN operations use ALGORITHM=INSTANT (MySQL 8.0.12+) so that only
    the data dictionary is updated (<1 s, no table rebuild, no exclusive
    metadata lock). Existence is checked via information_schema because MySQL
    has no ADD COLUMN IF NOT EXISTS syntax.

    The `kind` index (db_index=True on the model) is deferred. Create it
    manually after deployment:

        CREATE INDEX products_product_kind_e07a73_idx
        ON products_product (kind) ALGORITHM=INPLACE, LOCK=NONE;
    """

    atomic = False  # MySQL DDL auto-commits; transactions don't help here

    dependencies = [
        ('products', '0010_product_embedding_and_fulltext'),
    ]

    operations = [
        # Fail fast if something else holds a metadata lock.
        migrations.RunSQL(
            "SET SESSION innodb_lock_wait_timeout = 5",
            migrations.RunSQL.noop,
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
