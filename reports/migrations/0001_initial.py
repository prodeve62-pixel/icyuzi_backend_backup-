from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        ('products', '0007_ordering'),
        ('users', '0024_merge_0023_migrations'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='Report',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('reason', models.CharField(choices=[
                    ('SPAM', 'Spam or misleading'),
                    ('COUNTERFEIT', 'Counterfeit or fake product'),
                    ('INAPPROPRIATE', 'Inappropriate content'),
                    ('FRAUD', 'Fraud or scam'),
                    ('WRONG_PRICE', 'Wrong price / bait-and-switch'),
                    ('POOR_QUALITY', 'Poor product quality'),
                    ('OTHER', 'Other'),
                ], max_length=20)),
                ('description', models.TextField(blank=True)),
                ('status', models.CharField(choices=[
                    ('PENDING', 'Pending'),
                    ('REVIEWED', 'Reviewed'),
                    ('RESOLVED', 'Resolved'),
                    ('DISMISSED', 'Dismissed'),
                ], default='PENDING', max_length=10)),
                ('admin_note', models.TextField(blank=True)),
                ('reviewed_at', models.DateTimeField(blank=True, null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('reporter', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='reports_submitted',
                    to=settings.AUTH_USER_MODEL,
                )),
                ('shop', models.ForeignKey(
                    blank=True,
                    null=True,
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='reports',
                    to='users.vendorprofile',
                )),
                ('product', models.ForeignKey(
                    blank=True,
                    null=True,
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='reports',
                    to='products.product',
                )),
                ('reviewed_by', models.ForeignKey(
                    blank=True,
                    null=True,
                    on_delete=django.db.models.deletion.SET_NULL,
                    related_name='reports_reviewed',
                    to=settings.AUTH_USER_MODEL,
                )),
            ],
            options={
                'ordering': ['-created_at'],
            },
        ),
        migrations.AddIndex(
            model_name='report',
            index=models.Index(fields=['status', 'created_at'], name='report_status_idx'),
        ),
    ]
