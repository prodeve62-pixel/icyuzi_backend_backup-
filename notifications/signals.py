"""
Notification fan-out signal handlers.

Every event that should reach a user's notification bell is mirrored
into a `Notification` row here. The Flutter app polls
`GET /api/notifications/` and triggers a local device notification for
each new unread row, so every signal below MUST produce a row — there
is no push channel yet, the in-app list is the channel.

Design notes:
  * Hooks use `transaction.on_commit` so a failed save during the same
    request never leaves an orphaned notification pointing at a row
    that was rolled back.
  * Each handler is wrapped so an unexpected exception silently logs and
    does NOT break the originating write. A failed notification must
    never abort the order/booking/subscription save.
  * `link` is always an in-app path the mobile app's deep-link router
    understands ('/orders/<id>', '/bookings/<id>', '/subscription').
"""

import logging

from django.db import transaction
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from delivery.models import DeliveryDriver
from orders.models import Order

log = logging.getLogger(__name__)


def _safe_send(fn):
    """Wrap an on_commit callable so it never raises into request scope."""
    def _wrapped():
        try:
            fn()
        except Exception:
            log.exception('[notifications] handler failed')
    return _wrapped


# ──────────────────────────────────────────────────────────────────────
# Driver online
# ──────────────────────────────────────────────────────────────────────

@receiver(post_save, sender=DeliveryDriver)
def notify_admins_driver_online(sender, instance, update_fields, **kwargs):
    """Notify all ADMIN users when a driver goes online."""
    if update_fields is None or 'is_online' not in update_fields:
        return
    if not instance.is_online:
        return

    from django.contrib.auth import get_user_model
    from .models import Notification

    User = get_user_model()
    driver_name = instance.user.get_full_name() or instance.user.username
    admins = User.objects.filter(role='ADMIN')
    Notification.objects.bulk_create([
        Notification(
            recipient=admin,
            notification_type='SYSTEM',
            title='Driver Online',
            message=f'{driver_name} is now online and available for deliveries.',
        )
        for admin in admins
    ])


# ──────────────────────────────────────────────────────────────────────
# Order: created → vendor notified
# ──────────────────────────────────────────────────────────────────────

@receiver(post_save, sender=Order)
def notify_vendor_new_order(sender, instance, created, **kwargs):
    """
    NEW_ORDER_VENDOR — fires when any order is created.
    Notifies every vendor whose products appear in the order.

    For pay_now orders that arrive with a payment_reference set, also
    enqueue a second notification calling that out so the vendor knows
    they need to verify a MoMo receipt before confirming.
    """
    if not created:
        return

    def _send():
        from django.contrib.auth import get_user_model
        from orders.models import OrderItem
        from .models import Notification

        vendor_ids = (
            OrderItem.objects
            .filter(order=instance)
            .values_list('product__vendor_id', flat=True)
            .distinct()
        )
        if not vendor_ids:
            return

        User = get_user_model()
        vendors = User.objects.filter(pk__in=vendor_ids)
        buyer = (
            instance.customer.get_full_name() or instance.customer.username
            if instance.customer_id else instance.guest_name or 'A customer'
        )
        Notification.objects.bulk_create([
            Notification(
                recipient=vendor,
                notification_type='NEW_ORDER_VENDOR',
                title='New Order Received',
                message=(
                    f'{buyer} placed order #{instance.id} '
                    f'worth {instance.total_amount:,.0f} RWF.'
                ),
                link=f'/orders/{instance.id}',
            )
            for vendor in vendors
        ])

        # Pay-now flow: the buyer has already sent MoMo to the vendor and
        # included a payment_reference. Surface it as a separate
        # "verify payment" alert so the vendor can confirm receipt.
        is_pay_now = (instance.payment_method or '').lower() == 'pay_now'
        ref = (instance.payment_reference or '').strip()
        if is_pay_now and ref:
            Notification.objects.bulk_create([
                Notification(
                    recipient=vendor,
                    notification_type='SYSTEM',
                    title='Payment Submitted',
                    message=(
                        f'Buyer submitted MoMo reference {ref} '
                        f'for order #{instance.id}. Please verify and confirm.'
                    ),
                    link=f'/orders/{instance.id}',
                )
                for vendor in vendors
            ])

    transaction.on_commit(_safe_send(_send))


# ──────────────────────────────────────────────────────────────────────
# Order: status / payment_status change → customer notified
# ──────────────────────────────────────────────────────────────────────

_ORDER_STATUS_PREV = {}


@receiver(pre_save, sender=Order)
def _stash_previous_order_state(sender, instance, **kwargs):
    """Remember the row's prior status + payment_status so the post_save
    handler can fire on real transitions only — without two extra DB
    reads per save."""
    if not instance.pk:
        return
    try:
        prior = Order.objects.only('status', 'payment_status').get(pk=instance.pk)
        _ORDER_STATUS_PREV[instance.pk] = (prior.status, prior.payment_status)
    except Order.DoesNotExist:
        pass


@receiver(post_save, sender=Order)
def notify_customer_order_status_change(sender, instance, created, **kwargs):
    """
    ORDER_UPDATE — fires when an existing order's status or payment_status
    changes. Notifies the buyer (authenticated customer only — guests
    have no account inbox).
    """
    if created:
        # Pop any stashed value so the next save sees a clean slate.
        _ORDER_STATUS_PREV.pop(instance.pk, None)
        return

    prev = _ORDER_STATUS_PREV.pop(instance.pk, None)
    if prev is None:
        return
    prev_status, prev_payment_status = prev

    def _send():
        from .models import Notification

        if not instance.customer_id:
            return

        rows = []

        status_labels = {
            'CONFIRMED':  'Your order has been confirmed',
            'PROCESSING': 'Your order is being processed',
            'SHIPPED':    'Your order has been shipped',
            'DELIVERED':  'Your order has been delivered',
            'CANCELLED':  'Your order has been cancelled',
        }
        if instance.status != prev_status and instance.status in status_labels:
            rows.append(Notification(
                recipient_id=instance.customer_id,
                notification_type='ORDER_UPDATE',
                title=status_labels[instance.status],
                message=f'Order #{instance.id} is now {instance.status}.',
                link=f'/orders/{instance.id}',
            ))

        payment_labels = {
            'PAID':   'Payment confirmed',
            'FAILED': 'Payment failed',
        }
        if (instance.payment_status != prev_payment_status
                and instance.payment_status in payment_labels):
            rows.append(Notification(
                recipient_id=instance.customer_id,
                notification_type='ORDER_UPDATE',
                title=payment_labels[instance.payment_status],
                message=(
                    f'Payment for order #{instance.id} is '
                    f'now {instance.payment_status}.'
                ),
                link=f'/orders/{instance.id}',
            ))

        if rows:
            Notification.objects.bulk_create(rows)

    transaction.on_commit(_safe_send(_send))


# ──────────────────────────────────────────────────────────────────────
# Service booking: created + status changes
# ──────────────────────────────────────────────────────────────────────

# Imported lazily so the bookings app doesn't have to be installed for
# notifications.signals to import (signals.py is loaded by app config).
try:
    from bookings.models import ServiceBooking  # noqa: F401
    _BOOKINGS_AVAILABLE = True
except Exception:
    _BOOKINGS_AVAILABLE = False


if _BOOKINGS_AVAILABLE:
    from bookings.models import ServiceBooking as _SB

    _BOOKING_STATUS_PREV = {}

    @receiver(pre_save, sender=_SB)
    def _stash_previous_booking_state(sender, instance, **kwargs):
        if not instance.pk:
            return
        try:
            prior = _SB.objects.only('status').get(pk=instance.pk)
            _BOOKING_STATUS_PREV[instance.pk] = prior.status
        except _SB.DoesNotExist:
            pass

    @receiver(post_save, sender=_SB)
    def notify_booking_event(sender, instance, created, **kwargs):
        """
        On create: notify the vendor of the incoming booking.
        On status change: notify the customer (and vendor on customer
        cancellations).
        """
        if created:
            def _send_new():
                from .models import Notification
                if not instance.vendor_id:
                    return
                who = (
                    instance.customer.get_full_name()
                    or instance.customer.username
                    if instance.customer_id
                    else instance.guest_name or 'A customer'
                )
                product_name = getattr(instance.product, 'name_en', None) or 'a service'
                Notification.objects.create(
                    recipient_id=instance.vendor_id,
                    notification_type='SYSTEM',
                    title='New Booking Request',
                    message=(
                        f'{who} requested {product_name} '
                        f'(booking #{instance.id}).'
                    ),
                    link=f'/bookings/{instance.id}',
                )
            transaction.on_commit(_safe_send(_send_new))
            _BOOKING_STATUS_PREV.pop(instance.pk, None)
            return

        prev_status = _BOOKING_STATUS_PREV.pop(instance.pk, None)
        if prev_status is None or prev_status == instance.status:
            return

        def _send_status():
            from .models import Notification

            customer_labels = {
                _SB.STATUS_CONFIRMED:   'Your booking was confirmed',
                _SB.STATUS_REJECTED:    'Your booking was declined',
                _SB.STATUS_IN_PROGRESS: 'Your booking is in progress',
                _SB.STATUS_COMPLETED:   'Your booking is complete',
                _SB.STATUS_CANCELLED:   'Your booking was cancelled',
            }
            rows = []
            if instance.customer_id and instance.status in customer_labels:
                rows.append(Notification(
                    recipient_id=instance.customer_id,
                    notification_type='SYSTEM',
                    title=customer_labels[instance.status],
                    message=(
                        f'Booking #{instance.id} is now {instance.status}.'
                    ),
                    link=f'/bookings/{instance.id}',
                ))
            # Tell the vendor when the customer cancels.
            if (instance.status == _SB.STATUS_CANCELLED
                    and instance.vendor_id
                    and instance.vendor_id != instance.customer_id):
                rows.append(Notification(
                    recipient_id=instance.vendor_id,
                    notification_type='SYSTEM',
                    title='Booking Cancelled',
                    message=f'Booking #{instance.id} was cancelled.',
                    link=f'/bookings/{instance.id}',
                ))
            if rows:
                Notification.objects.bulk_create(rows)

        transaction.on_commit(_safe_send(_send_status))


# ──────────────────────────────────────────────────────────────────────
# Subscription: APPROVED / REJECTED → vendor notified
# ──────────────────────────────────────────────────────────────────────

try:
    from users.models import VendorSubscription  # noqa: F401
    _SUBS_AVAILABLE = True
except Exception:
    _SUBS_AVAILABLE = False


if _SUBS_AVAILABLE:
    from users.models import VendorSubscription as _VS

    _SUB_STATUS_PREV = {}

    @receiver(pre_save, sender=_VS)
    def _stash_previous_sub_state(sender, instance, **kwargs):
        if not instance.pk:
            return
        try:
            prior = _VS.objects.only('status').get(pk=instance.pk)
            _SUB_STATUS_PREV[instance.pk] = prior.status
        except _VS.DoesNotExist:
            pass

    @receiver(post_save, sender=_VS)
    def notify_subscription_status_change(sender, instance, created, **kwargs):
        # On a freshly-created PENDING subscription, no notification yet —
        # admin still has to review. We notify when the status changes.
        if created:
            _SUB_STATUS_PREV.pop(instance.pk, None)
            return

        prev = _SUB_STATUS_PREV.pop(instance.pk, None)
        if prev is None or prev == instance.status:
            return

        def _send():
            from .models import Notification

            vp = getattr(instance, 'vendor', None)
            if not vp:
                return
            user_id = getattr(vp, 'user_id', None)
            if not user_id:
                return

            if instance.status == 'APPROVED':
                title = 'Subscription approved'
                message = (
                    f'Your {instance.get_package_display()} subscription is '
                    f'now active. Welcome aboard!'
                )
            elif instance.status == 'REJECTED':
                title = 'Subscription rejected'
                message = (
                    'Your subscription payment could not be verified. '
                    'Please check your reference and resubmit.'
                )
            else:
                return

            Notification.objects.create(
                recipient_id=user_id,
                notification_type='SYSTEM',
                title=title,
                message=message,
                link='/dashboard/vendor/subscription',
            )

        transaction.on_commit(_safe_send(_send))
