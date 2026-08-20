"""
Storefront page cache — keys, invalidation, and the signals that fire it.

The shop page is assembled from twenty sections and costs ~50 queries to
build, yet the result is the same for every visitor bar one flag. Caching it
turns the slowest customer-facing endpoint on the platform into a single cache
read.

Invalidation is done with model signals rather than by calling a helper at the
end of each write view. A vendor editing their shop must see the change
immediately, and edits arrive from several directions — the storefront editor,
the shop profile form, product create/update, the Django admin, management
commands. Signals catch all of them; a call site in one view catches one.
"""

import logging

from django.core.cache import cache
from django.db.models.signals import post_delete, post_save

logger = logging.getLogger(__name__)

# Bump when the payload shape changes so a deploy cannot serve the previous
# structure to a newer frontend.
CACHE_VERSION = 'v1'

# A backstop only: every known edit path busts the key through a signal, so
# this covers changes made straight in the database.
CACHE_TTL = 180


def storefront_cache_key(shop_pk):
    return f'storefront_{CACHE_VERSION}_{shop_pk}'


def invalidate_storefront(shop_pk):
    """Drop one shop's cached page."""
    if shop_pk:
        cache.delete(storefront_cache_key(shop_pk))


def _invalidate_for_vendor_user(user_id):
    """Products hang off User; the cache is keyed by VendorProfile."""
    if not user_id:
        return
    from users.models import VendorProfile
    shop_pk = (
        VendorProfile.objects
        .filter(user_id=user_id)
        .values_list('pk', flat=True)
        .first()
    )
    invalidate_storefront(shop_pk)


def register_signals():
    """Wire every model whose rows appear on a storefront page.

    Called from ``ProductsConfig.ready()``. Failures are logged rather than
    raised: a cache that misses an invalidation is a stale page for three
    minutes, but an exception here would stop the app from starting.
    """
    try:
        from users.models import (
            VendorBusinessHour, VendorFaq, VendorFollower, VendorGalleryImage,
            VendorHighlight, VendorPolicy, VendorProfile, VendorPromotion,
            VendorSocialLink,
        )
        from .models import Category, Product, ProductImage, VendorReview
    except Exception as exc:                       # pragma: no cover
        logger.warning('storefront cache signals not registered: %s', exc)
        return

    # Rows that carry the VendorProfile directly.
    by_vendor_fk = (
        VendorGalleryImage, VendorFaq, VendorHighlight, VendorBusinessHour,
        VendorPolicy, VendorPromotion, VendorSocialLink, VendorFollower,
        VendorReview,
    )
    for model in by_vendor_fk:
        post_save.connect(_on_vendor_row, sender=model, dispatch_uid=f'sf_save_{model.__name__}')
        post_delete.connect(_on_vendor_row, sender=model, dispatch_uid=f'sf_del_{model.__name__}')

    post_save.connect(_on_profile, sender=VendorProfile, dispatch_uid='sf_save_profile')
    post_delete.connect(_on_profile, sender=VendorProfile, dispatch_uid='sf_del_profile')

    post_save.connect(_on_product, sender=Product, dispatch_uid='sf_save_product')
    post_delete.connect(_on_product, sender=Product, dispatch_uid='sf_del_product')

    post_save.connect(_on_product_image, sender=ProductImage, dispatch_uid='sf_save_pimage')
    post_delete.connect(_on_product_image, sender=ProductImage, dispatch_uid='sf_del_pimage')

    # The category list is cached too, and is read on nearly every page.
    post_save.connect(_on_category, sender=Category, dispatch_uid='cat_save')
    post_delete.connect(_on_category, sender=Category, dispatch_uid='cat_del')


def _on_vendor_row(sender, instance, **kwargs):
    invalidate_storefront(getattr(instance, 'vendor_id', None))


def _on_profile(sender, instance, **kwargs):
    invalidate_storefront(instance.pk)


def _on_product(sender, instance, **kwargs):
    _invalidate_for_vendor_user(getattr(instance, 'vendor_id', None))


def _on_category(sender, instance, **kwargs):
    # Imported lazily: products.views pulls in the serializer graph, which is
    # not importable at app-registry time.
    from .views import invalidate_category_cache
    invalidate_category_cache()


def _on_product_image(sender, instance, **kwargs):
    # An image decides whether its product appears at all — the rails exclude
    # imageless products — so the first upload has to bust the page.
    product = getattr(instance, 'product', None)
    _invalidate_for_vendor_user(getattr(product, 'vendor_id', None) if product else None)
