from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from delivery.models import DeliveryDriver
from orders.models import Order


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
            title='Driver Online',
            message=f'{driver_name} is now online and available for deliveries.',
        )
        for admin in admins
    ])


@receiver(post_save, sender=Order)
def notify_vendor_whatsapp_order(sender, instance, created, **kwargs):
    """Notify vendor(s) when a WhatsApp order is created for their products."""
    if not created or instance.order_source != 'WHATSAPP':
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
        guest = instance.guest_name or 'A customer'
        Notification.objects.bulk_create([
            Notification(
                recipient=vendor,
                title='New WhatsApp Order',
                message=(
                    f'{guest} placed a WhatsApp order (#{instance.id}) '
                    f'worth {instance.total_amount} RWF.'
                ),
                link=f'/orders/{instance.id}',
            )
            for vendor in vendors
        ])

    transaction.on_commit(_send)
