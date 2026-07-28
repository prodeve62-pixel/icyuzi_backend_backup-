"""
Credential pool for the Icyuzi AI Assistant.

Two tables:
  AIProviderCredential — one row per (provider, model, API key). Added and
                         disabled from Django admin, so a new model or key
                         needs no redeploy.
  AIRequestLog         — one row per attempt against a credential. This is the
                         operator-facing record: which credential served a
                         request, which tools ran, and every rate-limit hit.
                         Nothing here is ever exposed to an end user.

Why a pool at all: the free tiers we run on are rate limited *per model per
account*, and different models under one account get independent buckets. So
rotating across several models on a single key already multiplies throughput
before a second key is involved. The router (assistant/router.py) reacts to
real 429s rather than guessing a requests-per-minute number, because those
numbers are undocumented and change.
"""
from __future__ import annotations

from django.db import models
from django.utils import timezone


# Provider defaults. `base_url` is used when the credential leaves it blank.
# Every provider here except Gemini speaks the OpenAI Chat Completions API,
# so the router drives them all through the same client.
PROVIDER_NVIDIA = 'nvidia'
PROVIDER_GROQ = 'groq'
PROVIDER_DEEPSEEK = 'deepseek'
PROVIDER_GEMINI = 'gemini'

PROVIDER_CHOICES = [
    (PROVIDER_NVIDIA, 'NVIDIA'),
    (PROVIDER_GROQ, 'Groq'),
    (PROVIDER_DEEPSEEK, 'DeepSeek'),
    (PROVIDER_GEMINI, 'Google Gemini'),
]

PROVIDER_BASE_URLS = {
    PROVIDER_NVIDIA: 'https://integrate.api.nvidia.com/v1',
    PROVIDER_GROQ: 'https://api.groq.com/openai/v1',
    PROVIDER_DEEPSEEK: 'https://api.deepseek.com',
    # Gemini's OpenAI-compatibility shim — lets one client cover all four.
    PROVIDER_GEMINI: 'https://generativelanguage.googleapis.com/v1beta/openai',
}


class AIProviderCredentialQuerySet(models.QuerySet):
    """Query helpers. Every state mutation goes through `.update()` with F()
    expressions so the three gunicorn workers can't clobber each other's
    counters (no read-modify-write anywhere in this file).
    """

    def usable(self, *, require_tools: bool = False):
        """Active credentials that are not currently cooling down."""
        now = timezone.now()
        qs = self.filter(is_active=True).filter(
            models.Q(cooldown_until__isnull=True) | models.Q(cooldown_until__lte=now)
        )
        if require_tools:
            qs = qs.filter(supports_tools=True)
        return qs

    def in_try_order(self):
        """Priority tiers first; least-recently-used within a tier.

        Ordering by `last_used_at` ascending (nulls first) gives round-robin
        across equal-priority credentials for free, which is what actually
        spreads load over the independent per-model rate buckets.
        """
        return self.order_by('priority', models.F('last_used_at').asc(nulls_first=True), 'id')


class AIProviderCredential(models.Model):
    """One usable (provider, model, key) triple in the rotation pool."""

    provider = models.CharField(
        max_length=32,
        choices=PROVIDER_CHOICES,
        default=PROVIDER_NVIDIA,
        help_text='Kept generic so other OpenAI-compatible providers can be added later.',
    )
    model_name = models.CharField(
        max_length=128,
        help_text="Provider's model id, e.g. 'z-ai/glm-5.2' or 'moonshotai/kimi-k2.6'.",
    )
    api_key = models.CharField(
        max_length=255,
        help_text='Stored here and nowhere else — never in code, git or the API response.',
    )
    base_url = models.URLField(
        blank=True,
        default='',
        help_text='Leave blank to use the provider default.',
    )
    supports_tools = models.BooleanField(
        default=True,
        help_text=(
            'Whether this model supports function/tool calling. Untick for models that '
            'only do plain chat — the router will skip them for tool-calling turns but '
            'still use them for plain replies.'
        ),
    )
    is_active = models.BooleanField(
        default=True,
        help_text='Untick to take this credential out of rotation without deleting it.',
    )
    priority = models.PositiveSmallIntegerField(
        default=100,
        help_text='Lower is tried first. Credentials sharing a priority are rotated round-robin.',
    )

    # ── Live health state, written by the router ──────────────────────── #
    cooldown_until = models.DateTimeField(
        null=True, blank=True,
        help_text='Set when the provider returns 429. Skipped until this passes.',
    )
    window_started_at = models.DateTimeField(
        null=True, blank=True,
        help_text='Start of the current rolling request-count window.',
    )
    request_count = models.PositiveIntegerField(
        default=0,
        help_text='Requests served in the current rolling window.',
    )
    rate_limit_hits = models.PositiveIntegerField(
        default=0,
        help_text='Lifetime 429 count. A climbing number here means it is time to add a key or model.',
    )
    consecutive_failures = models.PositiveIntegerField(default=0)
    last_used_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True, default='')

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = AIProviderCredentialQuerySet.as_manager()

    class Meta:
        verbose_name = 'AI provider credential'
        verbose_name_plural = 'AI provider credentials'
        ordering = ['priority', 'provider', 'model_name']
        constraints = [
            models.UniqueConstraint(
                fields=['provider', 'model_name', 'api_key'],
                name='uniq_provider_model_key',
            ),
        ]
        indexes = [
            models.Index(fields=['is_active', 'priority'], name='aicred_active_priority_idx'),
            models.Index(fields=['cooldown_until'], name='aicred_cooldown_idx'),
        ]

    def __str__(self):
        return f'{self.get_provider_display()} · {self.model_name} ({self.masked_key})'

    # ── Display helpers ───────────────────────────────────────────────── #

    @property
    def masked_key(self) -> str:
        """The key with its middle removed — safe for admin lists and logs.

        The full key is only ever read by the router when building a client.
        """
        key = self.api_key or ''
        if len(key) <= 12:
            return '••••'
        return f'{key[:7]}…{key[-4:]}'

    @property
    def label(self) -> str:
        """Short operator-facing identifier used in logs and the trace command."""
        return f'#{self.pk} {self.provider}/{self.model_name}'

    def resolved_base_url(self) -> str:
        return self.base_url or PROVIDER_BASE_URLS.get(self.provider, '')

    def is_cooling_down(self, *, now=None) -> bool:
        if not self.cooldown_until:
            return False
        return self.cooldown_until > (now or timezone.now())


class AIRequestLog(models.Model):
    """One attempt against one credential.

    Written for every try, including the ones that failed over — so a single
    user request can produce several rows, distinguished by `attempt`. This is
    the trace the operator reads to see which credential served a request and
    which tools ran.
    """

    OUTCOME_OK = 'ok'
    OUTCOME_RATE_LIMITED = 'rate_limited'
    OUTCOME_AUTH_ERROR = 'auth_error'
    OUTCOME_ERROR = 'error'

    OUTCOME_CHOICES = [
        (OUTCOME_OK, 'Success'),
        (OUTCOME_RATE_LIMITED, 'Rate limited (429)'),
        (OUTCOME_AUTH_ERROR, 'Auth error'),
        (OUTCOME_ERROR, 'Other error'),
    ]

    credential = models.ForeignKey(
        AIProviderCredential,
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name='request_logs',
    )
    chat_session = models.ForeignKey(
        'chat.ChatSession',
        null=True, blank=True,
        on_delete=models.SET_NULL,
        related_name='ai_request_logs',
    )
    attempt = models.PositiveSmallIntegerField(
        default=1,
        help_text='1 for the first credential tried, 2 for the first failover, etc.',
    )
    outcome = models.CharField(max_length=20, choices=OUTCOME_CHOICES)
    latency_ms = models.PositiveIntegerField(default=0)
    tool_calls = models.JSONField(
        default=list, blank=True,
        help_text='Tool names the model invoked on this attempt.',
    )
    prompt_tokens = models.PositiveIntegerField(null=True, blank=True)
    completion_tokens = models.PositiveIntegerField(null=True, blank=True)
    error_message = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'AI request log'
        verbose_name_plural = 'AI request logs'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['-created_at'], name='airqlog_created_idx'),
            models.Index(fields=['outcome', '-created_at'], name='airqlog_outcome_idx'),
            models.Index(fields=['credential', '-created_at'], name='airqlog_cred_idx'),
        ]

    def __str__(self):
        cred = self.credential.label if self.credential else 'deleted credential'
        return f'{cred} → {self.outcome} ({self.latency_ms}ms)'
