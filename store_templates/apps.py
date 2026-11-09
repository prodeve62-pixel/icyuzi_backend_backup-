from django.apps import AppConfig


class StoreTemplatesConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'store_templates'
    verbose_name = 'Store website templates'

    def ready(self):
        from . import signals  # noqa: F401  (connects the new-shop default)
