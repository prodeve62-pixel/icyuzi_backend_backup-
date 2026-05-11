from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    """Storefront polish — fields needed to match the new product / service
    detail page designs.

    Adds:
      - Product.tagline_en / tagline_rw       — short marketing subtitle
      - Product.video_url                     — hero intro video
      - Product.service_type_en / _rw         — service sub-category label
      - ProductVariant                        — colour swatches / storage tiers / sizes
    """

    dependencies = [
        ('products', '0011_product_kind_and_service_tables'),
    ]

    operations = [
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
