"""
Signal handlers that funnel marketplace events into UserBehaviorEvent
so the AI assistant's personalisation re-ranker has a single normalised
log to query.

Wired in chat.apps.ChatConfig.ready().
"""
import logging

from django.db.models.signals import post_save
from django.dispatch import receiver

logger = logging.getLogger(__name__)


def _log_event(user, event, *, product=None, query=''):
    """Best-effort writer — never raises into the caller. Authenticated users
    only; anonymous events would create FK violations and are useless for
    personalisation anyway.
    """
    if not user or not getattr(user, 'is_authenticated', False) and not getattr(user, 'pk', None):
        return
    try:
        from .models import UserBehaviorEvent
        UserBehaviorEvent.objects.create(
            user=user,
            event=event,
            product=product,
            query=(query or '')[:255],
        )
    except Exception as exc:
        logger.warning('UserBehaviorEvent log failed (%s, %s): %s', event, product, exc)


def _connect_signals():
    """Late-bound to avoid AppRegistryNotReady at import time."""
    try:
        from likes.models import ProductLike
    except Exception:
        ProductLike = None

    try:
        from orders.models import OrderItem
    except Exception:
        OrderItem = None

    if ProductLike is not None:
        @receiver(post_save, sender=ProductLike, dispatch_uid='chat.like_event')
        def _on_like_created(sender, instance, created, **kwargs):
            if not created:
                return
            _log_event(instance.user, 'like', product=instance.product)

    if OrderItem is not None:
        @receiver(post_save, sender=OrderItem, dispatch_uid='chat.order_event')
        def _on_order_item_created(sender, instance, created, **kwargs):
            if not created:
                return
            order = getattr(instance, 'order', None)
            customer = getattr(order, 'customer', None) if order else None
            if not customer:
                return  # guest checkout — nothing to personalise from
            _log_event(customer, 'order', product=instance.product)
