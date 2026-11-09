import django.core.validators
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('users', '0049_promotion_perks'),
    ]

    operations = [
        migrations.CreateModel(
            name='StoreTemplate',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('slug', models.CharField(max_length=64, unique=True, validators=[django.core.validators.RegexValidator('^[a-z0-9]+(?:-[a-z0-9]+)*$', 'Use lowercase letters, numbers and single hyphens, e.g. "modern-minimal".')])),
                ('name', models.CharField(max_length=100)),
                ('description', models.TextField(blank=True)),
                ('best_for', models.CharField(blank=True, help_text='Short list of business types it suits, shown to vendors.', max_length=200)),
                ('preview_image', models.URLField(blank=True, help_text="Optional screenshot. Without one the dashboard draws the template's built-in thumbnail.")),
                ('is_active', models.BooleanField(default=True, help_text='Vendors can only choose active templates. Shops already on a disabled template fall back to the default design.')),
                ('is_default', models.BooleanField(default=False, help_text='The template new shops start with. Exactly one at a time.')),
                ('sort_order', models.PositiveSmallIntegerField(default=0)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
            ],
            options={
                'verbose_name': 'Store template',
                'ordering': ['sort_order', 'name'],
            },
        ),
        migrations.CreateModel(
            name='ShopTemplateAssignment',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('is_locked', models.BooleanField(default=False, help_text='Set by an admin: the vendor cannot change the template until an admin unlocks it.')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('assigned_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL)),
                ('shop', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='template_assignment', to='users.vendorprofile')),
                ('template', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='assignments', to='store_templates.storetemplate')),
            ],
            options={
                'verbose_name': 'Shop template assignment',
            },
        ),
    ]
