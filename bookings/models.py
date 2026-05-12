"""
Service Booking model — distinct from `orders.Order` because services don't
ship, don't get a delivery driver, and need scheduling fields (date/time,
service location, special requirements) that don't belong on a physical
product order.

A booking represents a customer request for a vendor-provided service: a
photography session, a venue rental, a logo-design commission, etc. The flow:

    Customer → submits booking      → status=PENDING, vendor notified
    Vendor   → confirms / rejects   → status=CONFIRMED or REJECTED
    Vendor   → marks complete       → status=COMPLETED (after delivery)
    Either   → cancels              → status=CANCELLED (must be pre-completion)

The booking is intentionally a quote/request, not a payment. Money changes
hands through the vendor's existing channel (WhatsApp / cash / MoMo); the
booking just gives both parties a structured record of the request.
"""

from django.conf import settings
from django.db import models
from django.utils import timezone

from products.models import Product


class ServiceBooking(models.Model):
    STATUS_PENDING   = 'PENDING'
    STATUS_CONFIRMED = 'CONFIRMED'
    STATUS_REJECTED  = 'REJECTED'
    STATUS_IN_PROGRESS = 'IN_PROGRESS'
    STATUS_COMPLETED = 'COMPLETED'
    STATUS_CANCELLED = 'CANCELLED'
    STATUS_CHOICES = (
        (STATUS_PENDING,   'Pending — awaiting vendor response'),
        (STATUS_CONFIRMED, 'Confirmed by vendor'),
        (STATUS_REJECTED,  'Rejected by vendor'),
        (STATUS_IN_PROGRESS, 'In progress'),
        (STATUS_COMPLETED, 'Completed'),
        (STATUS_CANCELLED, 'Cancelled'),
    )
    # Statuses considered "open" — show on the vendor's incoming-bookings page.
    OPEN_STATUSES = (STATUS_PENDING, STATUS_CONFIRMED, STATUS_IN_PROGRESS)

    SOURCE_WEBSITE  = 'WEBSITE'
    SOURCE_WHATSAPP = 'WHATSAPP'
    SOURCE_PHONE    = 'PHONE'
    SOURCE_CHOICES = (
        (SOURCE_WEBSITE,  'Website (system booking)'),
        (SOURCE_WHATSAPP, 'WhatsApp'),
        (SOURCE_PHONE,    'Phone'),
    )

    # ── Relationships ───────────────────────────────────────────────────
    # The service being booked. Must be a Product with kind=SERVICE; this
    # is enforced by the serializer (we don't add a DB CHECK so legacy rows
    # whose `kind` flips around during the data audit aren't orphaned).
    product = models.ForeignKey(
        Product, on_delete=models.PROTECT, related_name='bookings',
        help_text='The service product being booked.',
    )
    # Cached vendor User pk so the vendor-side queryset (filter by vendor=me)
    # doesn't need to JOIN through products every time. Set in save().
    vendor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        related_name='received_bookings',
        help_text='Vendor user — cached from product.vendor for fast vendor queries.',
    )
    # Customer is optional — guests can book without registering. Anonymous
    # bookings populate the guest_* fields below.
    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        related_name='service_bookings', null=True, blank=True,
        help_text='Authenticated customer, or null for guest bookings.',
    )

    # ── Guest contact details (used when customer is null) ──────────────
    guest_name  = models.CharField(max_length=255, blank=True, default='')
    guest_email = models.EmailField(blank=True, default='')
    guest_phone = models.CharField(max_length=20, blank=True, default='')

    # ── What & when ────────────────────────────────────────────────────
    # Optional package name selected from the service's `service_packages`
    # rows (Basic / Standard / Premium, or the custom names the vendor set).
    package_name = models.CharField(max_length=100, blank=True, default='')
    package_price = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, blank=True,
        help_text='Quoted price for the selected package at booking time.',
    )

    # When the customer wants the service performed. Stored as a date because
    # most service flows are full-day appointments; time is captured
    # separately so vendors can schedule by hour where needed.
    service_date = models.DateField(
        null=True, blank=True,
        help_text='Requested date for the service.',
    )
    service_time = models.TimeField(
        null=True, blank=True,
        help_text='Optional start time within the requested date.',
    )
    duration_hours = models.PositiveSmallIntegerField(
        null=True, blank=True,
        help_text='Estimated duration in hours (vendor-set or customer-requested).',
    )

    # Where the service should happen — defaults to the vendor's shop
    # location if not provided.
    service_location = models.TextField(
        blank=True, default='',
        help_text='Address / venue where the service is performed.',
    )
    requirements = models.TextField(
        blank=True, default='',
        help_text='Customer-supplied details: style, colors, head count, etc.',
    )

    # ── Status & lifecycle ─────────────────────────────────────────────
    status = models.CharField(
        max_length=15, choices=STATUS_CHOICES, default=STATUS_PENDING,
    )
    source = models.CharField(
        max_length=10, choices=SOURCE_CHOICES, default=SOURCE_WEBSITE,
        help_text='How the booking reached the vendor. WhatsApp/Phone are vendor-logged.',
    )
    vendor_response  = models.TextField(blank=True, default='', help_text='Optional vendor note when confirming/rejecting.')
    cancellation_reason = models.TextField(blank=True, default='')

    created_at   = models.DateTimeField(auto_now_add=True)
    updated_at   = models.DateTimeField(auto_now=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            # Vendor's "incoming bookings" view filters by vendor + status.
            models.Index(fields=['vendor', 'status'], name='booking_vendor_status_idx'),
            models.Index(fields=['customer', 'status'], name='booking_customer_status_idx'),
            models.Index(fields=['service_date'], name='booking_service_date_idx'),
        ]
        verbose_name = 'Service Booking'
        verbose_name_plural = 'Service Bookings'

    def __str__(self):
        who = self.customer.username if self.customer else (self.guest_name or 'Guest')
        return f'Booking #{self.id} — {who} → {self.product_id} ({self.status})'

    # ── Convenience accessors ─────────────────────────────────────────
    @property
    def contact_name(self):
        if self.customer:
            full = f'{self.customer.first_name} {self.customer.last_name}'.strip()
            return full or self.customer.username
        return self.guest_name or 'Guest'

    @property
    def contact_email(self):
        if self.customer:
            return self.customer.email
        return self.guest_email

    @property
    def contact_phone(self):
        if self.customer:
            return getattr(self.customer, 'phone_number', '') or self.guest_phone
        return self.guest_phone

    # ── Lifecycle transitions ─────────────────────────────────────────
    def confirm(self, response=''):
        self.status = self.STATUS_CONFIRMED
        self.confirmed_at = timezone.now()
        if response:
            self.vendor_response = response
        self.save(update_fields=['status', 'confirmed_at', 'vendor_response', 'updated_at'])

    def reject(self, response=''):
        self.status = self.STATUS_REJECTED
        if response:
            self.vendor_response = response
        self.save(update_fields=['status', 'vendor_response', 'updated_at'])

    def mark_in_progress(self):
        self.status = self.STATUS_IN_PROGRESS
        self.save(update_fields=['status', 'updated_at'])

    def mark_complete(self):
        self.status = self.STATUS_COMPLETED
        self.completed_at = timezone.now()
        self.save(update_fields=['status', 'completed_at', 'updated_at'])

    def cancel(self, reason=''):
        self.status = self.STATUS_CANCELLED
        self.cancelled_at = timezone.now()
        if reason:
            self.cancellation_reason = reason
        self.save(update_fields=['status', 'cancelled_at', 'cancellation_reason', 'updated_at'])
