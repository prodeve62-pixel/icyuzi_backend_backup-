from django.apps import AppConfig


class ChatConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'chat'

    def ready(self):
        # Connect post_save handlers that funnel ProductLike / OrderItem
        # creates into UserBehaviorEvent for the AI assistant's
        # personalisation re-ranker. Importing chat.signals registers the
        # receivers as a side effect.
        from . import signals  # noqa: F401
        signals._connect_signals()
