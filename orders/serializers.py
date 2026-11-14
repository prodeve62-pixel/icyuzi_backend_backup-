from rest_framework import serializers
from decimal import Decimal
from .models import Order, OrderItem, OrderMessage, OrderStatusHistory
from products.models import Product
from config.image_utils import safe_image_url

class OrderItemSerializer(serializers.ModelSerializer):
    product_name = serializers.SerializerMethodField()
    product_name_en = serializers.SerializerMethodField()
    product_name_rw = serializers.SerializerMethodField()
    product_image = serializers.SerializerMethodField()
    vendor_shop_name = serializers.SerializerMethodField()
    vendor_payment_phone = serializers.SerializerMethodField()
    vendor_payment_name = serializers.SerializerMethodField()
    vendor_whatsapp_number = serializers.SerializerMethodField()
    vendor_phone_number = serializers.SerializerMethodField()
    product_id = serializers.IntegerField(write_only=True)
    product = serializers.PrimaryKeyRelatedField(read_only=True)
    unit_price = serializers.DecimalField(source='price', max_digits=10, decimal_places=2, read_only=True)

    class Meta:
        model = OrderItem
        fields = [
            'id', 'product', 'product_id', 'product_name', 'product_name_en', 'product_name_rw',
            'product_image', 'vendor_shop_name', 'vendor_payment_phone', 'vendor_payment_name',
            'vendor_whatsapp_number', 'vendor_phone_number',
            'quantity', 'price', 'unit_price'
        ]
        read_only_fields = [
            'price', 'unit_price', 'product', 'product_name', 'product_name_en', 'product_name_rw',
            'product_image', 'vendor_shop_name', 'vendor_payment_phone', 'vendor_payment_name',
            'vendor_whatsapp_number', 'vendor_phone_number'
        ]

    def get_product_name(self, obj):
        """Get product name in English - safely handle null product"""
        try:
            if not obj:
                return 'Unknown Product'
            if not hasattr(obj, 'product') or obj.product is None:
                return 'Unknown Product'
            
            name = getattr(obj.product, 'name_en', None) or getattr(obj.product, 'name_rw', None)
            return name or 'Unknown Product'
        except Exception as e:
            print(f"Error getting product name: {e}")
            return 'Unknown Product'

    def get_product_name_en(self, obj):
        """Get product name in English"""
        try:
            if not obj or not hasattr(obj, 'product') or obj.product is None:
                return 'Unknown Product'
            return getattr(obj.product, 'name_en', None) or 'Unknown Product'
        except Exception as e:
            print(f"Error getting product name EN: {e}")
            return 'Unknown Product'

    def get_product_name_rw(self, obj):
        """Get product name in Kinyarwanda"""
        try:
            if not obj or not hasattr(obj, 'product') or obj.product is None:
                return 'Unknown Product'
            return getattr(obj.product, 'name_rw', None) or 'Unknown Product'
        except Exception as e:
            print(f"Error getting product name RW: {e}")
            return 'Unknown Product'

    def get_product_image(self, obj):
        """Get product main image URL, using the prefetch cache to avoid extra queries."""
        try:
            if not obj or not obj.product:
                return None
            # .all() reads from the prefetch_related cache; .filter() would bypass it
            images = list(obj.product.images.all())
            if not images:
                return None
            image_obj = next((img for img in images if img.is_main), images[0])
            if not image_obj.image:
                return None
            img_ts = getattr(image_obj, 'created_at', None) or obj.product.created_at
            return safe_image_url(image_obj.image, self.context.get('request'), created_at=img_ts)
        except Exception:
            return None

    def get_vendor_shop_name(self, obj):
        """Get vendor shop name"""
        try:
            if not obj or not hasattr(obj, 'product') or obj.product is None:
                return 'Unknown Vendor'
            
            product = obj.product
            vendor = getattr(product, 'vendor', None)
            
            if not vendor:
                return 'Unknown Vendor'
            
            vendor_profile = getattr(vendor, 'vendor_profile', None)
            if vendor_profile:
                shop_name = getattr(vendor_profile, 'shop_name', None)
                return shop_name or 'Unknown Vendor'
            
            return 'Unknown Vendor'
        except Exception as e:
            print(f"Error getting vendor shop name: {e}")
            return 'Unknown Vendor'

    def get_vendor_payment_phone(self, obj):
        """Get vendor MoMo payment phone"""
        try:
            if not obj or not hasattr(obj, 'product') or obj.product is None:
                return ''
            product = obj.product
            vendor = getattr(product, 'vendor', None)
            if not vendor:
                return ''
            vendor_profile = getattr(vendor, 'vendor_profile', None)
            if vendor_profile:
                return getattr(vendor_profile, 'payment_phone', None) or ''
            return ''
        except Exception as e:
            print(f"Error getting vendor payment phone: {e}")
            return ''

    def get_vendor_payment_name(self, obj):
        """Get vendor MoMo account name"""
        try:
            if not obj or not hasattr(obj, 'product') or obj.product is None:
                return ''
            product = obj.product
            vendor = getattr(product, 'vendor', None)
            if not vendor:
                return ''
            vendor_profile = getattr(vendor, 'vendor_profile', None)
            if vendor_profile:
                return getattr(vendor_profile, 'payment_name', None) or ''
            return ''
        except Exception as e:
            print(f"Error getting vendor payment name: {e}")
            return ''

    def get_vendor_whatsapp_number(self, obj):
        """Vendor WhatsApp number so the customer can contact the shop after ordering."""
        try:
            vendor = getattr(getattr(obj, 'product', None), 'vendor', None)
            vendor_profile = getattr(vendor, 'vendor_profile', None)
            if vendor_profile:
                return (getattr(vendor_profile, 'whatsapp_number', None)
                        or getattr(vendor_profile, 'phone_number', None)
                        or getattr(vendor, 'phone_number', None) or '')
            return getattr(vendor, 'phone_number', None) or ''
        except Exception as e:
            print(f"Error getting vendor whatsapp number: {e}")
            return ''

    def get_vendor_phone_number(self, obj):
        """Vendor contact phone (fallback for WhatsApp)."""
        try:
            vendor = getattr(getattr(obj, 'product', None), 'vendor', None)
            vendor_profile = getattr(vendor, 'vendor_profile', None)
            if vendor_profile:
                return (getattr(vendor_profile, 'phone_number', None)
                        or getattr(vendor, 'phone_number', None) or '')
            return getattr(vendor, 'phone_number', None) or ''
        except Exception as e:
            print(f"Error getting vendor phone number: {e}")
            return ''

class GuestCustomerSerializer(serializers.Serializer):
    """Serializer for guest customer information"""
    name = serializers.CharField(max_length=255, required=True)
    email = serializers.EmailField(required=False, allow_blank=True)
    phone = serializers.CharField(max_length=15, required=False, allow_blank=True)

class OrderSerializer(serializers.ModelSerializer):
    items = OrderItemSerializer(source='order_items', many=True, read_only=True)
    # `items_write` is the canonical write key. We also accept the friendlier
    # `items` key on input — many clients (including the Flutter mobile app)
    # send the cart as `items` because the read-side calls it that. Both
    # shapes are normalised in to_internal_value() below.
    items_write = OrderItemSerializer(many=True, write_only=True, required=False)
    customer_name = serializers.SerializerMethodField()
    customer_email = serializers.SerializerMethodField()
    customer_phone = serializers.SerializerMethodField()
    payment_method_display = serializers.SerializerMethodField()
    payment_status_display = serializers.SerializerMethodField()
    guest_customer = GuestCustomerSerializer(write_only=True, required=False)
    # Distinguishes a guest order (no authenticated user) from a registered
    # customer order. The admin orders page uses this to render different
    # rows: WhatsApp / guest orders are leads (no payment captured, partial
    # contact info), system orders are full checkout flows.
    is_guest_order = serializers.SerializerMethodField()
    # Channel the order came in through:
    #   WEBSITE  — standard cart + checkout flow
    #   WHATSAPP — quick "order on WhatsApp" button (track-whatsapp endpoint)
    #   MANUAL   — admin-created order
    # Surfaced read-only so the admin UI can group / filter by source.
    order_source = serializers.CharField(read_only=True)
    # Where checkout happened. `shop_website` = the shop's own site
    # (<handle>.icyuzi.rw/checkout), where the vendor decides whether cash on
    # delivery is offered. The browser's Origin header is checked too, so a
    # website order can't dodge the rule by leaving this out.
    checkout_channel = serializers.ChoiceField(
        choices=(('marketplace', 'Marketplace'), ('shop_website', 'Shop website')),
        write_only=True, required=False,
    )
    # MoMo Pay payload returned only when payment_method=='pay_now', so the
    # mobile app can open the dialer with the pre-filled USSD code (no card
    # gateway yet — vendors collect via MTN MoMo Pay merchant 99470).
    momo_pay = serializers.SerializerMethodField()
    # Subscription-lock flags. When the order's vendor has an expired
    # subscription and the caller is that vendor (not an admin), the
    # customer's identity, contact info, and shipping address are
    # redacted in to_representation() and is_locked flips True so the
    # client can render a "Subscribe to unlock" prompt instead.
    is_locked = serializers.SerializerMethodField()
    lock_reason = serializers.SerializerMethodField()

    class Meta:
        model = Order
        fields = [
            'id', 'customer_name', 'customer_email', 'customer_phone',
            'status', 'total_amount', 'shipping_cost', 'shipping_address',
            'payment_method', 'payment_method_display', 'payment_status',
            'payment_status_display', 'payment_phone', 'payment_reference',
            'created_at', 'updated_at', 'items',
            'items_write', 'guest_customer', 'checkout_channel',
            # New: source + guest-flag for the admin UI
            'order_source', 'is_guest_order',
            'guest_name', 'guest_email', 'guest_phone',
            'momo_pay',
            'is_locked', 'lock_reason',
            'destination_latitude', 'destination_longitude',
            'payment_proof',
        ]
        read_only_fields = [
            'id', 'customer_name', 'customer_email', 'customer_phone',
            'total_amount', 'created_at', 'updated_at', 'items',
            'order_source', 'is_guest_order',
            'guest_name', 'guest_email', 'guest_phone',
            'momo_pay', 'is_locked', 'lock_reason',
        ]

    # ── Subscription-lock helpers ──────────────────────────────────
    def _vendor_subscription_expired(self, obj):
        """True iff the order's vendor has a lapsed paid subscription.

        Trial / unapproved vendors return False — they shouldn't be
        treated as 'expired' (they haven't paid yet, but they're
        legitimately on the free trial). Only fires for shops that
        previously paid and whose expiry date is in the past.
        """
        try:
            from django.utils import timezone
            vendor = self._order_vendor_profile(obj)
            if vendor is None:
                return False
            if not vendor.is_approved:
                return False
            today = timezone.now().date()
            return not (vendor.subscription_expiry and vendor.subscription_expiry >= today)
        except Exception:
            return False

    def _order_vendor_profile(self, obj):
        """Walk the order's first item to the vendor's VendorProfile.

        Orders carry vendors at the OrderItem level (multi-vendor cart
        support), but the redaction logic only needs *a* vendor. The
        request user is already restricted to their own orders by
        OrderViewSet.get_queryset, so any item's vendor is the caller.
        """
        try:
            item = obj.order_items.select_related('vendor__vendor_profile').first()
            return getattr(item.vendor, 'vendor_profile', None) if item and item.vendor else None
        except Exception:
            return None

    def _viewer_is_owning_vendor(self, obj):
        """True when the caller IS the expired vendor (not an admin)."""
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser or (getattr(user, 'role', '') or '').upper() == 'ADMIN':
            return False
        try:
            item = obj.order_items.first()
            return bool(item and item.vendor_id == user.id)
        except Exception:
            return False

    def get_is_locked(self, obj):
        return bool(
            self._viewer_is_owning_vendor(obj)
            and self._vendor_subscription_expired(obj)
        )

    def get_lock_reason(self, obj):
        if self.get_is_locked(obj):
            return 'SUBSCRIPTION_EXPIRED'
        return None

    def to_representation(self, obj):
        """Redact customer PII for vendors whose subscription has lapsed.

        Once locked, the vendor sees the order exists (so they know they
        have unread business waiting) plus the totals and items, but
        every piece of customer identity / contact info is blanked. The
        client renders a 'Renew to unlock' CTA based on is_locked +
        lock_reason instead of the customer card.
        """
        data = super().to_representation(obj)
        if data.get('is_locked'):
            redacted = '••• Subscribe to view •••'
            for field in ('customer_name', 'customer_email', 'customer_phone',
                          'shipping_address', 'payment_phone',
                          'guest_name', 'guest_email', 'guest_phone'):
                if data.get(field):
                    data[field] = redacted
        return data

    def get_momo_pay(self, obj):
        """Return MoMo payload for 'pay_now' orders so the mobile app can
        prefill the dialer / display the vendor's MoMo number.

        Money flows vendor-to-buyer: the buyer pays the vendor's personal
        MoMo number, not a platform code. We surface the vendor's own
        payment_phone (set on VendorProfile) plus a 'momo open' deep link
        so the app can hand the user off without the buyer having to copy
        a number. Falls back to the platform merchant code only when the
        vendor has no payment details set (so the request never silently
        returns nothing for a pay_now order that has a real total).
        """
        try:
            if (obj.payment_method or '').lower() != 'pay_now':
                return None
            amount = int(round(float(obj.total_amount or 0)))
            if amount <= 0:
                return None

            # Walk the items to find the vendor's payment details. All
            # items on a single order belong to one vendor (single-vendor
            # rule enforced in create()), so the first item is enough.
            vendor_phone = ''
            vendor_name = ''
            try:
                first_item = obj.order_items.select_related(
                    'product__vendor__vendor_profile'
                ).first()
                if first_item and first_item.product and first_item.product.vendor:
                    vp = getattr(first_item.product.vendor, 'vendor_profile', None)
                    if vp:
                        vendor_phone = (getattr(vp, 'payment_phone', '') or '').strip()
                        vendor_name = (getattr(vp, 'payment_name', '') or '').strip()
                    if not vendor_phone:
                        vendor_phone = (getattr(first_item.product.vendor,
                                                'phone_number', '') or '').strip()
                    if not vendor_name:
                        vendor_name = (
                            first_item.product.vendor.get_full_name()
                            or first_item.product.vendor.username
                            or ''
                        )
            except Exception:
                pass

            if vendor_phone:
                # Vendor-to-buyer P2P transfer USSD on MTN Rwanda is
                # *182*1*1*<phone>*<amount>#  (Send Money to MTN number).
                # The exact menu varies by SIM provider so we also return
                # the raw fields so the app can choose its own dialer template.
                digits_only = ''.join(ch for ch in vendor_phone if ch.isdigit())
                ussd = f'*182*1*1*{digits_only}*{amount}#'
                tel_uri = f'tel:{ussd.replace("#", "%23")}'
                return {
                    'payee_phone': vendor_phone,
                    'payee_name': vendor_name,
                    'amount': amount,
                    'currency': 'RWF',
                    'ussd': ussd,
                    'tel_uri': tel_uri,
                    'route': 'vendor',
                }

            # Vendor never set their payment_phone — fall back to the
            # platform merchant code so the buyer still has a way to pay.
            code = '99470'
            ussd = f'*182*8*1*{code}*{amount}#'
            tel_uri = f'tel:{ussd.replace("#", "%23")}'
            return {
                'merchant_code': code,
                'account_name': 'Icyuzimarket Ltd',
                'amount': amount,
                'currency': 'RWF',
                'ussd': ussd,
                'tel_uri': tel_uri,
                'route': 'platform',
            }
        except Exception:
            return None

    def get_is_guest_order(self, obj):
        """True when the order has no authenticated customer FK.
        WhatsApp orders are always guest orders; website orders may be
        either authenticated (customer != null) or guest checkouts."""
        try:
            return bool(obj and getattr(obj, 'customer_id', None) is None)
        except Exception:
            return False

    def get_payment_method_display(self, obj):
        """Get human-readable payment method"""
        try:
            if not obj:
                return 'Pay on Delivery'
            
            if not hasattr(obj, 'payment_method') or not obj.payment_method:
                return 'Pay on Delivery'
            
            # Try to call get_*_display() method
            method = getattr(obj, 'get_payment_method_display', None)
            if callable(method):
                return method()
            
            return obj.payment_method or 'Pay on Delivery'
        except Exception as e:
            print(f"Error getting payment method display: {e}")
            return 'Pay on Delivery'

    def get_payment_status_display(self, obj):
        """Get human-readable payment status"""
        try:
            if not obj:
                return 'Pending'
            
            if not hasattr(obj, 'payment_status') or not obj.payment_status:
                return 'Pending'
            
            # Try to call get_*_display() method
            method = getattr(obj, 'get_payment_status_display', None)
            if callable(method):
                return method()
            
            return obj.payment_status or 'Pending'
        except Exception as e:
            print(f"Error getting payment status display: {e}")
            return 'Pending'

    def get_customer_name(self, obj):
        """Get customer name from authenticated user or guest data"""
        try:
            if not obj:
                return 'Guest'
            
            # Check if customer exists (authenticated user)
            if hasattr(obj, 'customer') and obj.customer:
                try:
                    # Try to get full name
                    if hasattr(obj.customer, 'get_full_name'):
                        full_name = obj.customer.get_full_name()
                        if full_name and full_name.strip():
                            return full_name
                    
                    # Fall back to username
                    username = getattr(obj.customer, 'username', None)
                    if username:
                        return username
                    
                    # Fall back to email
                    email = getattr(obj.customer, 'email', None)
                    if email:
                        return email
                    
                    return 'Customer'
                except Exception:
                    return 'Customer'
            
            # Fall back to guest data
            guest_name = getattr(obj, 'guest_name', None)
            if guest_name and guest_name.strip():
                return guest_name
            
            return 'Guest'
        except Exception as e:
            print(f"Error getting customer name: {e}")
            return 'Guest'

    def get_customer_email(self, obj):
        """Get customer email from authenticated user or guest data"""
        try:
            if not obj:
                return ''
            
            # Check authenticated user
            if hasattr(obj, 'customer') and obj.customer:
                email = getattr(obj.customer, 'email', None)
                if email:
                    return email
            
            # Check guest email
            guest_email = getattr(obj, 'guest_email', None)
            if guest_email:
                return guest_email
            
            return ''
        except Exception as e:
            print(f"Error getting customer email: {e}")
            return ''

    def get_customer_phone(self, obj):
        """Get customer phone from authenticated user or guest data"""
        try:
            if not obj:
                return ''
            
            # Check authenticated user
            if hasattr(obj, 'customer') and obj.customer:
                phone = getattr(obj.customer, 'phone_number', None)
                if phone:
                    return phone
            
            # Check guest phone
            guest_phone = getattr(obj, 'guest_phone', None)
            if guest_phone:
                return guest_phone
            
            return ''
        except Exception as e:
            print(f"Error getting customer phone: {e}")
            return ''

    def to_internal_value(self, data):
        """Normalise the several shapes clients send when creating an order.

        The canonical write keys are `items_write` (list of items) and
        `guest_customer` (nested {name, email, phone}). The web frontend and
        the Flutter mobile app each evolved their own variants, so accept
        all of them here rather than make every client convert:

        - `items` on input is treated as `items_write` (read-side already
          calls it `items`).
        - For each item, accept `product` as an alias for `product_id`.
        - Flat `customer_name` / `customer_email` / `customer_phone` are
          promoted into the `guest_customer` block (only used when the
          request is unauthenticated; ignored for authed orders).
        - `province` and `district` get appended to `shipping_address`
          when present — the Order model has no separate columns for them.
        - `total` is silently dropped — the server always recomputes it
          from items × Product.price + shipping_cost so the client can't
          undercharge by hand.
        """
        if isinstance(data, dict):
            data = data.copy() if hasattr(data, 'copy') else dict(data)

            # ── items / items_write ──────────────────────────────────
            if 'items_write' not in data and 'items' in data:
                items = data.get('items')
                if isinstance(items, list):
                    data['items_write'] = items
                    data.pop('items', None)

            # Per-item alias: `product` → `product_id`
            items_w = data.get('items_write')
            if isinstance(items_w, list):
                cleaned = []
                for it in items_w:
                    if not isinstance(it, dict):
                        cleaned.append(it)
                        continue
                    row = dict(it)
                    if 'product_id' not in row and 'product' in row:
                        row['product_id'] = row.pop('product')
                    # Some clients send price/unit_price — those are read-
                    # only on the item serializer; drop silently.
                    row.pop('price', None)
                    row.pop('unit_price', None)
                    cleaned.append(row)
                data['items_write'] = cleaned

            # ── guest contact: flat → nested ─────────────────────────
            if 'guest_customer' not in data and any(
                k in data for k in ('customer_name', 'customer_email', 'customer_phone')
            ):
                data['guest_customer'] = {
                    'name':  (data.pop('customer_name',  '') or '').strip(),
                    'email': (data.pop('customer_email', '') or '').strip(),
                    'phone': (data.pop('customer_phone', '') or '').strip(),
                }

            # ── province / district → shipping_address ──────────────
            province = (data.pop('province', '') or '').strip()
            district = (data.pop('district', '') or '').strip()
            if province or district:
                parts = [data.get('shipping_address') or '']
                if district:
                    parts.append(district)
                if province:
                    parts.append(province)
                data['shipping_address'] = ', '.join([p for p in parts if p]).strip(', ')

            # Accept latitude/longitude as aliases for destination_*
            if 'latitude' in data and 'destination_latitude' not in data:
                data['destination_latitude'] = data.pop('latitude')
            if 'longitude' in data and 'destination_longitude' not in data:
                data['destination_longitude'] = data.pop('longitude')

            # Drop client-supplied total — server recomputes.
            data.pop('total', None)
            data.pop('total_amount', None)

        return super().to_internal_value(data)

    def validate(self, attrs):
        # Only enforce the items requirement on CREATE (self.instance is None).
        # PATCH requests (status updates, etc.) must not be blocked here.
        if self.instance is None:
            items_w = attrs.get('items_write')
            if not items_w:
                raise serializers.ValidationError({
                    'items': 'At least one item is required.',
                    'items_write': 'At least one item is required.',
                })
        return attrs

    @staticmethod
    def _is_shop_website_order(request, checkout_channel):
        if checkout_channel == 'shop_website':
            return True
        from users.handles import shop_handle_from_origin
        origin = request.META.get('HTTP_ORIGIN', '') if request is not None else ''
        return shop_handle_from_origin(origin) is not None

    def create(self, validated_data):
        """Create order with items"""
        try:
            items_data = validated_data.pop('items_write', [])
            guest_data = validated_data.pop('guest_customer', None)
            request = self.context.get('request')
            checkout_channel = validated_data.pop('checkout_channel', None)

            # Single-vendor rule: an Icyuzi order is fulfilled by ONE shop over
            # WhatsApp. Reject carts mixing products from multiple vendors so a
            # vendor never receives another shop's items in their notification.
            product_ids = [it.get('product_id') for it in items_data if it.get('product_id')]
            vendor_ids = set(
                Product.objects.filter(id__in=product_ids)
                .values_list('vendor_id', flat=True)
            )
            vendor_ids.discard(None)
            if len(vendor_ids) > 1:
                raise serializers.ValidationError({
                    'items_write': 'An order can only contain items from one shop. '
                                   'Please place a separate order for each shop.'
                })

            # ── Cash on delivery on a shop website is the vendor's call ──
            # MoMo is always available there; pay on delivery only when the
            # shop opted in (VendorProfile.accepts_pay_on_delivery, off by
            # default). Marketplace checkout is unchanged.
            on_shop_website = self._is_shop_website_order(request, checkout_channel)
            payment_method = validated_data.get('payment_method', 'pay_on_delivery')
            if payment_method != 'pay_now' and vendor_ids and on_shop_website:
                from users.models import VendorProfile
                accepts = VendorProfile.objects.filter(
                    user_id__in=vendor_ids,
                ).values_list('accepts_pay_on_delivery', flat=True).first()
                if not accepts:
                    raise serializers.ValidationError({
                        'payment_method': 'This shop does not accept pay on delivery. '
                                          'Please pay with Mobile Money.',
                    })

            # ── Wholesale minimum-order-quantity gate ──────────────────
            # Each Product carries minimum_order_quantity (default 1).
            # Wholesale shops set values >1; the cart-side check exists
            # too but customers can bypass JS, so enforce here as well.
            moq_map = dict(
                Product.objects.filter(id__in=product_ids)
                .values_list('id', 'minimum_order_quantity')
            )
            for it in items_data:
                pid = it.get('product_id')
                qty = int(it.get('quantity') or 0)
                moq = int(moq_map.get(pid) or 1)
                if moq > 1 and qty < moq:
                    raise serializers.ValidationError({
                        'items_write': (
                            f'Product {pid} is a wholesale item. '
                            f'Minimum order quantity is {moq}; received {qty}.'
                        ),
                    })

            # Determine if this is a guest or authenticated order
            user = None
            if request and hasattr(request, 'user') and request.user and request.user.is_authenticated:
                user = request.user

            # A shop website emails the customer their order confirmation, so
            # a guest checking out there has to give an address to send it to.
            if on_shop_website and user is None and not (guest_data or {}).get('email', '').strip():
                raise serializers.ValidationError({
                    'guest_customer': {'email': 'An email address is required for your order confirmation.'},
                })

            total_amount = Decimal('0')

            # Set payment_status based on payment_method
            payment_method = validated_data.get('payment_method', 'pay_on_delivery')
            if payment_method == 'pay_now':
                validated_data['payment_status'] = 'PENDING'
            else:
                validated_data['payment_status'] = 'PENDING'

            # Create Order
            order_data = {
                'total_amount': 0,
                **validated_data
            }

            if user:
                order_data['customer'] = user
            elif guest_data:
                order_data['guest_name'] = guest_data.get('name', '')
                order_data['guest_email'] = guest_data.get('email', '')
                order_data['guest_phone'] = guest_data.get('phone', '')

            order = Order.objects.create(**order_data)

            # Create order items
            for item_data in items_data:
                product_id = item_data.get('product_id')
                try:
                    product = Product.objects.get(id=product_id)
                    price = getattr(product, 'price', Decimal('0'))
                    quantity = item_data.get('quantity', 1)

                    OrderItem.objects.create(
                        order=order,
                        product=product,
                        quantity=quantity,
                        price=price
                    )
                    total_amount += (Decimal(str(price)) * Decimal(str(quantity)))
                except Product.DoesNotExist:
                    print(f"Product {product_id} not found, skipping")
                    pass
                except Exception as e:
                    print(f"Error creating order item: {e}")
                    pass

            # Add shipping cost to total
            shipping_cost = getattr(order, 'shipping_cost', Decimal('0'))
            total_amount += Decimal(str(shipping_cost))
            order.total_amount = total_amount
            order.save()

            # Read by the order view to brand the new-order emails as the shop's.
            order.placed_on_shop_website = on_shop_website
            return order
        except Exception as e:
            print(f"Error creating order: {e}")
            import traceback
            traceback.print_exc()
            raise

class OrderMessageSerializer(serializers.ModelSerializer):
    sender_name = serializers.SerializerMethodField()
    sender_email = serializers.SerializerMethodField()
    
    class Meta:
        model = OrderMessage
        fields = ['id', 'order', 'sender_name', 'sender_email', 'message', 'created_at']
        read_only_fields = ['id', 'sender_name', 'sender_email', 'created_at']

    def get_sender_name(self, obj):
        """Get sender name safely"""
        try:
            if not obj or not hasattr(obj, 'sender') or obj.sender is None:
                return 'Unknown'
            
            sender = obj.sender
            
            # Try to get full name
            if hasattr(sender, 'get_full_name'):
                try:
                    full_name = sender.get_full_name()
                    if full_name and full_name.strip():
                        return full_name
                except Exception:
                    pass
            
            # Fall back to username
            username = getattr(sender, 'username', None)
            if username:
                return username
            
            return 'Unknown'
        except Exception as e:
            print(f"Error getting sender name: {e}")
            return 'Unknown'

    def get_sender_email(self, obj):
        """Get sender email safely"""
        try:
            if not obj or not hasattr(obj, 'sender') or obj.sender is None:
                return ''

            email = getattr(obj.sender, 'email', None)
            return email or ''
        except Exception as e:
            print(f"Error getting sender email: {e}")
            return ''


class OrderStatusHistorySerializer(serializers.ModelSerializer):
    changed_by_username = serializers.CharField(source='changed_by.username', read_only=True, default=None)

    class Meta:
        model = OrderStatusHistory
        fields = ['id', 'status', 'note', 'changed_by', 'changed_by_username', 'changed_at']
        read_only_fields = ['id', 'changed_by', 'changed_at']