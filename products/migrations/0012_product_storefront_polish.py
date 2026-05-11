from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    """
    Storefront polish fields for product / service detail pages.

    Same ALGORITHM=INSTANT strategy as 0011 — all AddField ops on the large
    products_product table use explicit INSTANT DDL to avoid table rebuilds.
    IF NOT EXISTS makes each op idempotent against partially-applied deploys.
    """

    atomic = False

    dependencies = [
        # Depends on 0011 (not 0010) because both migrations modify
        # products_product and must be applied in order.
        ('products', '0011_product_kind_and_service_tables'),
    ]

    operations = [
        migrations.RunSQL(
            "SET SESSION innodb_lock_wait_timeout = 5",
            migrations.RunSQL.noop,
        ),

        migrations.RunSQL(
            sql="ALTER TABLE `products_product` ADD COLUMN IF NOT EXISTS `tagline_en` VARCHAR(160) NOT NULL DEFAULT '', ALGORITHM=INSTANT",
            reverse_sql="ALTER TABLE `products_product` DROP COLUMN IF EXISTS `tagline_en`",
            state_operations=[
                migrations.AddField(
                    model_name='product',
                    name='tagline_en',
                    field=models.CharField(blank=True, default='', max_length=160),
                ),
            ],
        ),
        migrations.RunSQL(
            sql="ALTER TABLE `products_product` ADD COLUMN IF NOT EXISTS `tagline_rw` VARCHAR(160) NOT NULL DEFAULT '', ALGORITHM=INSTANT",
            reverse_sql="ALTER TABLE `products_product` DROP COLUMN IF EXISTS `tagline_rw`",
            state_operations=[
                migrations.AddField(
                    model_name='product',
                    name='tagline_rw',
                    field=models.CharField(blank=True, default='', max_length=160),
                ),
            ],
        ),
        migrations.RunSQL(
            sql="ALTER TABLE `products_product` ADD COLUMN IF NOT EXISTS `video_url` VARCHAR(500) NOT NULL DEFAULT '', ALGORITHM=INSTANT",
            reverse_sql="ALTER TABLE `products_product` DROP COLUMN IF EXISTS `video_url`",
            state_operations=[
                migrations.AddField(
                    model_name='product',
                    name='video_url',
                    field=models.URLField(blank=True, default='', max_length=500),
                ),
            ],
        ),
        migrations.RunSQL(
            sql="ALTER TABLE `products_product` ADD COLUMN IF NOT EXISTS `service_type_en` VARCHAR(60) NOT NULL DEFAULT '', ALGORITHM=INSTANT",
            reverse_sql="ALTER TABLE `products_product` DROP COLUMN IF EXISTS `service_type_en`",
            state_operations=[
                migrations.AddField(
                    model_name='product',
                    name='service_type_en',
                    field=models.CharField(blank=True, default='', max_length=60),
                ),
            ],
        ),
        migrations.RunSQL(
            sql="ALTER TABLE `products_product` ADD COLUMN IF NOT EXISTS `service_type_rw` VARCHAR(60) NOT NULL DEFAULT '', ALGORITHM=INSTANT",
            reverse_sql="ALTER TABLE `products_product` DROP COLUMN IF EXISTS `service_type_rw`",
            state_operations=[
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
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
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
