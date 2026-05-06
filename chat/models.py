"""
Chat session memory for the Icyuzi AI Assistant.

Two tables:
  ChatSession  — one per browser tab / device, holds language + extracted
                 preferences. Anonymous users (user=NULL) are supported so
                 the assistant works before login.
  ChatMessage  — individual turn in a session, role={user, assistant},
                 stores the JSON intent on assistant turns for debugging.

A 30-day TTL is enforced by the `prune_chat_sessions` management command;
no auto-purge happens at request time.
"""
import uuid

from django.conf import settings
from django.db import models


class ChatSession(models.Model):
    """One conversation thread. Survives reloads via the session_id cookie /
    localStorage on the frontend.
    """

    LANG_CHOICES = [('en', 'English'), ('rw', 'Kinyarwanda')]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='chat_sessions',
        help_text='Authenticated user when known; NULL for anonymous sessions.',
    )
    language = models.CharField(
        max_length=2,
        choices=LANG_CHOICES,
        default='en',
        help_text='Sticky once detected so replies do not switch mid-conversation.',
    )
    preferences = models.JSONField(
        default=dict,
        blank=True,
        help_text='Extracted prefs: budget, category, location, shopping intent.',
    )
    started_at = models.DateTimeField(auto_now_add=True)
    last_activity_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=['user', '-last_activity_at']),
            models.Index(fields=['-last_activity_at']),
        ]
        ordering = ['-last_activity_at']

    def __str__(self):
        owner = self.user.username if self.user_id else 'anonymous'
        return f'ChatSession({self.id}, {owner}, {self.language})'


class ChatMessage(models.Model):
    """Individual turn. Ordered by created_at within a session."""

    ROLE_CHOICES = [('user', 'user'), ('assistant', 'assistant')]

    session = models.ForeignKey(
        ChatSession,
        on_delete=models.CASCADE,
        related_name='messages',
    )
    role = models.CharField(max_length=10, choices=ROLE_CHOICES)
    content = models.TextField()
    intent = models.JSONField(
        default=dict,
        blank=True,
        help_text='For assistant turns: the resolved intent dict that produced this reply.',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=['session', 'created_at']),
        ]
        ordering = ['created_at']

    def __str__(self):
        snippet = (self.content or '')[:40]
        return f'{self.role}: {snippet}'
