"""
Django admin for the AI credential pool.

Two rules this file exists to enforce:
  1. The raw API key is never displayed. Lists and read-only views show
     `masked_key`; the edit form uses a password widget. Adding a key is
     write-only in practice — you can replace one, you can't read one back.
  2. Everything the router needs (add a model, disable a key, clear a stuck
     cooldown) is doable here, so a new model or key never needs a redeploy.
"""
from django.contrib import admin, messages
from django.forms import PasswordInput
from django.utils import timezone
from django.utils.html import format_html

from .models import AIProviderCredential, AIRequestLog


@admin.register(AIProviderCredential)
class AIProviderCredentialAdmin(admin.ModelAdmin):
    list_display = (
        'provider', 'model_name', 'masked_key', 'is_active', 'supports_tools',
        'priority', 'status_badge', 'request_count', 'rate_limit_hits', 'last_used_at',
    )
    list_filter = ('provider', 'is_active', 'supports_tools')
    # Deliberately excludes api_key — an admin search must never be able to
    # confirm a key by prefix.
    search_fields = ('model_name', 'provider')
    list_editable = ('is_active', 'priority')
    ordering = ('priority', 'provider', 'model_name')
    readonly_fields = (
        'masked_key', 'cooldown_until', 'window_started_at', 'request_count',
        'rate_limit_hits', 'consecutive_failures', 'last_used_at', 'last_error',
        'created_at', 'updated_at',
    )
    actions = ('clear_cooldown', 'reset_counters', 'activate', 'deactivate')

    fieldsets = (
        ('Credential', {
            'fields': ('provider', 'model_name', 'api_key', 'masked_key', 'base_url'),
            'description': (
                'Leave <em>base URL</em> blank to use the provider default. The API key is '
                'write-only — it is stored but never displayed again.'
            ),
        }),
        ('Rotation', {
            'fields': ('is_active', 'supports_tools', 'priority'),
            'description': (
                'Lower priority is tried first; credentials sharing a priority are rotated '
                'round-robin. Untick <em>supports tools</em> for models without function '
                'calling — they stay available for plain replies.'
            ),
        }),
        ('Live health (read-only)', {
            'fields': (
                'cooldown_until', 'window_started_at', 'request_count', 'rate_limit_hits',
                'consecutive_failures', 'last_used_at', 'last_error',
                'created_at', 'updated_at',
            ),
        }),
    )

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        """Render the key as a password input so it isn't shoulder-readable and
        browsers don't autofill or cache it into the page."""
        if db_field.name == 'api_key':
            kwargs['widget'] = PasswordInput(
                render_value=False,
                attrs={'autocomplete': 'new-password', 'size': 60},
            )
        return super().formfield_for_dbfield(db_field, request, **kwargs)

    def save_model(self, request, obj, form, change):
        """A blank key on edit means "leave it alone", not "wipe it".

        The password widget submits empty because it never renders the stored
        value, so without this every save would blank the key.
        """
        if change and not (obj.api_key or '').strip():
            obj.api_key = AIProviderCredential.objects.get(pk=obj.pk).api_key
        super().save_model(request, obj, form, change)

    @admin.display(description='Key')
    def masked_key(self, obj):
        return obj.masked_key

    @admin.display(description='Status')
    def status_badge(self, obj):
        if not obj.is_active:
            return format_html('<span style="color:#999">disabled</span>')
        if obj.is_cooling_down():
            remaining = int((obj.cooldown_until - timezone.now()).total_seconds())
            return format_html(
                '<span style="color:#c0392b">cooling down {}s</span>', max(remaining, 0)
            )
        return format_html('<span style="color:#27ae60">ready</span>')

    @admin.action(description='Clear cooldown (put back in rotation now)')
    def clear_cooldown(self, request, queryset):
        n = queryset.update(cooldown_until=None, consecutive_failures=0)
        self.message_user(request, f'{n} credential(s) returned to rotation.', messages.SUCCESS)

    @admin.action(description='Reset request / rate-limit counters')
    def reset_counters(self, request, queryset):
        n = queryset.update(
            request_count=0, rate_limit_hits=0, consecutive_failures=0,
            window_started_at=timezone.now(), last_error='',
        )
        self.message_user(request, f'Counters reset on {n} credential(s).', messages.SUCCESS)

    @admin.action(description='Activate')
    def activate(self, request, queryset):
        n = queryset.update(is_active=True, cooldown_until=None, consecutive_failures=0)
        self.message_user(request, f'{n} credential(s) activated.', messages.SUCCESS)

    @admin.action(description='Deactivate')
    def deactivate(self, request, queryset):
        n = queryset.update(is_active=False)
        self.message_user(request, f'{n} credential(s) deactivated.', messages.SUCCESS)


@admin.register(AIRequestLog)
class AIRequestLogAdmin(admin.ModelAdmin):
    """Read-only. This is the operator's answer to 'which credential served
    that request, and when do I need another key?'"""

    list_display = (
        'created_at', 'credential', 'attempt', 'outcome',
        'latency_ms', 'tool_names', 'chat_session',
    )
    list_filter = ('outcome', 'credential', 'created_at')
    search_fields = ('error_message', 'chat_session__id')
    date_hierarchy = 'created_at'
    ordering = ('-created_at',)
    list_select_related = ('credential', 'chat_session')
    readonly_fields = (
        'credential', 'chat_session', 'attempt', 'outcome', 'latency_ms',
        'tool_calls', 'prompt_tokens', 'completion_tokens', 'error_message', 'created_at',
    )

    @admin.display(description='Tools')
    def tool_names(self, obj):
        return ', '.join(obj.tool_calls or []) or '—'

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
