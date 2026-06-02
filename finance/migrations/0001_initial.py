import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='BusinessExpense',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('title', models.CharField(max_length=200)),
                ('amount', models.DecimalField(decimal_places=2, max_digits=14)),
                ('currency', models.CharField(
                    choices=[('USD', 'USD'), ('RWF', 'RWF')],
                    default='RWF',
                    max_length=3,
                )),
                ('category', models.CharField(
                    choices=[
                        ('Infrastructure', 'Infrastructure'),
                        ('Marketing', 'Marketing'),
                        ('Payroll', 'Payroll'),
                        ('Operations', 'Operations'),
                    ],
                    default='Operations',
                    max_length=20,
                )),
                ('date_incurred', models.DateField()),
                ('is_recurring', models.BooleanField(default=False)),
                ('receipt', models.FileField(blank=True, null=True, upload_to='finance/receipts/')),
                ('notes', models.TextField(blank=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('created_by', models.ForeignKey(
                    blank=True,
                    null=True,
                    on_delete=django.db.models.deletion.SET_NULL,
                    related_name='logged_expenses',
                    to=settings.AUTH_USER_MODEL,
                )),
            ],
            options={
                'ordering': ('-date_incurred', '-created_at'),
            },
        ),
        migrations.AddIndex(
            model_name='businessexpense',
            index=models.Index(fields=['date_incurred'], name='finance_bus_date_in_idx'),
        ),
        migrations.AddIndex(
            model_name='businessexpense',
            index=models.Index(fields=['category', 'date_incurred'], name='finance_bus_categ_date_idx'),
        ),
    ]
