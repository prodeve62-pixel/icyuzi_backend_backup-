import django.core.validators
import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='ShareSystemConfig',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('base_price', models.DecimalField(
                    decimal_places=2, default=300,
                    help_text='Starting share price in RWF before subscription multiplier',
                    max_digits=10,
                )),
                ('subscription_multiplier', models.DecimalField(
                    decimal_places=2, default=5,
                    help_text='RWF added to the price per active vendor subscription',
                    max_digits=6,
                )),
                ('updated_at', models.DateTimeField(auto_now=True)),
            ],
            options={
                'verbose_name': 'Share System Config',
                'verbose_name_plural': 'Share System Config',
            },
        ),
        migrations.CreateModel(
            name='SharePortfolio',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('total_shares', models.PositiveIntegerField(default=0)),
                ('total_invested', models.DecimalField(
                    decimal_places=2, default=0,
                    help_text='Cumulative RWF spent on approved transactions',
                    max_digits=14,
                )),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('user', models.OneToOneField(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='share_portfolio',
                    to=settings.AUTH_USER_MODEL,
                )),
            ],
        ),
        migrations.CreateModel(
            name='ShareTransaction',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('shares_amount', models.PositiveIntegerField(
                    help_text='Number of shares purchased (minimum 10)',
                    validators=[django.core.validators.MinValueValidator(10)],
                )),
                ('price_per_share_at_time', models.DecimalField(decimal_places=2, max_digits=10)),
                ('total_cost', models.DecimalField(decimal_places=2, max_digits=14)),
                ('payment_reference', models.CharField(
                    blank=True, max_length=100,
                    help_text='MoMo transaction ID or other payment proof reference',
                )),
                ('status', models.CharField(
                    choices=[('PENDING', 'Pending'), ('APPROVED', 'Approved'), ('REJECTED', 'Rejected')],
                    default='PENDING',
                    max_length=10,
                )),
                ('notes', models.TextField(blank=True, help_text='Admin notes on approval or rejection')),
                ('approved_at', models.DateTimeField(blank=True, null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('user', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='share_transactions',
                    to=settings.AUTH_USER_MODEL,
                )),
                ('approved_by', models.ForeignKey(
                    blank=True, null=True,
                    on_delete=django.db.models.deletion.SET_NULL,
                    related_name='approved_share_transactions',
                    to=settings.AUTH_USER_MODEL,
                )),
            ],
            options={
                'ordering': ['-created_at'],
            },
        ),
    ]
