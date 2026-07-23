from django.conf import settings
from django.db import models


class ActivityLog(models.Model):
    """
    Immutable audit trail of database changes across the platform.

    One row is written per create / update / delete on an audited model
    (see ``audit.signals.AUDITED_MODELS``). The acting user, their role, and
    IP are captured from the request via thread-local middleware so the log
    answers "who changed what, and when".

    Rows are never edited — the admin/API surfaces are read-only. Actor is a
    nullable FK (SET_NULL) so deleting a user doesn't erase their history; the
    ``actor_label`` snapshot preserves who it was even after the FK is gone.
    """
    ACTION_CREATE = 'CREATE'
    ACTION_UPDATE = 'UPDATE'
    ACTION_DELETE = 'DELETE'
    ACTION_CHOICES = [
        (ACTION_CREATE, 'Create'),
        (ACTION_UPDATE, 'Update'),
        (ACTION_DELETE, 'Delete'),
    ]

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='activity_logs',
    )
    # Snapshot of the actor at the time of the action — survives user deletion
    # and role changes. "system" when there is no authenticated request user
    # (management commands, background jobs, anonymous writes).
    actor_label = models.CharField(max_length=255, default='system')
    actor_role = models.CharField(max_length=32, blank=True, default='')

    action = models.CharField(max_length=10, choices=ACTION_CHOICES, db_index=True)
    # "app_label.ModelName" e.g. "products.Product"
    model_label = models.CharField(max_length=120, db_index=True)
    object_pk = models.CharField(max_length=64, blank=True, default='')
    object_repr = models.CharField(max_length=255, blank=True, default='')

    # For updates: {field: [old, new]}. For creates: {field: new}. Sensitive
    # field values are redacted to "***" (the field name is still recorded).
    changes = models.JSONField(null=True, blank=True)

    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at', '-id']
        indexes = [
            models.Index(fields=['model_label', '-created_at'], name='audit_al_model_created_idx'),
            models.Index(fields=['actor', '-created_at'], name='audit_al_actor_created_idx'),
        ]

    def __str__(self):
        return f'{self.actor_label} {self.action} {self.model_label}#{self.object_pk}'
