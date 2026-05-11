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
        # Names are pinned (not auto-generated) so they match the names
        # Django wrote to the DB via 0001_initial. Auto-generated names
        # depend on a deterministic hash that hand-written migrations
        # can't reproduce; without pinning, makemigrations would print
        # "Your models in app(s): 'chat' have changes that are not yet
        # reflected in a migration" on every deploy.
        indexes = [
            models.Index(fields=['user', '-last_activity_at'],
                         name='chat_chatse_user_id_45d8c1_idx'),
            models.Index(fields=['-last_activity_at'],
                         name='chat_chatse_last_ac_8b61f6_idx'),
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
        # See ChatSession.Meta — names pinned to match 0001_initial.
        indexes = [
            models.Index(fields=['session', 'created_at'],
                         name='chat_chatme_session_d7e1a2_idx'),
        ]
        ordering = ['created_at']

    def __str__(self):
        snippet = (self.content or '')[:40]
        return f'{self.role}: {snippet}'


class UserBehaviorEvent(models.Model):
    """Single normalised log of user-product interactions used by the AI
    assistant's personalisation re-ranker.

    Sources are unified into one table so the re-ranker has one query path:
      * `search`     — chat search query (no product, just `query`)
      * `view`       — product detail page view (Product.view_count is also
                       incremented elsewhere, but this row keeps the
                       *per-user* signal)
      * `like`       — ProductLike row created
      * `order`      — OrderItem row created (one event per item)
      * `chat_click` — user clicked a product card the assistant returned
    """

    EVENT_CHOICES = [
        ('search', 'Search'),
        ('view', 'View'),
        ('like', 'Like'),
        ('order', 'Order'),
        ('chat_click', 'Chat click'),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='behavior_events',
    )
    event = models.CharField(max_length=20, choices=EVENT_CHOICES)
    product = models.ForeignKey(
        'products.Product',
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='behavior_events',
    )
    query = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        # See ChatSession.Meta — names pinned to match 0002_userbehaviorevent.
        indexes = [
            models.Index(fields=['user', '-created_at'],
                         name='chat_userbe_user_id_53a9c2_idx'),
            models.Index(fields=['event', '-created_at'],
                         name='chat_userbe_event_71b6c8_idx'),
        ]
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.user_id} {self.event} {self.product_id or self.query!r}'
