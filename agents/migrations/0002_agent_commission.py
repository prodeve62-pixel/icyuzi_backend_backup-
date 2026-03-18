import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('agents', '0001_initial'),
        ('users', '0015_agent_role_onboarded_by'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='AgentCommission',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('amount', models.DecimalField(decimal_places=2, max_digits=10)),
                ('is_paid', models.BooleanField(default=False)),
                ('paid_at', models.DateTimeField(blank=True, null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('agent', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='commissions',
                    to=settings.AUTH_USER_MODEL,
                )),
                ('vendor', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='agent_commissions',
                    to='users.vendorprofile',
                )),
                ('subscription', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='agent_commissions',
                    to='users.vendorsubscription',
                )),
            ],
            options={
                'db_table': 'agent_commissions',
                'ordering': ['-created_at'],
            },
        ),
        migrations.AddConstraint(
            model_name='agentcommission',
            constraint=models.UniqueConstraint(
                fields=('agent', 'subscription'),
                name='unique_commission_per_subscription',
            ),
        ),
    ]
