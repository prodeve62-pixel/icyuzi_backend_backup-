from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    """
    Replace the metadata JSONField with explicit columns + related tables.

    All AddField operations on products_product use ALGORITHM=INSTANT so that
    only the data dictionary is updated (<1 s, no table rebuild, no exclusive
    metadata lock needed). IF NOT EXISTS makes each ADD COLUMN idempotent in
    case a previous timed-out deploy partially committed the column.

    The `kind` index (db_index=True on the model) is intentionally deferred.
    Create it manually after deployment when there is no DDL pressure:

        CREATE INDEX products_product_kind_e07a73_idx
        ON products_product (kind) ALGORITHM=INPLACE, LOCK=NONE;
    """

    atomic = False  # MySQL DDL causes implicit commits; no point in a transaction

    dependencies = [
        ('products', '0010_product_embedding_and_fulltext'),
    ]

    operations = [
        # Fail fast on metadata-lock contention instead of blocking for minutes.
        migrations.RunSQL(
            "SET SESSION innodb_lock_wait_timeout = 5",
            migrations.RunSQL.noop,
        ),

        # All ADD COLUMN ops use ALGORITHM=INSTANT (MySQL 8.0.12+).
        # INSTANT touches only the data dictionary — completes in <1 s
        # regardless of table size, with no exclusive metadata lock.
        # IF NOT EXISTS makes each op safe to re-run after a partial failure.
        migrations.RunSQL(
            sql="ALTER TABLE `products_product` ADD COLUMN IF NOT EXISTS `kind` VARCHAR(10) NOT NULL DEFAULT 'PHYSICAL', ALGORITHM=INSTANT",
            reverse_sql="ALTER TABLE `products_product` DROP COLUMN IF EXISTS `kind`",
            state_operations=[
                migrations.AddField(
                    model_name='product',
                    name='kind',
                    field=models.CharField(
                        choices=[('PHYSICAL', 'Physical Product'), ('SERVICE', 'Service')],
                        default='PHYSICAL', max_length=10,
                    ),
                ),
            ],
        ),
        migrations.RunSQL(
            sql="ALTER TABLE `products_product` ADD COLUMN IF NOT EXISTS `service_delivery_days` INT UNSIGNED NULL, ALGORITHM=INSTANT",
            reverse_sql="ALTER TABLE `products_product` DROP COLUMN IF EXISTS `service_delivery_days`",
            state_operations=[
                migrations.AddField(
                    model_name='product',
                    name='service_delivery_days',
                    field=models.PositiveIntegerField(blank=True, null=True),
                ),
            ],
        ),
        migrations.RunSQL(
            sql="ALTER TABLE `products_product` ADD COLUMN IF NOT EXISTS `service_revisions` INT UNSIGNED NULL, ALGORITHM=INSTANT",
            reverse_sql="ALTER TABLE `products_product` DROP COLUMN IF EXISTS `service_revisions`",
            state_operations=[
                migrations.AddField(
                    model_name='product',
                    name='service_revisions',
                    field=models.PositiveIntegerField(blank=True, null=True),
                ),
            ],
        ),
        migrations.RunSQL(
            sql="ALTER TABLE `products_product` ADD COLUMN IF NOT EXISTS `service_location` VARCHAR(120) NOT NULL DEFAULT '', ALGORITHM=INSTANT",
            reverse_sql="ALTER TABLE `products_product` DROP COLUMN IF EXISTS `service_location`",
            state_operations=[
                migrations.AddField(
                    model_name='product',
                    name='service_location',
                    field=models.CharField(blank=True, default='', max_length=120),
                ),
            ],
        ),
        migrations.RunSQL(
            sql="ALTER TABLE `products_product` ADD COLUMN IF NOT EXISTS `about_en` LONGTEXT NOT NULL DEFAULT '', ALGORITHM=INSTANT",
            reverse_sql="ALTER TABLE `products_product` DROP COLUMN IF EXISTS `about_en`",
            state_operations=[
                migrations.AddField(
                    model_name='product',
                    name='about_en',
                    field=models.TextField(blank=True, default=''),
                ),
            ],
        ),
        migrations.RunSQL(
            sql="ALTER TABLE `products_product` ADD COLUMN IF NOT EXISTS `about_rw` LONGTEXT NOT NULL DEFAULT '', ALGORITHM=INSTANT",
            reverse_sql="ALTER TABLE `products_product` DROP COLUMN IF EXISTS `about_rw`",
            state_operations=[
                migrations.AddField(
                    model_name='product',
                    name='about_rw',
                    field=models.TextField(blank=True, default=''),
                ),
            ],
        ),

        # New tables — CREATE TABLE is always fast regardless of row counts.
        migrations.CreateModel(
            name='ProductSpec',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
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
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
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
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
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
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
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
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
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
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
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
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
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
