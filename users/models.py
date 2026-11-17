from django.db import models
from django.contrib.auth.models import AbstractUser
from django.utils import timezone
from datetime import timedelta

class User(AbstractUser):
    ROLE_CHOICES = (
        ('CUSTOMER',        'Customer'),
        ('VENDOR',          'Vendor'),
        ('ADMIN',           'Admin'),
        ('MODERATOR',       'Moderator'),
        ('SUPPORT',         'Support'),
        ('FINANCE',         'Finance'),
        ('CATALOG_MANAGER', 'Catalog Manager'),
        ('AGENT',           'Field Agent'),
        ('DRIVER',          'Delivery Driver'),
    )
    # Elevated roles with backend access.
    # CATALOG_MANAGER is intentionally excluded — its access is strictly limited
    # to product endpoints only (see users/permissions.py IsCatalogManagerOrAdmin).
    STAFF_ROLES = {'ADMIN', 'MODERATOR', 'SUPPORT', 'FINANCE'}

    role = models.CharField(max_length=15, choices=ROLE_CHOICES, default='CUSTOMER')
    phone_number = models.CharField(max_length=20, blank=True, null=True)
    # Last time this user made any signed-in API request (dashboard included),
    # recorded by JWTCookieAuthentication at most every LAST_SEEN_EVERY_MINUTES.
    # last_login can't tell us this: token logins don't update it, and a
    # refresh token keeps a vendor signed in for a week without logging in.
    last_seen_at = models.DateTimeField(null=True, blank=True)
    payment_number = models.CharField(
        max_length=20, blank=True, null=True,
        help_text='MTN MoMo or Airtel Money number for commission payouts',
    )
    is_verified = models.BooleanField(
        default=False,
        help_text=(
            'Vendor "verified seller" badge. Set by admin manual approval, '
            'or auto-set when a vendor reaches the PREMIUM tier. '
            'NOT to be confused with email_verified.'
        ),
    )
    email_verified = models.BooleanField(
        default=False,
        help_text=(
            'True once the user has proven ownership of their email address '
            'via the registration verification code. Required to log in. '
            'Existing users at deploy time were grandfathered to True.'
        ),
    )
    totp_secret = models.CharField(max_length=32, blank=True, null=True)
    is_2fa_enabled = models.BooleanField(default=False)

    # Field Agent digital contract fields
    national_id = models.CharField(max_length=20, blank=True, null=True)
    address = models.CharField(max_length=255, blank=True, null=True)
    contract_signed_at = models.DateTimeField(null=True, blank=True)
    signature_data = models.TextField(blank=True, null=True, help_text='Base64-encoded digital signature image')

    @property
    def has_signed_contract(self):
        return self.contract_signed_at is not None

    def __str__(self):
        return self.username

    @property
    def is_staff_role(self):
        """True for any elevated role (admin, moderator, support, finance)."""
        return self.is_superuser or self.role in self.STAFF_ROLES

class VendorProfile(models.Model):
    TIER_CHOICES = (
        ('REGULAR', 'Regular'),
        ('PREMIUM', 'Business Premium'),
    )

    # ── Business type ────────────────────────────────────────────────────
    # Drives the action buttons rendered on the homepage's "Trusted Brands"
    # showcase. HOTEL gets two CTAs (Website + Catalogue); RESTAURANT gets a
    # Reserve flow; everyone else gets a single Visit-Shop / Catalogue CTA.
    BUSINESS_TYPE_HOTEL       = 'HOTEL'
    BUSINESS_TYPE_RESTAURANT  = 'RESTAURANT'
    BUSINESS_TYPE_SUPERMARKET = 'SUPERMARKET'
    BUSINESS_TYPE_RETAIL      = 'RETAIL'
    BUSINESS_TYPE_SERVICE     = 'SERVICE'
    BUSINESS_TYPE_OTHER       = 'OTHER'
    BUSINESS_TYPE_CHOICES = (
        (BUSINESS_TYPE_HOTEL,       'Hotel / Hospitality'),
        (BUSINESS_TYPE_RESTAURANT,  'Restaurant / Café'),
        (BUSINESS_TYPE_SUPERMARKET, 'Supermarket / Grocery'),
        (BUSINESS_TYPE_RETAIL,      'Retail Shop'),
        (BUSINESS_TYPE_SERVICE,     'Service Provider'),
        (BUSINESS_TYPE_OTHER,       'Other'),
    )

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='vendor_profile')
    shop_name = models.CharField(max_length=100)  # English only per requirements
    profile_image = models.ImageField(upload_to='vendors/profiles/', blank=True, null=True)
    cover_image = models.ImageField(upload_to='vendors/covers/', blank=True, null=True)
    phone_number = models.CharField(max_length=15, blank=True, null=True)  # Standard phone for calls
    payment_phone = models.CharField(max_length=15)  # MoMo payment number
    payment_name = models.CharField(max_length=100, blank=True, null=True)  # Name on MoMo account
    whatsapp_number = models.CharField(max_length=15, blank=True, null=True)  # WhatsApp number for chat
    whatsapp_clicks = models.IntegerField(default=0)  # Total WhatsApp lead taps from product/order pages
    whatsapp_order_count = models.IntegerField(default=0)  # WhatsApp taps tracked at vendor-profile level
    # ── Premium-brand visit counter ─────────────────────────────────────
    # Atomic sum of every visitor interaction tied to this brand: clicks
    # on the brand's product / service cards, the website button, the
    # booking button, and the social-media icons. Surfaced on the homepage
    # "Trusted Brands" carousel as a "👁 1,234 visits" pill so premium
    # vendors can demonstrate engagement at a glance. Bumped via
    # POST /api/vendors/<user_id>/track-brand-visit/  (body: {source: 'PRODUCT'|'SERVICE'|'WEBSITE'|'BOOKING'|'SOCIAL'})
    total_visits = models.PositiveIntegerField(default=0)
    address = models.TextField()
    tin_number = models.CharField(max_length=20, blank=True, null=True)
    tin_file = models.FileField(upload_to='vendors/tin/', blank=True, null=True)
    description_en = models.TextField(blank=True, default='')
    description_rw = models.TextField(blank=True, default='')
    is_approved = models.BooleanField(default=False)
    # Admin override: forces this shop onto the shops-page "Featured" strip
    # even when its subscription tier wouldn't normally qualify. Toggled via
    # /api/users/admin/vendors/<id>/toggle-featured/  (ADMIN only).
    is_featured = models.BooleanField(default=False)
    subscription_expiry = models.DateField(null=True, blank=True)
    vendor_tier = models.CharField(max_length=10, choices=TIER_CHOICES, default='REGULAR')

    # ── Shop type ─────────────────────────────────────────────────────
    # RETAIL    — sells single units (standard storefront behaviour).
    # WHOLESALE — sells in bulk; each product carries a minimum_order_
    #             quantity that customers must meet before checkout.
    # BOTH      — the shop sells in both modes. Wholesale-ness is then
    #             decided per product by its minimum_order_quantity
    #             (>1 = wholesale item), not shop-wide.
    # The frontend reads `shop_type` to swap CTAs and badges; the
    # serializer also returns `does_retail` / `does_wholesale` boolean
    # aliases (and a legacy `is_wholesale` for pure-wholesale shops).
    SHOP_TYPE_RETAIL = 'RETAIL'
    SHOP_TYPE_WHOLESALE = 'WHOLESALE'
    SHOP_TYPE_BOTH = 'BOTH'
    SHOP_TYPE_CHOICES = (
        (SHOP_TYPE_RETAIL, 'Retail'),
        (SHOP_TYPE_WHOLESALE, 'Wholesale'),
        (SHOP_TYPE_BOTH, 'Retail & Wholesale'),
    )
    shop_type = models.CharField(
        max_length=20,
        choices=SHOP_TYPE_CHOICES,
        default=SHOP_TYPE_RETAIL,
    )
    # Vanity handle (e.g. "infinitystore") — used for /api/shops/handle/<handle>/
    handle = models.CharField(max_length=50, unique=True, null=True, blank=True)
    view_count = models.PositiveIntegerField(default=0)
    # Exact creation timestamp — used to calculate the 24-hour free trial window.
    created_at = models.DateTimeField(auto_now_add=True)
    # Icyuzi Kinyarwanda Agreement: vendor has read and accepted the Kinyarwanda terms.
    has_accepted_kinyarwanda_terms = models.BooleanField(default=False)
    # Icyuzi Market Vendor Partner Agreement: vendor has accepted the platform contract.
    has_accepted_terms = models.BooleanField(default=False)
    # Public-facing stats surfaced on the product / service detail pages.
    # `experience_years`     → "3 Years Experience" in the stats strip.
    # `response_time_minutes`→ "Responds in 5 mins" pill next to the chat CTA.
    # Both are vendor-supplied (entered via the shop profile editor); the
    # frontend hides them when null/zero.
    experience_years = models.PositiveIntegerField(null=True, blank=True)
    response_time_minutes = models.PositiveIntegerField(null=True, blank=True)

    # ── Business type + external links (premium-brand showcase) ─────────
    # Drives the homepage premium-brands carousel:
    #   HOTEL       → "Book Now" (booking_url) + "View Catalogue" twin CTAs
    #   RESTAURANT  → "Reserve" (booking_url) + "View Menu" (catalogue)
    #   others      → single "Visit Shop" (catalogue) + optional website icon
    # Social media links live in a separate VendorSocialLink table so a single
    # vendor can advertise as many platforms (Instagram, Facebook, TikTok…)
    # as they want.
    business_type = models.CharField(
        max_length=15,
        choices=BUSINESS_TYPE_CHOICES,
        default=BUSINESS_TYPE_OTHER,
        help_text='Drives the action buttons on the premium-brands showcase.',
    )
    # Two external URLs, both optional. Frontend reads them based on
    # business_type — booking_url is the primary CTA for hotels/restaurants;
    # website_url is the corporate / brochure site shown as a secondary link.
    website_url = models.URLField(
        max_length=500, blank=True, default='',
        help_text='Official website. Shown as "Visit Website" on premium-brand cards.',
    )
    booking_url = models.URLField(
        max_length=500, blank=True, default='',
        help_text='Direct booking / reservation URL. Used for hotels and restaurants.',
    )

    # ── Storefront presentation ──────────────────────────────────────────
    # Everything below is optional and drives the premium shop-details page.
    # Each field is rendered ONLY when set — an empty slogan means no slogan
    # line, a blank video_url means the whole video section disappears.
    slogan_en = models.CharField(
        max_length=140, blank=True, default='',
        help_text='Short tagline under the shop name, e.g. "Authentic Rwandan sportswear".',
    )
    slogan_rw = models.CharField(max_length=140, blank=True, default='')
    founded_year = models.PositiveIntegerField(
        null=True, blank=True,
        help_text='Year the business started. Renders as "Since 2021" in the hero.',
    )
    email_public = models.EmailField(
        blank=True, default='',
        help_text='Contact email shown publicly on the storefront. Falls back to the account email when blank.',
    )
    # Store intro / commercial / behind-the-scenes video. Any URL the frontend
    # can embed (YouTube, Vimeo) or play directly (mp4 on R2).
    video_url = models.URLField(max_length=500, blank=True, default='')
    video_title_en = models.CharField(max_length=120, blank=True, default='')
    video_title_rw = models.CharField(max_length=120, blank=True, default='')
    video_thumbnail = models.ImageField(upload_to='vendors/videos/', blank=True, null=True)
    # Comma-separated payment method labels, e.g. "MTN MoMo, Airtel Money, Cash".
    payment_methods = models.CharField(max_length=200, blank=True, default='')
    # Free-text coverage note, e.g. "Free delivery within Kigali, 2–3 days countrywide".
    delivery_coverage_en = models.TextField(blank=True, default='')
    delivery_coverage_rw = models.TextField(blank=True, default='')
    # Opt-in: renders the newsletter subscribe box at the bottom of the storefront.
    newsletter_enabled = models.BooleanField(default=False)
    # Shop website checkout (<handle>.icyuzi.rw/checkout). MoMo is always
    # offered there; cash on delivery only when the vendor opts in, because the
    # vendor carries the risk of a buyer who orders and never pays. Off by
    # default. Enforced in OrderSerializer.create() for website orders.
    accepts_pay_on_delivery = models.BooleanField(
        default=False,
        help_text='Offer "Pay on delivery" at checkout on the shop website.',
    )
    # Last "are your prices still right?" email (send_price_reminders), so a
    # shop is reminded at most once per PRICE_REMINDER_EVERY_DAYS.
    price_reminder_sent_at = models.DateTimeField(null=True, blank=True)
    # Last "we haven't seen you on your dashboard" email (admin Seller Activity page).
    activity_reminder_sent_at = models.DateTimeField(null=True, blank=True)

    # Field agent who onboarded / referred this vendor (nullable — most vendors self-register)
    onboarded_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='onboarded_vendors')

    # Category field
    category = models.ForeignKey('products.Category', on_delete=models.SET_NULL, null=True, blank=True, related_name='vendor_shops')

    # Location fields
    province = models.ForeignKey('locations.Province', on_delete=models.SET_NULL, null=True, blank=True, related_name='vendor_shops')
    district = models.ForeignKey('locations.District', on_delete=models.SET_NULL, null=True, blank=True, related_name='vendor_shops')
    sector = models.ForeignKey('locations.Sector', on_delete=models.SET_NULL, null=True, blank=True, related_name='vendor_shops')

    # Exact shop coordinates — the pickup point a delivery driver navigates to.
    # Province/district/sector only resolve to an administrative area, which is
    # too coarse to route a motorcycle to the door. The vendor drops a pin on a
    # map (dashboard → shop settings) to set these; when unset, delivery falls
    # back to the vendor's live GPS at request time, then to Kigali centre.
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)

    class Meta:
        ordering = ['-id']
        indexes = [
            # Covers _public_shop_q(): WHERE is_approved=TRUE AND subscription_expiry >= today
            models.Index(fields=['is_approved', 'subscription_expiry'], name='vendor_visibility_idx'),
            # Covers _public_shop_q(): WHERE created_at >= (now - 24h)  (free-trial branch)
            models.Index(fields=['created_at'], name='vendor_created_at_idx'),
        ]

    def __str__(self):
        return self.shop_name

    @property
    def trial_expiry(self):
        """Datetime at which the 24-hour free trial window closes.
        Falls back to user.date_joined if created_at is None (e.g. a row
        added before migration 0022 ran and the column was back-filled as NULL).
        """
        base = self.created_at or getattr(self.user, 'date_joined', None)
        if base is None:
            return None
        return base + timedelta(hours=24)

    def is_within_grace_period(self):
        """Return True if the shop is still inside its 24-hour free trial window."""
        from django.utils import timezone as dj_timezone
        expiry = self.trial_expiry
        if expiry is None:
            return False
        return dj_timezone.now() < expiry

    def has_active_subscription(self):
        """Check if vendor has an active subscription"""
        try:
            if self.subscription_expiry and self.subscription_expiry >= timezone.now().date():
                latest = self.subscriptions.order_by('-created_at').first()
                if latest and latest.status == 'APPROVED':
                    return True
            return False
        except Exception as e:
            print(f"Error checking active subscription for {self.shop_name}: {e}")
            return False

    def can_shop_be_visible(self):
        """
        Returns True if this shop should be publicly visible.
        Mirrors _public_shop_q() in products/views.py — both must stay in sync.

          1. Active paid plan: is_approved=True AND subscription_expiry >= today
          2. Free 24-hour trial: is_approved=False AND within grace period

        The is_approved=False guard on branch 2 prevents lapsed shops (which
        keep is_approved=True) from re-entering the trial window.
        """
        from django.utils import timezone as dj_timezone
        today = dj_timezone.now().date()
        if self.is_approved and self.subscription_expiry and self.subscription_expiry >= today:
            return True
        if not self.is_approved:
            return self.is_within_grace_period()
        return False

    def get_subscription_status(self):
        """
        Get current subscription status.
        Returns: 'active', 'PENDING', 'grace_period', 'expired', 'no_subscription'
        """
        try:
            latest = self.subscriptions.order_by('-created_at').first()
            if not latest:
                return 'no_subscription'
            if latest.status == 'APPROVED':
                if self.subscription_expiry and self.subscription_expiry >= timezone.now().date():
                    return 'active'
                return 'expired'
            if latest.status == 'PENDING':
                return 'PENDING'
            if self.is_within_grace_period():
                return 'grace_period'
            return 'expired'
        except Exception as e:
            print(f"Error getting subscription status for {self.shop_name}: {e}")
            return 'expired'


class VendorSubscription(models.Model):
    """
    Vendor subscription model for Ifatabuguzi system
    Packages:
      - Basic (key: STANDARD): 5,000 RWF/month
      - VIP   (key: PREMIUM):  10,000 RWF/month
      - Enterprise (key: BUSINESS): 40,000 RWF/month — everything VIP
    Payment: MTN MoMo Pay - 641647 (Elie)

    Historical: the legacy BASIC=3,000 RWF/month tier was retired in
    June 2026. Existing BASIC rows are migrated to STANDARD by
    migration 0041_retire_basic_tier; the BASIC choice is kept in the
    enum so historical reads of old data don't blow up.
    """
    STATUS_CHOICES = (
        ('PENDING', 'Pending'),
        ('APPROVED', 'Approved'),
        ('REJECTED', 'Rejected'),
    )

    PACKAGE_CHOICES = (
        ('STANDARD',    'Basic - 5,000 RWF/month'),
        ('PREMIUM',     'VIP - 10,000 RWF/month'),
        ('BUSINESS',    'Enterprise - 40,000 RWF/month'),
        ('FREE_TRIAL',  'Free Trial - 0 RWF'),
        # Retired tier. Choice kept so existing rows still validate;
        # new subscriptions cannot select it (the choice is omitted from
        # the customer-facing serializer).
        ('BASIC',       'Basic (retired) - 3,000 RWF/month'),
    )

    # ── Icyuzi Kinyarwanda Agreement: canonical pricing tiers ────────────────
    # All subscription pricing logic must reference this dict — never hardcode
    # amounts in views or serializers. The retired BASIC tier is intentionally
    # absent: no new subscription should be sold at 3,000 RWF.
    PACKAGE_PRICES = {
        'STANDARD':  5000,
        'PREMIUM':   10000,
        'BUSINESS':  40000,
    }

    # Per the Kinyarwanda agreement, Icyuzi charges 0 % on all vendor order
    # revenue.  This constant documents that policy; no fee deduction should
    # ever be applied when processing or settling orders.
    PLATFORM_ORDER_FEE_RATE = 0

    DISCOUNT_TIERS = {1: 0, 3: 10, 6: 15, 12: 20}

    vendor = models.ForeignKey(VendorProfile, on_delete=models.CASCADE, related_name='subscriptions')
    package = models.CharField(max_length=20, choices=PACKAGE_CHOICES, default='STANDARD')
    months = models.PositiveSmallIntegerField(default=1)
    discount_percent = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    amount = models.DecimalField(max_digits=10, decimal_places=2, default=5000.00)
    payment_reference = models.CharField(max_length=100, blank=True, null=True)
    payment_phone = models.CharField(max_length=15, blank=True, null=True)
    # Optional payer display name (person who made the payment)
    payer_name = models.CharField(max_length=255, blank=True, null=True)
    # Free-form payment message or note from vendor (e.g., transaction details)
    payment_message = models.TextField(blank=True, null=True)
    # Payment proof image uploaded by vendor (receipt / screenshot)
    payment_proof = models.ImageField(upload_to='subscriptions/proofs/', blank=True, null=True)
    
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='PENDING')
    is_active = models.BooleanField(default=False)
    
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    approved_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='approved_subscriptions')
    approved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.vendor.shop_name} - {self.status} - {self.created_at.date()}"

    def approve(self, admin_user=None):
        """
        Approve a subscription and extend the vendor's active period.

        Duration: calendar-accurate months via relativedelta (handles February,
        31-day months, etc.) so a 1-month sub bought on Jan 31 expires Feb 28,
        not just "30 days later".

        Renewal logic
        -------------
        If the vendor already has a subscription_expiry date that is still in
        the future, the new months are added on top of that date so the vendor
        doesn't lose time they already paid for.

        If the vendor has no expiry, or it has already passed, months are
        counted from today.

        close_old_connections() is called first to avoid MySQL "Lost connection"
        (Error 2013) errors on long-idle Railway connections.

        Both the Subscription and VendorProfile are saved inside an atomic
        transaction so a crash between the two saves can never leave them
        in an inconsistent state.
        """
        from django.db import transaction, close_old_connections
        from dateutil.relativedelta import relativedelta

        close_old_connections()

        today = timezone.now().date()
        duration_months = max(self.months or 1, 1)

        # Renewal base: extend from existing future expiry or start fresh today
        existing_expiry = self.vendor.subscription_expiry
        if existing_expiry and existing_expiry > today:
            base_date = existing_expiry
        else:
            base_date = today

        self.status = 'APPROVED'
        self.is_active = True
        self.start_date = today
        self.end_date = base_date + relativedelta(months=duration_months)
        self.approved_by = admin_user
        self.approved_at = timezone.now()

        with transaction.atomic():
            self.save()

            # Always sync both fields on VendorProfile — unconditionally so
            # renewals update the expiry even when is_approved is already True.
            self.vendor.is_approved = True
            self.vendor.subscription_expiry = self.end_date
            self.vendor.save(update_fields=['is_approved', 'subscription_expiry'])

            # Premium plan automatically earns a Verified badge.
            # Lower tiers never touch is_verified so a manually-set badge isn't revoked.
            if self.package == 'PREMIUM':
                self.vendor.user.is_verified = True
                self.vendor.user.save(update_fields=['is_verified'])

    def reject(self, admin_user=None):
        """Reject subscription.

        Rejection means the subscription was never (or no longer) granted.
        Clear end_date on the row itself so the admin UI doesn't display
        a stale 'Expires at' line for a record that was just refused, and
        pull the vendor's subscription_expiry back if this row was what
        was previously powering it. The shop slides into the expired
        state immediately — same path the public storefront uses for any
        lapsed vendor.
        """
        from django.db import close_old_connections
        close_old_connections()
        self.status = 'REJECTED'
        self.is_active = False
        self.approved_by = admin_user
        self.approved_at = timezone.now()
        # Clear the subscription window so no future date lingers on a
        # refused record.
        self.start_date = None
        self.end_date = None
        self.save()

        # If the vendor's currently displayed expiry came from THIS row
        # (or sits in the future and no other approved row backs it),
        # clear it so the shop visibly enters the expired state right
        # away instead of waiting for the date to roll past.
        try:
            vendor = self.vendor
            if vendor and vendor.subscription_expiry:
                other_active = vendor.subscriptions.filter(
                    status='APPROVED', is_active=True,
                ).exclude(id=self.id).exists()
                if not other_active:
                    vendor.subscription_expiry = None
                    vendor.save(update_fields=['subscription_expiry'])
        except Exception:
            # Vendor link missing / no manager — fall through; the row
            # state above is the important part for the admin UI.
            pass

    def is_expired(self):
        """Check if subscription is expired"""
        if not self.end_date:
            return True
        return self.end_date < timezone.now().date()


class VendorSocialLink(models.Model):
    """
    A single social-media presence for a vendor — Instagram page, Facebook page,
    TikTok handle, etc. A vendor may have zero or many of these.

    Rendered as icon buttons on premium-brand cards and the shop detail page.
    ``platform`` drives which icon to render; ``url`` is the destination.
    ``label`` is an optional human-readable name (e.g. "Our chef's TikTok") when
    the platform alone isn't enough context. ``order`` lets vendors control the
    icon ordering on the public page (lower = leftmost).
    """
    PLATFORM_INSTAGRAM = 'INSTAGRAM'
    PLATFORM_FACEBOOK  = 'FACEBOOK'
    PLATFORM_TWITTER   = 'TWITTER'
    PLATFORM_TIKTOK    = 'TIKTOK'
    PLATFORM_YOUTUBE   = 'YOUTUBE'
    PLATFORM_LINKEDIN  = 'LINKEDIN'
    PLATFORM_WHATSAPP  = 'WHATSAPP'
    PLATFORM_TELEGRAM  = 'TELEGRAM'
    PLATFORM_OTHER     = 'OTHER'
    PLATFORM_CHOICES = (
        (PLATFORM_INSTAGRAM, 'Instagram'),
        (PLATFORM_FACEBOOK,  'Facebook'),
        (PLATFORM_TWITTER,   'X / Twitter'),
        (PLATFORM_TIKTOK,    'TikTok'),
        (PLATFORM_YOUTUBE,   'YouTube'),
        (PLATFORM_LINKEDIN,  'LinkedIn'),
        (PLATFORM_WHATSAPP,  'WhatsApp'),
        (PLATFORM_TELEGRAM,  'Telegram'),
        (PLATFORM_OTHER,     'Other'),
    )

    vendor = models.ForeignKey(
        VendorProfile, on_delete=models.CASCADE, related_name='social_links',
    )
    platform = models.CharField(
        max_length=15, choices=PLATFORM_CHOICES, default=PLATFORM_OTHER,
        help_text='Drives the icon rendered on the public-facing card.',
    )
    url = models.URLField(max_length=500)
    # social_url is a legacy alias for `url` that was present in an earlier
    # version of this table. It is kept here as a nullable no-op field so
    # MySQL does not raise "Field 'social_url' doesn't have a default value"
    # (error 1364) when Django inserts new rows into a database that still
    # carries the old NOT NULL column from a replaced migration.
    social_url = models.CharField(max_length=500, null=True, blank=True)
    label = models.CharField(
        max_length=80, blank=True, default='',
        help_text='Optional display label (defaults to the platform name).',
    )
    order = models.PositiveIntegerField(default=0, help_text='Lower = displayed first.')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['order', 'id']
        verbose_name = 'Vendor Social Link'
        verbose_name_plural = 'Vendor Social Links'

    def __str__(self):
        return f'{self.vendor.shop_name} — {self.platform}'


class TargetedPremiumBrand(models.Model):
    """Coming-soon teaser cards shown on the premium brands homepage section."""
    """
    Teaser / 'Coming Soon' entry for a business that hasn't joined yet.
    Admins upload these manually via the Django admin panel.
    """
    name = models.CharField(max_length=150)
    logo = models.ImageField(upload_to='premium_brands/logos/', blank=True, null=True)
    cover_image = models.ImageField(upload_to='premium_brands/covers/', blank=True, null=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Targeted Premium Brand'
        verbose_name_plural = 'Targeted Premium Brands'

    def __str__(self):
        return self.name


class UserSettings(models.Model):
    """Per-user app preferences, shared between the mobile app and the website.

    These used to live only in the mobile app's local storage (SharedPreferences),
    so they never followed the user to a new device or to the website. Persisting
    them here makes theme, language, notification, and shopping-filter choices a
    single source of truth across every client.

    One row per user, auto-created on first read via `UserSettings.for_user()`.
    """
    THEME_SYSTEM = 'system'
    THEME_LIGHT = 'light'
    THEME_DARK = 'dark'
    THEME_CHOICES = (
        (THEME_SYSTEM, 'System'),
        (THEME_LIGHT, 'Light'),
        (THEME_DARK, 'Dark'),
    )

    LANG_EN = 'en'
    LANG_RW = 'rw'
    LANGUAGE_CHOICES = (
        (LANG_EN, 'English'),
        (LANG_RW, 'Kinyarwanda'),
    )

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='settings')

    # Display preferences
    theme = models.CharField(max_length=10, choices=THEME_CHOICES, default=THEME_SYSTEM)
    language = models.CharField(max_length=5, choices=LANGUAGE_CHOICES, default=LANG_EN)

    # Notification preference (push / general opt-in)
    notifications = models.BooleanField(default=True)

    # Shopping filters (mirror the mobile "shopping location" + "wholesale only").
    # wholesale_only restricts browsing to wholesale (kurangura) shops.
    wholesale_only = models.BooleanField(default=False)
    # Human label for the chosen shopping area (e.g. "Gasabo"). Null = All Rwanda.
    shopping_location_label = models.CharField(max_length=120, blank=True, null=True)
    # Vendor districts the shopper wants to see products from. Empty = all.
    shopping_location_districts = models.JSONField(default=list, blank=True)

    updated_at = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'User Settings'
        verbose_name_plural = 'User Settings'

    def __str__(self):
        return f'Settings for {self.user}'

    @classmethod
    def for_user(cls, user):
        """Return (creating if needed) the settings row for `user`."""
        obj, _ = cls.objects.get_or_create(user=user)
        return obj


# ═══════════════════════════════════════════════════════════════════════════
#  Storefront content models
# ═══════════════════════════════════════════════════════════════════════════
# Everything below powers the public shop-details page (/@handle,
# /store/<handle>). The storefront is deliberately 100% data-driven: the
# frontend renders a section ONLY when its collection comes back non-empty,
# so a vendor who has not uploaded a video simply has no video section.
#
# All of these hang off VendorProfile and are served in one shot by
# GET /api/shops/<pk>/storefront/ (see products/storefront.py).


class VendorGalleryImage(models.Model):
    """One photo in the shop's gallery — storefront, warehouse, team, event…

    Rendered as a masonry grid with a lightbox on the shop detail page.
    Vendors upload these from the shop editor; admins can also manage them
    from the Django admin inline.
    """
    vendor = models.ForeignKey(
        VendorProfile, on_delete=models.CASCADE, related_name='gallery_images',
    )
    image = models.ImageField(upload_to='vendors/gallery/')
    caption_en = models.CharField(max_length=140, blank=True, default='')
    caption_rw = models.CharField(max_length=140, blank=True, default='')
    order = models.PositiveIntegerField(default=0, help_text='Lower = displayed first.')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['order', 'id']
        verbose_name = 'Vendor Gallery Image'
        verbose_name_plural = 'Vendor Gallery Images'

    def __str__(self):
        return f'{self.vendor.shop_name} — gallery #{self.pk}'


class VendorFaq(models.Model):
    """Bilingual shop-level FAQ row, rendered as an accordion.

    Distinct from products.ServiceFaq, which is scoped to a single service.
    """
    vendor = models.ForeignKey(
        VendorProfile, on_delete=models.CASCADE, related_name='faqs',
    )
    question_en = models.CharField(max_length=200, blank=True, default='')
    answer_en = models.TextField(blank=True, default='')
    question_rw = models.CharField(max_length=200, blank=True, default='')
    answer_rw = models.TextField(blank=True, default='')
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['order', 'id']
        verbose_name = 'Vendor FAQ'
        verbose_name_plural = 'Vendor FAQs'

    def __str__(self):
        return (self.question_en or self.question_rw or 'FAQ')[:60]


class VendorHighlight(models.Model):
    """A "Why Choose Us" selling point.

    ``icon`` is a stable slug, not a class name — the frontend maps it to a
    react-icons component. Unknown slugs fall back to a generic check icon,
    so adding a new slug here never breaks a deployed frontend.
    """
    ICON_CHOICES = (
        ('SHIELD',    'Shield — authenticity / guarantee'),
        ('TRUCK',     'Truck — delivery'),
        ('MEDAL',     'Medal — quality / top rated'),
        ('HEADSET',   'Headset — customer support'),
        ('LOCK',      'Lock — secure payment'),
        ('CLOCK',     'Clock — fast response'),
        ('UNDO',      'Undo — easy returns'),
        ('TAG',       'Tag — best price'),
        ('CERTIFICATE', 'Certificate — warranty'),
        ('LEAF',      'Leaf — natural / organic'),
        ('TOOLS',     'Tools — installation / service'),
        ('CHECK',     'Check — generic'),
    )

    vendor = models.ForeignKey(
        VendorProfile, on_delete=models.CASCADE, related_name='highlights',
    )
    icon = models.CharField(max_length=20, choices=ICON_CHOICES, default='CHECK')
    title_en = models.CharField(max_length=80, blank=True, default='')
    title_rw = models.CharField(max_length=80, blank=True, default='')
    subtitle_en = models.CharField(max_length=140, blank=True, default='')
    subtitle_rw = models.CharField(max_length=140, blank=True, default='')
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['order', 'id']
        verbose_name = 'Vendor Highlight (Why Choose Us)'
        verbose_name_plural = 'Vendor Highlights (Why Choose Us)'

    def __str__(self):
        return (self.title_en or self.title_rw or self.icon)[:60]


class VendorBusinessHour(models.Model):
    """Opening hours for one weekday.

    A vendor may define at most one row per weekday (enforced by the unique
    constraint). ``is_closed`` wins over the times, so a closed Sunday is a
    single row with is_closed=True and both times null.
    """
    DAY_CHOICES = (
        (0, 'Monday'), (1, 'Tuesday'), (2, 'Wednesday'), (3, 'Thursday'),
        (4, 'Friday'), (5, 'Saturday'), (6, 'Sunday'),
    )

    vendor = models.ForeignKey(
        VendorProfile, on_delete=models.CASCADE, related_name='business_hours',
    )
    day = models.PositiveSmallIntegerField(choices=DAY_CHOICES)
    opens_at = models.TimeField(null=True, blank=True)
    closes_at = models.TimeField(null=True, blank=True)
    is_closed = models.BooleanField(default=False)

    class Meta:
        ordering = ['day']
        unique_together = [('vendor', 'day')]
        verbose_name = 'Vendor Business Hour'
        verbose_name_plural = 'Vendor Business Hours'

    def __str__(self):
        if self.is_closed:
            return f'{self.get_day_display()}: Closed'
        return f'{self.get_day_display()}: {self.opens_at}–{self.closes_at}'


class VendorPolicy(models.Model):
    """A single store policy paragraph — delivery, returns, warranty, etc.

    Surfaced both in the Store Information block and the store footer.
    """
    KIND_CHOICES = (
        ('DELIVERY', 'Delivery / Shipping'),
        ('RETURNS',  'Returns & Refunds'),
        ('WARRANTY', 'Warranty'),
        ('PAYMENT',  'Payment Methods'),
        ('PRIVACY',  'Privacy'),
        ('TERMS',    'Terms & Conditions'),
        ('OTHER',    'Other'),
    )

    vendor = models.ForeignKey(
        VendorProfile, on_delete=models.CASCADE, related_name='policies',
    )
    kind = models.CharField(max_length=12, choices=KIND_CHOICES, default='OTHER')
    title_en = models.CharField(max_length=100, blank=True, default='')
    title_rw = models.CharField(max_length=100, blank=True, default='')
    body_en = models.TextField(blank=True, default='')
    body_rw = models.TextField(blank=True, default='')
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['order', 'id']
        verbose_name = 'Vendor Policy'
        verbose_name_plural = 'Vendor Policies'

    def __str__(self):
        return f'{self.vendor.shop_name} — {self.get_kind_display()}'


class VendorPromotion(models.Model):
    """A time-boxed campaign: announcement strip or full promotional banner.

    ``placement`` decides where it renders:
      ANNOUNCEMENT — thin bar directly under the navbar (text + optional CTA)
      BANNER       — full-width promotional card between product sections

    A promotion is only served to the storefront when ``is_live`` is true:
    is_active AND (starts_at is null or past) AND (ends_at is null or future).
    ``ends_at`` also drives the frontend countdown timer — no separate field.
    """
    PLACEMENT_ANNOUNCEMENT = 'ANNOUNCEMENT'
    PLACEMENT_BANNER = 'BANNER'
    PLACEMENT_CHOICES = (
        (PLACEMENT_ANNOUNCEMENT, 'Announcement bar'),
        (PLACEMENT_BANNER, 'Promotional banner'),
    )

    vendor = models.ForeignKey(
        VendorProfile, on_delete=models.CASCADE, related_name='promotions',
    )
    placement = models.CharField(
        max_length=15, choices=PLACEMENT_CHOICES, default=PLACEMENT_BANNER,
    )
    badge_en = models.CharField(
        max_length=40, blank=True, default='',
        help_text='Small eyebrow label, e.g. "FLASH SALE".',
    )
    badge_rw = models.CharField(max_length=40, blank=True, default='')
    title_en = models.CharField(max_length=120, blank=True, default='')
    title_rw = models.CharField(max_length=120, blank=True, default='')
    subtitle_en = models.CharField(max_length=200, blank=True, default='')
    subtitle_rw = models.CharField(max_length=200, blank=True, default='')
    image = models.ImageField(upload_to='vendors/promotions/', blank=True, null=True)
    cta_label_en = models.CharField(max_length=40, blank=True, default='')
    cta_label_rw = models.CharField(max_length=40, blank=True, default='')
    cta_url = models.CharField(
        max_length=500, blank=True, default='',
        help_text='Absolute URL, or a relative path like /store/myshop#products.',
    )
    # Two short reassurances shown beside the offer — "Free Delivery in
    # Kigali", "Quality Guaranteed". They belong to the promotion rather than
    # the shop because they qualify this offer: free delivery may hold for the
    # weekend sale and not in general. Icons reuse VendorHighlight.ICON_CHOICES
    # so the storefront's existing icon map covers them, and an unrecognised
    # slug falls back to a check mark instead of breaking the banner.
    perk_1_icon = models.CharField(
        max_length=20, choices=VendorHighlight.ICON_CHOICES, blank=True, default='',
    )
    perk_1_label_en = models.CharField(max_length=60, blank=True, default='')
    perk_1_label_rw = models.CharField(max_length=60, blank=True, default='')
    perk_2_icon = models.CharField(
        max_length=20, choices=VendorHighlight.ICON_CHOICES, blank=True, default='',
    )
    perk_2_label_en = models.CharField(max_length=60, blank=True, default='')
    perk_2_label_rw = models.CharField(max_length=60, blank=True, default='')
    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(
        null=True, blank=True,
        help_text='Also drives the storefront countdown timer when set.',
    )
    is_active = models.BooleanField(default=True)
    order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['order', '-created_at']
        verbose_name = 'Vendor Promotion'
        verbose_name_plural = 'Vendor Promotions'

    def __str__(self):
        return f'{self.vendor.shop_name} — {(self.title_en or self.title_rw or self.placement)[:40]}'

    @property
    def is_live(self):
        if not self.is_active:
            return False
        now = timezone.now()
        if self.starts_at and self.starts_at > now:
            return False
        if self.ends_at and self.ends_at <= now:
            return False
        return True


class VendorFollower(models.Model):
    """A customer following a shop. Drives the hero's "Followers" stat and
    the Follow / Following toggle button.
    """
    vendor = models.ForeignKey(
        VendorProfile, on_delete=models.CASCADE, related_name='followers',
    )
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name='followed_shops',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        unique_together = [('vendor', 'user')]
        verbose_name = 'Vendor Follower'
        verbose_name_plural = 'Vendor Followers'

    def __str__(self):
        return f'{self.user_id} follows {self.vendor_id}'


class VendorNewsletterSubscriber(models.Model):
    """An email captured by the storefront newsletter box.

    Only reachable when the vendor has opted in via
    ``VendorProfile.newsletter_enabled``.
    """
    vendor = models.ForeignKey(
        VendorProfile, on_delete=models.CASCADE, related_name='newsletter_subscribers',
    )
    email = models.EmailField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        unique_together = [('vendor', 'email')]
        verbose_name = 'Vendor Newsletter Subscriber'
        verbose_name_plural = 'Vendor Newsletter Subscribers'

    def __str__(self):
        return f'{self.email} → {self.vendor_id}'
