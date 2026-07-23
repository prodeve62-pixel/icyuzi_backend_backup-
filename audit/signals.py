"""
Audit signal handlers.

Global ``pre_save`` / ``post_save`` / ``post_delete`` receivers filter by an
allow-list of business-critical models (``AUDITED_MODELS``) and write one
``ActivityLog`` row per meaningful change. Writes are best-effort: any failure
is swallowed so auditing can never break the operation being audited.
"""
import logging

from django.db.models.signals import pre_save, post_save, post_delete
from django.dispatch import receiver

from .middleware import get_current_user, get_current_ip

logger = logging.getLogger(__name__)

# "app_label.ModelName" — only these models are audited. Keep this to
# business-critical, admin-mutable data; high-volume/noise tables (cart,
# likes, shares, chat messages, page views) are deliberately excluded.
AUDITED_MODELS = {
    'users.User',
    'users.VendorProfile',
    'users.VendorSubscription',
    'products.Product',
    'products.Category',
    'orders.Order',
    'delivery.DeliveryDriver',
    'finance.BusinessExpense',
    'app_settings.PlatformSettings',
}

# Fields that change on their own (counters, timestamps, derived data). A
# change confined to these is not worth a log row, and they're stripped from
# every diff so the recorded change set stays meaningful.
NOISE_FIELDS = {
    'updated_at', 'last_login', 'modified_at', 'last_seen',
    'view_count', 'like_count', 'whatsapp_order_count', 'share_count',
    'embedding', 'embedding_updated_at', 'search_vector',
}

# Field values that must never be written to the log verbatim. The field name
# is still recorded (so "password was changed" is visible) but the value is
# replaced with a redaction marker.
SENSITIVE_FIELDS = {
    'password', 'totp_secret', 'temp_totp_secret', 'token', 'access_token',
    'refresh_token', 'secret', 'otp', 'security_answer',
}

_REDACTED = '***'


def _model_label(instance):
    return f'{instance._meta.app_label}.{instance._meta.object_name}'


def _serialize(value):
    """Best-effort JSON-safe representation of a field value."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    try:
        from decimal import Decimal
        if isinstance(value, Decimal):
            return str(value)
    except Exception:
        pass
    try:
        return value.isoformat()  # date / datetime / time
    except Exception:
        return str(value)


def _concrete_fields(instance):
    for field in instance._meta.concrete_fields:
        # Skip auto pk and m2m (m2m isn't in concrete_fields anyway).
        yield field


def _is_sensitive(field):
    return field.name in SENSITIVE_FIELDS or field.attname in SENSITIVE_FIELDS


def _raw_value(field, instance):
    """The actual stored value (pk for FKs) — used for change comparison."""
    return _serialize(field.value_from_object(instance))


def _field_value(field, instance):
    """Loggable value — redacted for sensitive fields, raw otherwise."""
    if _is_sensitive(field):
        return _REDACTED
    return _raw_value(field, instance)


@receiver(pre_save)
def _capture_pre_save_changes(sender, instance, **kwargs):
    """Stash a {field: [old, new]} diff on the instance for post_save to log."""
    try:
        if _model_label(instance) not in AUDITED_MODELS:
            return
        if not instance.pk:
            return  # creation — handled in post_save
        try:
            old = sender.objects.get(pk=instance.pk)
        except sender.DoesNotExist:
            return
        changes = {}
        for field in _concrete_fields(instance):
            name = field.name
            if name in NOISE_FIELDS or field.attname in NOISE_FIELDS:
                continue
            # Compare the real values so a sensitive-field change is still
            # detected, but store the redacted/loggable representation.
            if _raw_value(field, old) == _raw_value(field, instance):
                continue
            changes[name] = [_field_value(field, old), _field_value(field, instance)]
        instance._audit_changes = changes
    except Exception:
        logger.exception('audit pre_save diff failed for %s', sender)


@receiver(post_save)
def _log_save(sender, instance, created, **kwargs):
    try:
        label = _model_label(instance)
        if label not in AUDITED_MODELS:
            return

        from .models import ActivityLog

        if created:
            new_values = {}
            for field in _concrete_fields(instance):
                name = field.name
                if name in NOISE_FIELDS or field.attname in NOISE_FIELDS:
                    continue
                new_values[name] = _field_value(field, instance)
            _write(ActivityLog.ACTION_CREATE, instance, label, new_values)
        else:
            changes = getattr(instance, '_audit_changes', None)
            if not changes:
                return  # nothing meaningful changed
            _write(ActivityLog.ACTION_UPDATE, instance, label, changes)
    except Exception:
        logger.exception('audit post_save log failed for %s', sender)


@receiver(post_delete)
def _log_delete(sender, instance, **kwargs):
    try:
        label = _model_label(instance)
        if label not in AUDITED_MODELS:
            return
        from .models import ActivityLog
        _write(ActivityLog.ACTION_DELETE, instance, label, None)
    except Exception:
        logger.exception('audit post_delete log failed for %s', sender)


def _write(action, instance, label, changes):
    from .models import ActivityLog

    user = get_current_user()
    actor_label = 'system'
    actor_role = ''
    if user is not None:
        actor_label = (
            getattr(user, 'email', '') or getattr(user, 'username', '')
            or f'user#{user.pk}'
        )
        actor_role = getattr(user, 'role', '') or ''

    try:
        ActivityLog.objects.create(
            actor=user if (user is not None and getattr(user, 'pk', None)) else None,
            actor_label=actor_label[:255],
            actor_role=actor_role[:32],
            action=action,
            model_label=label[:120],
            object_pk=str(getattr(instance, 'pk', '') or '')[:64],
            object_repr=str(instance)[:255],
            changes=changes,
            ip_address=get_current_ip(),
        )
    except Exception:
        # Table may not exist yet (during its own migration), or a transient
        # DB error — never propagate, auditing is non-critical.
        logger.exception('audit write failed for %s %s', action, label)
