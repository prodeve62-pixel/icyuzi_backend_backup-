from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    """Replace the metadata JSONField with explicit columns + related tables.

    Adds:
      - Product.kind (PHYSICAL/SERVICE discriminator)
      - Product.service_delivery_days / service_revisions / service_location
      - Product.about_en / about_rw
      - ProductSpec, ProductHighlight, ProductLanguage
      - ServicePackage, ServicePackageFeature
      - ServiceFaq, ServicePortfolioItem

    No data backfill — the metadata column only ever held dummy data on
    dev branches; no production rows to migrate.
    """

    dependencies = [
        ('products', '0010_product_embedding_and_fulltext'),
    ]

    operations = [
        # ── Product columns ───────────────────────────────────────────────
        migrations.AddField(
            model_name='product',
            name='kind',
            field=models.CharField(
                choices=[('PHYSICAL', 'Physical Product'), ('SERVICE', 'Service')],
                db_index=True, default='PHYSICAL', max_length=10,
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

        # ── Related tables ────────────────────────────────────────────────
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
