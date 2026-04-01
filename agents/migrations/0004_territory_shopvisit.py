from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('agents', '0003_agentterritory_notes'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='Territory',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=255)),
                ('type', models.CharField(
                    choices=[('BUILDING', 'Building'), ('AREA', 'Area')],
                    default='AREA',
                    max_length=20,
                )),
                ('city_or_district', models.CharField(max_length=255)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
            ],
            options={
                'db_table': 'agent_territory_definitions',
                'ordering': ['city_or_district', 'name'],
            },
        ),
        migrations.CreateModel(
            name='ShopVisit',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('floor', models.CharField(blank=True, max_length=50, null=True)),
                ('shop_number_or_name', models.CharField(max_length=255)),
                ('scheduled_date', models.DateField()),
                ('status', models.CharField(
                    choices=[
                        ('PENDING', 'Pending'),
                        ('ONBOARDED', 'Onboarded'),
                        ('REJECTED', 'Rejected'),
                        ('FOLLOW_UP', 'Follow Up'),
                    ],
                    default='PENDING',
                    max_length=20,
                )),
                ('notes', models.TextField(blank=True, default='')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('territory', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='shop_visits',
                    to='agents.territory',
                )),
                ('agent', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='shop_visits',
                    to=settings.AUTH_USER_MODEL,
                )),
            ],
            options={
                'db_table': 'agent_shop_visits',
                'ordering': ['-scheduled_date', '-created_at'],
            },
        ),
        migrations.AlterUniqueTogether(
            name='shopvisit',
            unique_together={('territory', 'floor', 'shop_number_or_name')},
        ),
    ]
