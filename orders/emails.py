import logging
from decimal import Decimal

from django.conf import settings
from django.core.mail import EmailMultiAlternatives, send_mail
from django.utils.html import escape

from users.handles import shop_url

logger = logging.getLogger(__name__)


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
# New order – one email to the customer, one to the vendor
# ---------------------------------------------------------------------------
#
# Both are sent from here, through Django's mail backend (Resend in
# production), right after an order is created. They used to go through the
# frontend's /api/email route (Nodemailer on a Cloudflare Worker), which is
# not something an order confirmation should depend on.
#
# An order placed on a shop's own website (<handle>.icyuzi.rw/checkout) is
# branded as that shop's: its name in the subject, a link back to its site,
# and the customer's reply goes to the shop.

def _order_vendor(order):
    """(vendor User, VendorProfile or None) — an order holds one shop's items."""
    item = order.order_items.select_related('product__vendor__vendor_profile').first()
    vendor = getattr(getattr(item, 'product', None), 'vendor', None)
    if vendor is None:
        return None, None
    return vendor, getattr(vendor, 'vendor_profile', None)


def _order_lines(order):
    lines = []
    for item in order.order_items.select_related('product').all():
        name = (getattr(item.product, 'name_en', None)
                or getattr(item.product, 'name_rw', None) or 'Product')
        lines.append((name, item.quantity, Decimal(str(item.price))))
    return lines


def _rwf(value):
    return f"{Decimal(str(value or 0)):,.0f} RWF"


def _momo(order):
    # Same payload the API returns to the checkout page, so the email and the
    # "order placed" screen always show the same number and amount.
    from orders.serializers import OrderSerializer
    try:
        return OrderSerializer().get_momo_pay(order)
    except Exception:
        return None


def _customer_phone(order):
    if order.customer:
        return getattr(order.customer, 'phone_number', '') or ''
    return order.guest_phone or ''


def _items_html(lines):
    rows = ''.join(
        f'<tr><td style="padding:8px 0;border-bottom:1px solid #eee">{escape(n)} &times; {q}</td>'
        f'<td style="padding:8px 0;border-bottom:1px solid #eee;text-align:right;white-space:nowrap">'
        f'{_rwf(p * q)}</td></tr>'
        for n, q, p in lines
    )
    return f'<table width="100%" cellspacing="0" cellpadding="0" style="font-size:14px">{rows}</table>'


def _items_text(lines):
    return "\n".join(f"  - {n} x{q}  ({_rwf(p * q)})" for n, q, p in lines) or "  (no items)"


def _html_page(title, body_html, footer):
    return (
        '<div style="background:#f5f6f8;padding:24px 12px;font-family:Arial,Helvetica,sans-serif;color:#111">'
        '<div style="max-width:560px;margin:0 auto;background:#fff;border-radius:12px;padding:28px">'
        f'<h1 style="font-size:20px;margin:0 0 16px">{escape(title)}</h1>'
        f'{body_html}'
        f'<p style="font-size:12px;color:#888;margin:28px 0 0">{footer}</p>'
        '</div></div>'
    )


def _send(subject, text, html, to, reply_to=None):
    to = [addr for addr in dict.fromkeys(a.strip() for a in to if a and a.strip())]
    if not to:
        return False
    msg = EmailMultiAlternatives(
        subject=subject, body=text, from_email=settings.DEFAULT_FROM_EMAIL,
        to=to, reply_to=[r for r in (reply_to or []) if r] or None,
    )
    msg.attach_alternative(html, 'text/html')
    try:
        return msg.send(fail_silently=True) > 0
    except Exception as e:
        logger.warning('[Email] %r to %s failed: %s', subject, to, e)
        return False


def send_order_placed_customer_email(order, shop_website=False):
    """'We received your order' — to the customer, right after checkout."""
    customer_name, customer_email = _get_customer_info(order)
    if not customer_email:
        return False

    vendor, profile = _order_vendor(order)
    shop_name = (getattr(profile, 'shop_name', '') or 'Icyuzi Market') if profile else 'Icyuzi Market'
    handle = getattr(profile, 'handle', '') if profile else ''
    lines = _order_lines(order)
    momo = _momo(order) if order.payment_method == 'pay_now' else None

    if shop_website and handle:
        site = shop_url(handle)
        subject = f"{shop_name}: we received your order #{order.id}"
        footer = f'{escape(shop_name)} &middot; <a href="{escape(site)}" style="color:#888">{escape(site)}</a> &middot; Powered by Icyuzi Market'
        footer_text = f"{shop_name} · {site}\nPowered by Icyuzi Market"
        link_html = f'<p style="margin:20px 0 0"><a href="{escape(site)}" style="color:#111;font-weight:bold">Continue shopping at {escape(shop_name)}</a></p>'
        link_text = f"Continue shopping: {site}"
    else:
        frontend_url = getattr(settings, 'FRONTEND_URL', 'https://www.icyuzi.rw').rstrip('/')
        order_url = f"{frontend_url}/orders/{order.id}"
        subject = f"[Icyuzi] We received your order #{order.id}"
        footer = 'Icyuzi Market &middot; <a href="https://www.icyuzi.rw" style="color:#888">icyuzi.rw</a>'
        footer_text = "— The Icyuzi Team\nhttps://www.icyuzi.rw"
        link_html = f'<p style="margin:20px 0 0"><a href="{escape(order_url)}" style="color:#111;font-weight:bold">View your order</a></p>'
        link_text = f"View your order: {order_url}"

    if momo:
        payee = momo.get('payee_name') or momo.get('account_name') or ''
        number = momo.get('payee_phone') or momo.get('merchant_code') or ''
        pay_html = (
            '<div style="background:#f5f6f8;border-radius:10px;padding:16px;margin:20px 0">'
            '<p style="margin:0 0 8px;font-weight:bold">Pay with Mobile Money (MoMo)</p>'
            f'<p style="margin:0;font-size:14px">Send <b>{_rwf(momo.get("amount"))}</b> to'
            f'{" " + escape(payee) if payee else ""}: <b style="font-family:monospace;font-size:16px">{escape(number)}</b></p>'
            f'<p style="margin:8px 0 0;font-size:13px;color:#555">Or dial <b>{escape(momo.get("ussd", ""))}</b> '
            'on your phone. The shop starts preparing your order once the payment arrives.</p></div>'
        )
        pay_text = (f"PAYMENT — Mobile Money (MoMo)\n  Send {_rwf(momo.get('amount'))} to "
                    f"{payee + ' ' if payee else ''}{number}\n  Or dial {momo.get('ussd', '')}\n")
    else:
        pay_html = ('<div style="background:#f5f6f8;border-radius:10px;padding:16px;margin:20px 0;font-size:14px">'
                    '<b>Pay on delivery.</b> You pay when your order arrives.</div>')
        pay_text = "PAYMENT — Pay on delivery: you pay when your order arrives.\n"

    body_html = (
        f'<p style="font-size:15px;margin:0 0 4px">Hello {escape(customer_name)},</p>'
        f'<p style="font-size:15px;margin:0 0 16px">Thank you! <b>{escape(shop_name)}</b> has received your '
        f'order <b>#{order.id}</b> and will contact you to confirm it.</p>'
        f'{_items_html(lines)}'
        f'<p style="font-size:16px;font-weight:bold;text-align:right;margin:12px 0 0">Total: {_rwf(order.total_amount)}</p>'
        f'{pay_html}'
        f'<p style="font-size:14px;margin:0"><b>Delivery to:</b> {escape(order.shipping_address or "N/A")}</p>'
        f'{link_html}'
    )
    text = (
        f"Hello {customer_name},\n\n"
        f"Thank you! {shop_name} has received your order #{order.id} and will contact you to confirm it.\n\n"
        f"ITEMS\n{_items_text(lines)}\n\nTotal: {_rwf(order.total_amount)}\n\n"
        f"{pay_text}\nDelivery to: {order.shipping_address or 'N/A'}\n\n{link_text}\n\n{footer_text}\n"
    )
    reply_to = []
    if shop_website and profile is not None:
        reply_to = [getattr(profile, 'email_public', '') or getattr(vendor, 'email', '')]
    return _send(subject, text, _html_page(f"Order #{order.id} received", body_html, footer),
                 [customer_email], reply_to=reply_to)


def send_new_order_vendor_email(order, shop_website=False):
    """'You have a new order' — to the shop that has to fulfil it."""
    vendor, profile = _order_vendor(order)
    if vendor is None:
        return False
    recipients = [vendor.email or (getattr(profile, 'email_public', '') if profile else '')]
    shop_name = (getattr(profile, 'shop_name', '') or 'Vendor') if profile else 'Vendor'

    customer_name, customer_email = _get_customer_info(order)
    phone = _customer_phone(order)
    lines = _order_lines(order)
    frontend_url = getattr(settings, 'FRONTEND_URL', 'https://www.icyuzi.rw').rstrip('/')
    order_url = f"{frontend_url}/dashboard/vendor/orders/{order.id}"
    channel = 'your website' if shop_website else 'Icyuzi Market'
    if shop_website and profile is not None and getattr(profile, 'handle', ''):
        channel = f"your website ({shop_url(profile.handle)})"
    payment = ('Mobile Money (MoMo) — the customer was asked to send the payment to your MoMo number'
               if order.payment_method == 'pay_now' else 'Pay on delivery — collect the payment on delivery')

    subject = f"New order #{order.id} — {_rwf(order.total_amount)}"
    contact_rows = ''.join(
        f'<tr><td style="padding:3px 12px 3px 0;color:#666">{k}</td><td style="padding:3px 0">{escape(v)}</td></tr>'
        for k, v in (('Customer', customer_name), ('Phone', phone or 'N/A'),
                     ('Email', customer_email or 'N/A'), ('Deliver to', order.shipping_address or 'N/A'),
                     ('Payment', payment))
    )
    body_html = (
        f'<p style="font-size:15px;margin:0 0 16px">Hello {escape(shop_name)}, you have a new order on '
        f'{escape(channel)}.</p>'
        f'<table cellspacing="0" cellpadding="0" style="font-size:14px;margin:0 0 16px">{contact_rows}</table>'
        f'{_items_html(lines)}'
        f'<p style="font-size:16px;font-weight:bold;text-align:right;margin:12px 0 20px">Total: {_rwf(order.total_amount)}</p>'
        f'<p style="margin:0"><a href="{escape(order_url)}" style="display:inline-block;background:#111;color:#fff;'
        f'text-decoration:none;padding:12px 20px;border-radius:8px;font-weight:bold">Open the order</a></p>'
        '<p style="font-size:13px;color:#555;margin:16px 0 0">Contact the customer to confirm the order and delivery.</p>'
    )
    text = (
        f"Hello {shop_name},\n\nYou have a new order on {channel}.\n\n"
        f"Order       : #{order.id}\nCustomer    : {customer_name}\nPhone       : {phone or 'N/A'}\n"
        f"Email       : {customer_email or 'N/A'}\nDeliver to  : {order.shipping_address or 'N/A'}\n"
        f"Payment     : {payment}\n\nITEMS\n{_items_text(lines)}\n\nTotal: {_rwf(order.total_amount)}\n\n"
        f"Open the order: {order_url}\n\n— Icyuzi Market\n"
    )
    return _send(subject, text,
                 _html_page(f"New order #{order.id}", body_html, 'Icyuzi Market &middot; icyuzi.rw'),
                 recipients, reply_to=[customer_email])


def send_order_placed_emails(order, shop_website=False):
    """Both new-order emails. Run off the request thread by the order view."""
    send_order_placed_customer_email(order, shop_website=shop_website)
    send_new_order_vendor_email(order, shop_website=shop_website)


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
