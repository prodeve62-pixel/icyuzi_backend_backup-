from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('notifications', '0001_initial'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        # 1. Make recipient nullable (global broadcasts)
        migrations.AlterField(
            model_name='notification',
            name='recipient',
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name='notifications',
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        # 2. Add notification_type
        migrations.AddField(
            model_name='notification',
            name='notification_type',
            field=models.CharField(
                choices=[
                    ('ORDER_UPDATE',     'Order Update'),
                    ('NEW_ORDER_VENDOR', 'New Order (Vendor)'),
                    ('PROMO',            'Promotion'),
                    ('SYSTEM',           'System'),
                ],
                default='SYSTEM',
                max_length=20,
            ),
        ),
        # 3. Change link from URLField to CharField (allows relative paths like /orders/1)
        migrations.AlterField(
            model_name='notification',
            name='link',
            field=models.CharField(blank=True, default='', max_length=500),
        ),
        # 4. Replace old indexes (named with auto-generated hashes) with clean names
        migrations.RemoveIndex(
            model_name='notification',
            name='notificatio_recipie_a972ce_idx',
        ),
        migrations.RemoveIndex(
            model_name='notification',
            name='notificatio_recipie_4e3567_idx',
        ),
        migrations.AddIndex(
            model_name='notification',
            index=models.Index(
                fields=['recipient', 'created_at'],
                name='notif_recipient_created_idx',
            ),
        ),
        migrations.AddIndex(
            model_name='notification',
            index=models.Index(
                fields=['recipient', 'is_read'],
                name='notif_recipient_read_idx',
            ),
        ),
    ]
