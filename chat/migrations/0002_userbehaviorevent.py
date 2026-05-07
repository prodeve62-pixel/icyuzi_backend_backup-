"""
Adds the UserBehaviorEvent table that feeds the AI assistant's
personalisation re-ranker.
"""
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('chat', '0001_initial'),
        ('products', '0010_product_embedding_and_fulltext'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='UserBehaviorEvent',
            fields=[
                (
                    'id',
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name='ID',
                    ),
                ),
                (
                    'event',
                    models.CharField(
                        choices=[
                            ('search', 'Search'),
                            ('view', 'View'),
                            ('like', 'Like'),
                            ('order', 'Order'),
                            ('chat_click', 'Chat click'),
                        ],
                        max_length=20,
                    ),
                ),
                ('query', models.CharField(blank=True, max_length=255)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                (
                    'product',
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=models.deletion.SET_NULL,
                        related_name='behavior_events',
                        to='products.product',
                    ),
                ),
                (
                    'user',
                    models.ForeignKey(
                        on_delete=models.deletion.CASCADE,
                        related_name='behavior_events',
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                'ordering': ['-created_at'],
            },
        ),
        migrations.AddIndex(
            model_name='userbehaviorevent',
            index=models.Index(
                fields=['user', '-created_at'],
                name='chat_userbe_user_id_53a9c2_idx',
            ),
        ),
        migrations.AddIndex(
            model_name='userbehaviorevent',
            index=models.Index(
                fields=['event', '-created_at'],
                name='chat_userbe_event_71b6c8_idx',
            ),
        ),
    ]
