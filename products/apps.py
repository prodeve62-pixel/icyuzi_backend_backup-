from django.apps import AppConfig


class ProductsConfig(AppConfig):
    name = 'products'

    def ready(self):
        # Storefront page cache invalidation. Registered here so every write
        # path busts the key — API, Django admin, management commands alike.
        from .storefront_cache import register_signals
        register_signals()
