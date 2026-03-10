from django.core.mail import send_mail
from django.conf import settings


def _get_order_items_text(order):
    """Return a plain-text summary of order items."""
    lines = []
    for item in order.order_items.select_related('product').all():
        name = getattr(item.product, 'name_en', None) or getattr(item.product, 'name_rw', None) or 'Product'
        lines.append(f"  - {name} x{item.quantity}  ({item.price:,.0f} RWF each)")
    return "\n".join(lines) if lines else "  (no items)"


def _get_customer_info(order):
    """Return (name, email) for the order's customer or guest."""
    if order.customer:
        name = order.customer.get_full_name() or order.customer.username
        email = order.customer.email
    else:
        name = order.guest_name or "Guest"
        email = order.guest_email
    return name, email


# ---------------------------------------------------------------------------
# Vendor notification – new order received
# ---------------------------------------------------------------------------

def send_new_order_vendor_email(order):
    """
    Send an email to every vendor whose products appear in *order*.
    Called right after an order is created.
    """
    # Collect unique vendors from order items
    vendors = {}
    for item in order.order_items.select_related('product__vendor__vendor_profile').all():
        vendor_user = getattr(item.product, 'vendor', None)
        if vendor_user and vendor_user.email and vendor_user.id not in vendors:
            vendors[vendor_user.id] = vendor_user

    if not vendors:
        return

    customer_name, customer_email = _get_customer_info(order)
    items_text = _get_order_items_text(order)
    frontend_url = getattr(settings, 'FRONTEND_URL', 'https://www.icyuzi.rw')
    order_url = f"{frontend_url}/vendor/orders/{order.id}"

    subject = f"[Icyuzi] New Order #{order.id} Received"
    message_template = (
        "Hello {shop_name},\n\n"
        "You have received a new order on Icyuzi!\n\n"
        "ORDER DETAILS\n"
        "─────────────────────────────\n"
        "Order ID      : #{order_id}\n"
        "Customer      : {customer_name}\n"
        "Customer Email: {customer_email}\n"
        "Customer Phone: {customer_phone}\n"
        "Payment Method: {payment_method}\n"
        "Shipping To   : {shipping_address}\n"
        "Total Amount  : {total_amount:,.0f} RWF\n\n"
        "ITEMS ORDERED\n"
        "─────────────────────────────\n"
        "{items}\n\n"
        "Please log in to your dashboard to manage this order:\n"
        "{order_url}\n\n"
        "— The Icyuzi Team\n"
        "https://www.icyuzi.rw\n"
    )

    customer_phone = ""
    if order.customer:
        customer_phone = getattr(order.customer, 'phone_number', '') or ''
    elif order.guest_phone:
        customer_phone = order.guest_phone

    for vendor_user in vendors.values():
        shop_name = "Vendor"
        try:
            shop_name = vendor_user.vendor_profile.shop_name or "Vendor"
        except Exception:
            pass

        message = message_template.format(
            shop_name=shop_name,
            order_id=order.id,
            customer_name=customer_name,
            customer_email=customer_email or "N/A",
            customer_phone=customer_phone or "N/A",
            payment_method=order.get_payment_method_display(),
            shipping_address=order.shipping_address or "N/A",
            total_amount=order.total_amount,
            items=items_text,
            order_url=order_url,
        )

        try:
            send_mail(
                subject=subject,
                message=message,
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[vendor_user.email],
                fail_silently=True,
            )
        except Exception as e:
            print(f"[Email] Failed to send new-order email to vendor {vendor_user.email}: {e}")


# ---------------------------------------------------------------------------
# Customer confirmation – order confirmed by vendor
# ---------------------------------------------------------------------------

def send_order_confirmed_customer_email(order):
    """
    Send a confirmation email to the customer when an order status
    changes to CONFIRMED.
    """
    customer_name, customer_email = _get_customer_info(order)

    if not customer_email:
        return

    items_text = _get_order_items_text(order)
    frontend_url = getattr(settings, 'FRONTEND_URL', 'https://www.icyuzi.rw')
    order_url = f"{frontend_url}/orders/{order.id}"

    subject = f"[Icyuzi] Your Order #{order.id} Has Been Confirmed!"
    message = (
        f"Hello {customer_name},\n\n"
        f"Great news! Your order on Icyuzi has been confirmed by the vendor.\n\n"
        f"ORDER DETAILS\n"
        f"─────────────────────────────\n"
        f"Order ID      : #{order.id}\n"
        f"Status        : Confirmed\n"
        f"Payment Method: {order.get_payment_method_display()}\n"
        f"Shipping To   : {order.shipping_address or 'N/A'}\n"
        f"Total Amount  : {order.total_amount:,.0f} RWF\n\n"
        f"ITEMS\n"
        f"─────────────────────────────\n"
        f"{items_text}\n\n"
        f"You can track your order here:\n"
        f"{order_url}\n\n"
        f"Thank you for shopping with Icyuzi!\n\n"
        f"— The Icyuzi Team\n"
        f"https://www.icyuzi.rw\n"
    )

    try:
        send_mail(
            subject=subject,
            message=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[customer_email],
            fail_silently=True,
        )
    except Exception as e:
        print(f"[Email] Failed to send confirmation email to customer {customer_email}: {e}")
