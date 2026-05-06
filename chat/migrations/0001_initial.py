"""
Initial migration for the chat app — adds ChatSession and ChatMessage tables
that back the AI assistant's per-session memory.
"""
import uuid

from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='ChatSession',
            fields=[
                (
                    'id',
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    'language',
                    models.CharField(
                        choices=[('en', 'English'), ('rw', 'Kinyarwanda')],
                        default='en',
                        help_text='Sticky once detected so replies do not switch mid-conversation.',
                        max_length=2,
                    ),
                ),
                (
                    'preferences',
                    models.JSONField(
                        blank=True,
                        default=dict,
                        help_text='Extracted prefs: budget, category, location, shopping intent.',
                    ),
                ),
                ('started_at', models.DateTimeField(auto_now_add=True)),
                ('last_activity_at', models.DateTimeField(auto_now=True)),
                (
                    'user',
                    models.ForeignKey(
                        blank=True,
                        help_text='Authenticated user when known; NULL for anonymous sessions.',
                        null=True,
                        on_delete=models.deletion.SET_NULL,
                        related_name='chat_sessions',
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                'ordering': ['-last_activity_at'],
            },
        ),
        migrations.CreateModel(
            name='ChatMessage',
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
                    'role',
                    models.CharField(
                        choices=[('user', 'user'), ('assistant', 'assistant')],
                        max_length=10,
                    ),
                ),
                ('content', models.TextField()),
                (
                    'intent',
                    models.JSONField(
                        blank=True,
                        default=dict,
                        help_text='For assistant turns: the resolved intent dict that produced this reply.',
                    ),
                ),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                (
                    'session',
                    models.ForeignKey(
                        on_delete=models.deletion.CASCADE,
                        related_name='messages',
                        to='chat.chatsession',
                    ),
                ),
            ],
            options={
                'ordering': ['created_at'],
            },
        ),
        migrations.AddIndex(
            model_name='chatsession',
            index=models.Index(
                fields=['user', '-last_activity_at'],
                name='chat_chatse_user_id_45d8c1_idx',
            ),
        ),
        migrations.AddIndex(
            model_name='chatsession',
            index=models.Index(
                fields=['-last_activity_at'],
                name='chat_chatse_last_ac_8b61f6_idx',
            ),
        ),
        migrations.AddIndex(
            model_name='chatmessage',
            index=models.Index(
                fields=['session', 'created_at'],
                name='chat_chatme_session_d7e1a2_idx',
            ),
        ),
    ]
