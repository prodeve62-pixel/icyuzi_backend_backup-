from django.apps import AppConfig


class AuditConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'audit'
    verbose_name = 'Activity Log'

    def ready(self):
        # Connect the global pre_save/post_save/post_delete receivers.
        from . import signals  # noqa: F401
