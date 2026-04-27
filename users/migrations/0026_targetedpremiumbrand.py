from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('users', '0025_vendorprofile_vendor_tier'),
    ]

    operations = [
        migrations.CreateModel(
            name='TargetedPremiumBrand',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=150)),
                ('logo', models.ImageField(blank=True, null=True, upload_to='premium_brands/logos/')),
                ('cover_image', models.ImageField(blank=True, null=True, upload_to='premium_brands/covers/')),
                ('is_active', models.BooleanField(default=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
            ],
            options={
                'verbose_name': 'Targeted Premium Brand',
                'verbose_name_plural': 'Targeted Premium Brands',
                'ordering': ['-created_at'],
            },
        ),
    ]
