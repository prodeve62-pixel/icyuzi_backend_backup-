import logging

from rest_framework import serializers
from rest_framework_simplejwt.serializers import TokenObtainPairSerializer
from rest_framework_simplejwt.tokens import RefreshToken
from django.conf import settings as django_settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.db import DatabaseError, OperationalError
from .storefront_serializers import subscription_status_for
from .handles import handle_problem, normalize_handle, shop_url
from .models import (
    VendorProfile, VendorSubscription, TargetedPremiumBrand, VendorSocialLink,
    UserSettings, VendorFollower,
)
from config.image_utils import safe_image_url

User = get_user_model()

_login_log = logging.getLogger('users.login')


def _issue_refresh_token(user):
    """Issue a JWT refresh token for the user.

    Normally delegates to RefreshToken.for_user(user), which — when
    BLACKLIST_AFTER_ROTATION is enabled — writes an OutstandingToken row
    so the token can later be revoked. If that write hangs / fails (the
    MySQL connection wedge we observed on Railway), we degrade gracefully:
    issue a valid-but-unblacklistable token so the user can still log in.
    Access tokens are short-lived (30 min) so the security cost is
    bounded; refresh-token revocation simply won't work for this session.
    """
    try:
        return RefreshToken.for_user(user)
    except (OperationalError, DatabaseError) as exc:
        _login_log.error(
            'OutstandingToken write failed for user_id=%s; issuing '
            'unblacklistable token. Underlying error: %s',
            user.pk, exc,
        )
        token = RefreshToken()
        user_id_field = getattr(django_settings, 'SIMPLE_JWT', {}).get('USER_ID_FIELD', 'id')
        user_id_claim = getattr(django_settings, 'SIMPLE_JWT', {}).get('USER_ID_CLAIM', 'user_id')
        token[user_id_claim] = getattr(user, user_id_field, user.pk)
        return token


class EmailTokenObtainPairSerializer(TokenObtainPairSerializer):
    """Custom JWT serializer that accepts email OR username for login"""
    username_field = 'email'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Accept any text in the 'email' field (email address or username)
        self.fields['email'] = serializers.CharField(label='Email or Username')

    def validate(self, attrs):
        import logging as _stdlib_logging
        _log = _stdlib_logging.getLogger('users.login')

        # Support 'email', 'username', or 'identifier' from the frontend
        credential = (
            attrs.get('email') or
            attrs.get('username') or
            attrs.get('identifier') or
            ''
        ).strip()
        password = attrs.get('password', '')

        if not credential:
            raise serializers.ValidationError({'email': 'This field is required.'})
        if not password:
            raise serializers.ValidationError({'password': 'This field is required.'})

        # Case-insensitive lookup: try email first, then username, then phone
        user = (
            User.objects.filter(email__iexact=credential).first() or
            User.objects.filter(username__iexact=credential).first() or
            # Some users registered with phone-only — accept that too.
            User.objects.filter(phone_number=credential).first()
        )

        if not user:
            # Log to Railway so we can tell unknown-user from wrong-password
            # without leaking the distinction to the client.
            _log.info('Login failed: no user found for credential=%r', credential)
            raise serializers.ValidationError({'detail': 'Invalid credentials. Please try again.'})

        if not user.is_active:
            _log.info('Login failed: user %s is_active=False', user.email)
            raise serializers.ValidationError({'detail': 'This account has been deactivated.'})

        if not user.check_password(password):
            _log.info('Login failed: bad password for user_id=%s email=%s', user.id, user.email)
            raise serializers.ValidationError({'detail': 'Invalid credentials. Please try again.'})

        _log.info('Login OK: user_id=%s email=%s', user.id, user.email)

        # Email verification gate: refuse to issue tokens to users who have
        # not proven ownership of their email address. Existing users were
        # grandfathered in by migration 0034; only accounts created after
        # that migration that haven't yet completed verification get blocked.
        # We return (not raise) the structured payload so the view can emit
        # a clean 400 with proper booleans, not DRF's list-wrapped error shape.
        if not user.email_verified:
            return {
                'requires_verification': True,
                'email': user.email,
                'detail': 'Please verify your email address before logging in.',
            }

        # When 2FA is active, don't issue tokens yet — return a short-lived
        # signed token the client must exchange after passing the TOTP check.
        if user.is_2fa_enabled:
            temp_token = signing.dumps(
                {'user_id': user.id},
                salt='2fa-login',
            )
            return {'requires_2fa': True, 'temp_token': temp_token}

        refresh = _issue_refresh_token(user)
        return {
            'refresh': str(refresh),
            'access': str(refresh.access_token),
            # Explicit `false` so mobile clients that look at field presence
            # (rather than the value) can't mis-classify a non-2FA login as
            # needing the OTP step.
            'requires_2fa': False,
            # Include the same minimal user block the Google login path
            # returns. Saves the mobile client a follow-up GET /profile/
            # call and keeps the two login flows isomorphic so the post-
            # login routing logic doesn't have to branch.
            'user': {
                'id': user.id,
                'email': user.email,
                'username': user.username,
                'first_name': user.first_name,
                'last_name': user.last_name,
                'role': user.role,
                'is_2fa_enabled': user.is_2fa_enabled,
                'email_verified': user.email_verified,
            },
        }



class VendorSubscriptionSerializer(serializers.ModelSerializer):
    vendor_name = serializers.CharField(source='vendor.shop_name', read_only=True)
    is_expired = serializers.SerializerMethodField()
    days_remaining = serializers.SerializerMethodField()
    package = serializers.CharField()
    plan_name = serializers.SerializerMethodField()
    computed_status = serializers.SerializerMethodField()
    user = serializers.IntegerField(source='vendor.user.id', read_only=True)
    user_email = serializers.CharField(source='vendor.user.email', read_only=True)
    # Explicit aliases so the frontend has unambiguous field names
    transaction_id = serializers.CharField(source='payment_reference', read_only=True)
    payment_phone_number = serializers.CharField(source='payment_phone', read_only=True)

    # Human-readable labels for each package key.
    # BASIC is the retired 3,000 RWF tier — kept here so historical
    # subscriptions still render a sensible label.
    PLAN_LABELS = {
        'STANDARD': 'Basic – 5,000 RWF/month',
        'PREMIUM':  'VIP – 10,000 RWF/month',
        'BUSINESS': 'Enterprise – 40,000 RWF/month',
        'BASIC':    'Basic (legacy) – 3,000 RWF/month',
    }

    class Meta:
        model = VendorSubscription
        fields = [
            'id', 'vendor', 'vendor_name', 'user', 'user_email',
            'package', 'plan_name', 'months', 'discount_percent', 'amount',
            'payment_reference', 'transaction_id',
            'payment_phone', 'payment_phone_number',
            'payer_name', 'payment_message', 'payment_proof',
            'status', 'computed_status', 'is_active', 'start_date', 'end_date',
            'created_at', 'updated_at', 'approved_at',
            'is_expired', 'days_remaining',
        ]
        read_only_fields = ['id', 'status', 'is_active', 'start_date', 'end_date', 'approved_at',
                            'discount_percent']

    def get_plan_name(self, obj):
        """Human-readable plan label that includes multi-month duration and discount."""
        base = self.PLAN_LABELS.get(obj.package, obj.package)
        try:
            months = int(obj.months or 1)
        except (TypeError, ValueError):
            months = 1
        if months > 1:
            try:
                discount = int(obj.discount_percent or 0)
            except (TypeError, ValueError):
                discount = 0
            return f'{base} × {months} months ({discount}% off)'
        return base

    def get_computed_status(self, obj):
        """
        Standardised 4-state status for the frontend:
          PENDING  – awaiting finance review
          APPROVED – active, not yet expired
          EXPIRED  – was approved but end_date has passed
          REJECTED – declined
        """
        if obj.status == 'APPROVED' and obj.is_expired():
            return 'EXPIRED'
        return obj.status

    def get_is_expired(self, obj):
        return obj.is_expired()

    def get_days_remaining(self, obj):
        if obj.end_date and not obj.is_expired():
            from django.utils import timezone
            delta = obj.end_date - timezone.now().date()
            return delta.days
        return 0


class VendorSocialLinkSerializer(serializers.ModelSerializer):
    """Read-side representation of one social-media presence."""
    class Meta:
        model = VendorSocialLink
        fields = ['id', 'platform', 'url', 'label', 'order']
        read_only_fields = ['id']


class VendorProfileSerializer(serializers.ModelSerializer):
    profile_image = serializers.SerializerMethodField()
    cover_image = serializers.SerializerMethodField()
    province_name_en = serializers.SerializerMethodField()
    province_name_rw = serializers.SerializerMethodField()
    district_name_en = serializers.SerializerMethodField()
    district_name_rw = serializers.SerializerMethodField()
    sector_name_en = serializers.SerializerMethodField()
    sector_name_rw = serializers.SerializerMethodField()
    category_name_en = serializers.SerializerMethodField()
    category_name_rw = serializers.SerializerMethodField()
    category_slug = serializers.SerializerMethodField()
    category_image = serializers.SerializerMethodField()
    subscription_status = serializers.SerializerMethodField()
    grace_period_hours_left = serializers.SerializerMethodField()
    plan_name = serializers.SerializerMethodField()
    latest_subscription = serializers.SerializerMethodField()
    owner_name = serializers.SerializerMethodField()
    top_products = serializers.SerializerMethodField()
    username = serializers.CharField(source='user.username', read_only=True)
    email = serializers.CharField(source='user.email', read_only=True)
    product_count = serializers.IntegerField(read_only=True, default=0)
    total_views = serializers.IntegerField(read_only=True, default=0)
    # Explicit boolean fields so the frontend always receives true/false, never null/string.
    is_approved = serializers.BooleanField(read_only=True)
    # Admin-curated override that pins the shop into the /shops "Featured"
    # strip even when its subscription tier wouldn't normally qualify.
    # Read-only here; toggled only via the admin /toggle-featured/ endpoint.
    is_featured = serializers.BooleanField(read_only=True)
    # shop_type aliases — save the frontend from repeatedly comparing
    # strings. `is_wholesale` stays true ONLY for pure-wholesale shops
    # (legacy meaning). A shop that does BOTH exposes does_retail AND
    # does_wholesale so the UI can show a combined badge and decide
    # wholesale styling per product instead of shop-wide.
    is_wholesale = serializers.SerializerMethodField()
    does_retail = serializers.SerializerMethodField()
    does_wholesale = serializers.SerializerMethodField()
    is_verified = serializers.BooleanField(source='user.is_verified', read_only=True)
    # Kinyarwanda Agreement fields — SerializerMethodField so a missing DB
    # column (pre-migration) returns null instead of crashing the request.
    trial_expiry = serializers.SerializerMethodField()
    # True when the shop is currently visible (on trial OR active paid plan).
    # Mirrors _public_shop_q() so the frontend can gate UI without a second call.
    is_active_subscription = serializers.SerializerMethodField()
    # True for both paid subscribers AND vendors on their 24-hour free trial.
    # Use this to gate Analytics, Studio, Delivery, and other premium dashboard features.
    has_full_access = serializers.SerializerMethodField()
    # Admin-facing billing label: "Premium" | "Trial" | "Expired"
    billing_status = serializers.SerializerMethodField()
    # Storefront detail-page metrics — drive the "230 orders completed" pill
    # and the stats strip ("4.8 ★ 124 reviews", etc.) on product/service pages.
    completed_orders = serializers.SerializerMethodField()
    vendor_rating = serializers.SerializerMethodField()
    vendor_review_count = serializers.SerializerMethodField()
    # ── Aggregate visit counter (premium-brand pill) ──────────────────────
    # We OVERRIDE the model's `total_visits` column in the read serializer
    # so the homepage carousel surfaces every kind of brand interaction —
    # not just the events bumped by /track-brand-visit/ (which only counts
    # from-now-forward and is why brand cards were showing "0").
    #
    # The returned number is the sum of:
    #   - total_visits        (new direct events: CTAs, social, website, booking)
    #   - shop view_count     (visits to the shop's storefront page)
    #   - sum of products' view_count   (every product/service detail-page open)
    #   - whatsapp_clicks + whatsapp_order_count (legacy WhatsApp engagement)
    #
    # `visit_breakdown` gives admins / future analytics access to the
    # individual components for debugging or per-source charts.
    total_visits     = serializers.SerializerMethodField()
    visit_breakdown  = serializers.SerializerMethodField()
    # Multiple social-media presences. Read side is a nested list; write side
    # accepts a JSON-encoded string in `social_links_data` so the same payload
    # works for both multipart/form-data (vendor profile editor) and JSON
    # API consumers.
    social_links = VendorSocialLinkSerializer(many=True, read_only=True)
    social_links_data = serializers.CharField(
        write_only=True, required=False, allow_blank=True,
        help_text='JSON-encoded list of {platform, url, label?, order?} objects.',
    )
    # ── Storefront presentation ──────────────────────────────────────────
    # Scalars only. The heavy nested collections (gallery, FAQs, highlights,
    # business hours, policies, promotions) are deliberately NOT here — they
    # would fire six extra queries per shop on every /api/shops/ list page.
    # They are served by GET /api/shops/<pk>/storefront/ instead.
    video_thumbnail = serializers.SerializerMethodField()
    follower_count = serializers.SerializerMethodField()
    is_following = serializers.SerializerMethodField()
    # https://<handle>.icyuzi.rw — built server-side so the web, mobile and
    # email clients never assemble shop links themselves.
    shop_url = serializers.SerializerMethodField()

    class Meta:
        model = VendorProfile
        fields = [
            'id', 'user_id', 'username', 'email', 'owner_name',
            'shop_name', 'profile_image', 'cover_image',
            'phone_number', 'payment_phone', 'payment_name', 'whatsapp_number',
            'address', 'tin_number', 'tin_file', 'description_en', 'description_rw',
            'is_approved', 'is_featured', 'is_verified', 'subscription_expiry', 'vendor_tier',
            'shop_type', 'is_wholesale', 'does_retail', 'does_wholesale',
            'handle', 'shop_url', 'view_count', 'product_count', 'total_views',
            'total_visits', 'visit_breakdown',
            'created_at', 'trial_expiry', 'is_active_subscription',
            'has_accepted_kinyarwanda_terms', 'has_accepted_terms',
            'vendor_tier', 'top_products',
            'category', 'category_name_en', 'category_name_rw', 'category_slug', 'category_image',
            'province', 'district', 'sector',
            # Exact shop pin — the pickup point drivers navigate to. Writable
            # so the vendor can drop/update it from shop settings.
            'latitude', 'longitude',
            'province_name_en', 'province_name_rw',
            'district_name_en', 'district_name_rw',
            'sector_name_en', 'sector_name_rw',
            'subscription_status', 'grace_period_hours_left', 'plan_name', 'latest_subscription',
            'top_products', 'has_full_access', 'billing_status',
            'experience_years', 'response_time_minutes',
            'completed_orders', 'vendor_rating', 'vendor_review_count',
            # Business type + external links — drive the homepage's
            # premium-brands showcase CTAs (Hotel → Booking + Catalogue,
            # Restaurant → Reserve + Catalogue, others → Visit Shop).
            'business_type', 'website_url', 'booking_url',
            # Multi-platform social presence. social_links is read-only;
            # social_links_data is the write-only JSON-string mirror.
            'social_links', 'social_links_data',
            # Storefront presentation scalars — every one optional; the
            # frontend hides the section it drives when blank/null.
            'slogan_en', 'slogan_rw', 'founded_year', 'email_public',
            'video_url', 'video_title_en', 'video_title_rw', 'video_thumbnail',
            'payment_methods', 'delivery_coverage_en', 'delivery_coverage_rw',
            'newsletter_enabled',
            # Shop website checkout: offer cash on delivery (off by default).
            'accepts_pay_on_delivery',
            'follower_count', 'is_following',
        ]
        read_only_fields = [
            'id', 'user_id', 'is_approved', 'is_verified',
            'subscription_expiry', 'view_count', 'total_visits', 'visit_breakdown',
            'created_at', 'trial_expiry',
            # Contract acceptance is set only via /vendor/accept-contract/,
            # never through a profile update.
            'has_accepted_terms', 'has_accepted_kinyarwanda_terms',
        ]

    def update(self, instance, validated_data):
        # profile_image and cover_image are SerializerMethodFields (read-only URL
        # getters), so they are stripped from validated_data before reaching here.
        # Read the raw uploaded files directly from the request instead.
        request = self.context.get('request')
        if request:
            profile_img = request.FILES.get('profile_image')
            cover_img = request.FILES.get('cover_image')
        else:
            profile_img = cover_img = None

        # Pop the write-only social_links_data field before super().update()
        # so the ModelSerializer doesn't choke on it; we sync the related table
        # manually below.
        social_payload_raw = validated_data.pop('social_links_data', None)

        instance = super().update(instance, validated_data)

        update_fields = []
        if profile_img:
            instance.profile_image = profile_img
            update_fields.append('profile_image')
        if cover_img:
            instance.cover_image = cover_img
            update_fields.append('cover_image')
        if update_fields:
            instance.save(update_fields=update_fields)

        # Sync social_links if the editor sent any payload (even an empty
        # list — that's how the vendor clears all their socials).
        if social_payload_raw is not None:
            self._sync_social_links(instance, social_payload_raw)

        return instance

    def _sync_social_links(self, instance, raw_payload):
        """Replace the vendor's social_links with the parsed payload.

        Accepts:
          - JSON string (multipart form-data path)
          - Empty string / 'null' / '[]' — clears all rows
          - A real list (JSON-body path)
        """
        import json as _json
        if isinstance(raw_payload, (list, tuple)):
            entries = list(raw_payload)
        elif isinstance(raw_payload, str):
            stripped = raw_payload.strip()
            if not stripped or stripped.lower() == 'null':
                entries = []
            else:
                try:
                    parsed = _json.loads(stripped)
                except _json.JSONDecodeError as exc:
                    raise serializers.ValidationError(
                        {'social_links_data': f'Invalid JSON: {exc}'}
                    )
                if parsed is None:
                    entries = []
                elif isinstance(parsed, list):
                    entries = parsed
                else:
                    raise serializers.ValidationError(
                        {'social_links_data': 'Expected a JSON list of social-link objects.'}
                    )
        else:
            raise serializers.ValidationError(
                {'social_links_data': 'Unsupported type; expected a JSON string or list.'}
            )

        # Validate every entry up front so a bad entry never produces a partial
        # write (we delete-all-then-insert below).
        valid_platforms = {choice[0] for choice in VendorSocialLink.PLATFORM_CHOICES}
        normalised = []
        for idx, entry in enumerate(entries):
            if not isinstance(entry, dict):
                raise serializers.ValidationError(
                    {'social_links_data': f'Entry {idx}: expected object, got {type(entry).__name__}.'}
                )
            url = (entry.get('url') or '').strip()
            if not url:
                # Skip blank rows — the editor may submit a half-filled row.
                continue
            platform = (entry.get('platform') or 'OTHER').strip().upper()
            if platform not in valid_platforms:
                platform = 'OTHER'
            label = (entry.get('label') or '').strip()[:80]
            order_raw = entry.get('order', idx)
            try:
                order = int(order_raw)
            except (TypeError, ValueError):
                order = idx
            normalised.append({
                'platform': platform,
                'url': url,
                'label': label,
                'order': max(order, 0),
            })

        # Replace-all is simplest and matches the vendor profile editor's
        # "the list you see is the list you save" semantics.
        instance.social_links.all().delete()
        for entry in normalised:
            VendorSocialLink.objects.create(vendor=instance, **entry)

    def get_top_products(self, obj):
        try:
            from products.models import Product
            request = self.context.get('request')
            qs = (
                Product.objects
                .filter(vendor=obj.user, is_active=True, images__isnull=False)
                .distinct()
                .prefetch_related('images')
                .order_by('-view_count')[:3]
            )
            result = []
            for p in qs:
                main_img = next((img for img in p.images.all() if img.is_main), p.images.first())
                image_url = None
                if main_img and main_img.image:
                    img_ts = getattr(main_img, 'created_at', None) or p.created_at
                    image_url = safe_image_url(main_img.image, request, created_at=img_ts)
                result.append({
                    'id': p.id,
                    'name_en': p.name_en,
                    'name_rw': p.name_rw,
                    'price': str(p.price),
                    'image': image_url,
                    'view_count': p.view_count,
                })
            return result
        except Exception:
            return []

    def get_profile_image(self, obj):
        try:
            if not obj.profile_image:
                return None
            # Do NOT pass created_at here. VendorProfile.created_at is the
            # vendor's registration date, not the image upload date. Legacy
            # Cloudinary images are stored as absolute URLs and are handled
            # by safe_image_url's absolute-URL passthrough. New R2 images
            # are relative paths and must go through the storage backend.
            return safe_image_url(obj.profile_image, self.context.get('request'))
        except Exception as e:
            print(f"[VendorProfileSerializer.get_profile_image] {e}")
            try:
                return obj.profile_image.url
            except Exception:
                return None

    def get_cover_image(self, obj):
        try:
            if not obj.cover_image:
                return None
            return safe_image_url(obj.cover_image, self.context.get('request'))
        except Exception as e:
            print(f"[VendorProfileSerializer.get_cover_image] {e}")
            try:
                return obj.cover_image.url
            except Exception:
                return None

    def get_video_thumbnail(self, obj):
        try:
            if not obj.video_thumbnail:
                return None
            return safe_image_url(obj.video_thumbnail, self.context.get('request'))
        except Exception:
            return None

    def get_follower_count(self, obj):
        """Number of customers following this shop.

        Prefers a `follower_count` annotation when the view supplied one, so
        list endpoints can avoid a per-row COUNT query.
        """
        annotated = getattr(obj, '_annotated_follower_count', None)
        if annotated is not None:
            return annotated
        try:
            return obj.followers.count()
        except Exception:
            return 0

    def get_is_following(self, obj):
        """True when the requesting user already follows this shop.

        Always False for anonymous visitors — the Follow button then renders
        in its "not yet following" state and prompts for login on tap.
        """
        request = self.context.get('request')
        user = getattr(request, 'user', None)
        if not (user and user.is_authenticated):
            return False
        try:
            return VendorFollower.objects.filter(vendor=obj, user=user).exists()
        except Exception:
            return False

    def get_trial_expiry(self, obj):
        try:
            return obj.trial_expiry
        except Exception:
            return None

    def get_is_active_subscription(self, obj):
        try:
            from django.utils import timezone
            from datetime import timedelta
            today = timezone.now().date()
            grace_cutoff = timezone.now() - timedelta(hours=24)
            on_paid = bool(
                obj.is_approved
                and obj.subscription_expiry
                and obj.subscription_expiry >= today
            )
            on_trial = (not obj.is_approved) and bool(
                obj.created_at and obj.created_at >= grace_cutoff
            )
            return bool(on_paid or on_trial)
        except Exception:
            return False

    def get_has_full_access(self, obj):
        """
        True when the vendor can use Analytics, Studio, Delivery, and all premium
        dashboard features — i.e. they have an active paid subscription OR are
        currently within their 24-hour free trial window.
        """
        try:
            from django.utils import timezone
            from datetime import timedelta
            today = timezone.now().date()
            grace_cutoff = timezone.now() - timedelta(hours=24)
            on_paid = bool(
                obj.is_approved
                and obj.subscription_expiry
                and obj.subscription_expiry >= today
            )
            on_trial = (not obj.is_approved) and bool(
                obj.created_at and obj.created_at >= grace_cutoff
            )
            return bool(on_paid or on_trial)
        except Exception:
            return False

    def get_billing_status(self, obj):
        """
        Admin-facing billing label — three strict values the dashboard renders:
          "Premium" — active paid subscription (BASIC / STANDARD / PREMIUM package)
          "Trial"   — admin-granted FREE_TRIAL sub OR automatic 24-hour trial window
          "Expired" — no active subscription and outside the trial window
        """
        try:
            from django.utils import timezone
            from datetime import timedelta
            today = timezone.now().date()
            grace_cutoff = timezone.now() - timedelta(hours=24)

            # Automatic 24-hour trial (no subscription row, never approved)
            on_auto_trial = (
                not obj.is_approved
                and obj.created_at
                and obj.created_at >= grace_cutoff
            )
            if on_auto_trial:
                return 'Trial'

            if obj.is_approved and obj.subscription_expiry and obj.subscription_expiry >= today:
                # Check whether the active sub is a FREE_TRIAL grant
                latest_active = obj.subscriptions.filter(
                    status='APPROVED', is_active=True
                ).order_by('-created_at').first()
                if latest_active and latest_active.package == 'FREE_TRIAL':
                    return 'Trial'
                return 'Premium'

            return 'Expired'
        except Exception:
            return 'Expired'

    def get_completed_orders(self, obj):
        """Number of distinct orders involving any product from this vendor.
        Used for the "230 orders completed" pill on the service detail page.
        Falls back to 0 if the orders app isn't reachable."""
        try:
            from orders.models import OrderItem
            return (
                OrderItem.objects
                .filter(product__vendor_id=obj.user_id)
                .values('order_id').distinct().count()
            )
        except Exception:
            return 0

    def get_vendor_rating(self, obj):
        """Average rating across every review on this vendor's products."""
        try:
            from django.db.models import Avg
            from products.models import Review
            avg = Review.objects.filter(product__vendor_id=obj.user_id).aggregate(a=Avg('rating')).get('a')
            return round(avg, 1) if avg is not None else None
        except Exception:
            return None

    def get_vendor_review_count(self, obj):
        try:
            from products.models import Review
            return Review.objects.filter(product__vendor_id=obj.user_id).count()
        except Exception:
            return 0

    # ── Visit-counter aggregation ────────────────────────────────────────
    def _compute_visit_breakdown(self, obj):
        """Return a dict of every signal that feeds the brand visit total.

        Every component falls back to 0 if the underlying column / model is
        missing — so this is safe to call even before all migrations have
        been applied (e.g. against a stale staging DB).

        The breakdown is what the brand-card pill aggregates and what
        `visit_breakdown` exposes for analytics / admin debugging.
        """
        if obj is None:
            return {
                'direct': 0, 'shop_views': 0, 'product_views': 0,
                'whatsapp': 0, 'total': 0,
            }

        # 1. Direct events from track-brand-visit/ (CTAs, social, website,
        #    booking) — the actual stored counter on the row.
        direct = 0
        try:
            direct = int(getattr(obj, 'total_visits', 0) or 0)
        except Exception:
            direct = 0

        # 2. Shop storefront page views — incremented when /shops/<pk>/ is
        #    fetched. Counts as a "Visit Shop" interaction.
        shop_views = 0
        try:
            shop_views = int(getattr(obj, 'view_count', 0) or 0)
        except Exception:
            shop_views = 0

        # 3. Product + service detail-page views. We sum the per-product
        #    `view_count` so every product OR service open registered against
        #    the vendor's catalogue counts as a visit to the brand.
        product_views = 0
        try:
            from django.db.models import Sum
            from django.db.models.functions import Coalesce
            from products.models import Product
            product_views = int(
                Product.objects
                .filter(vendor_id=obj.user_id)
                .aggregate(s=Coalesce(Sum('view_count'), 0))['s']
                or 0
            )
        except Exception:
            product_views = 0

        # 4. WhatsApp tap counters — these existed long before the new
        #    track-brand-visit endpoint. Roll them in so brands with strong
        #    WhatsApp engagement aren't shown a misleading "0".
        whatsapp = 0
        try:
            whatsapp = (
                int(getattr(obj, 'whatsapp_clicks', 0) or 0)
                + int(getattr(obj, 'whatsapp_order_count', 0) or 0)
            )
        except Exception:
            whatsapp = 0

        total = direct + shop_views + product_views + whatsapp
        return {
            'direct': direct,
            'shop_views': shop_views,
            'product_views': product_views,
            'whatsapp': whatsapp,
            'total': total,
        }

    def get_total_visits(self, obj):
        """Aggregated brand visit count — the number shown on the premium
        carousel pill. Defaults to 0 on any error so the pill never breaks
        the carousel render."""
        try:
            return self._compute_visit_breakdown(obj)['total']
        except Exception:
            return 0

    def get_visit_breakdown(self, obj):
        """Per-source decomposition of `total_visits` for admin / debugging.
        Frontend doesn't render this today, but the field is exposed so we
        can graph the channel mix later without changing the API surface."""
        try:
            return self._compute_visit_breakdown(obj)
        except Exception:
            return {'direct': 0, 'shop_views': 0, 'product_views': 0, 'whatsapp': 0, 'total': 0}

    def get_shop_url(self, obj):
        return shop_url(obj.handle)

    def validate_handle(self, value):
        if value in (None, ''):
            return value
        # A handle is the shop's subdomain (<handle>.icyuzi.rw), so it must be
        # a DNS label — see users/handles.py. A handle saved under the old,
        # looser rule is grandfathered: re-sending it unchanged (the profile
        # form PATCHes every field) must not block the rest of the save.
        if self.instance and value == self.instance.handle:
            return value
        value = normalize_handle(value)
        problem = handle_problem(value)
        if problem:
            raise serializers.ValidationError(problem)
        # Uniqueness check — exclude current instance on update
        qs = VendorProfile.objects.filter(handle=value)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError('This handle is already taken.')
        return value

    def get_subscription_status(self, obj):
        """Three-state label that mirrors _public_shop_q() exactly.

        The rule itself lives in users.storefront_serializers so the storefront
        payload can label related-store rows with the same answer without
        importing this module's serializer graph. Two copies of a visibility
        rule drift; one does not.
        """
        return subscription_status_for(obj)

    def get_grace_period_hours_left(self, obj):
        """
        Whole hours remaining in the 24-hour free trial window.
        Returns 0 once the trial has ended or the shop is on a paid plan.
        """
        try:
            from django.utils import timezone
            from datetime import timedelta
            if not obj.created_at or obj.is_approved:
                return 0
            expiry = obj.created_at + timedelta(hours=24)
            remaining = expiry - timezone.now()
            return max(0, int(remaining.total_seconds() // 3600))
        except Exception:
            return 0

    def get_plan_name(self, obj):
        """
        Human-readable plan label for the frontend subscription badge.
          'Free Trial'    — shop is in the 24-hour trial window (never approved)
          'Basic'         — active STANDARD subscription (5,000 RWF tier)
          'VIP'           — active PREMIUM subscription (10,000 RWF tier)
          'Enterprise'    — active BUSINESS subscription (40,000 RWF tier)
          'Basic (legacy)' — historical BASIC subscription (3,000 RWF; retired tier)
          None            — expired, no plan
        """
        _LABELS = {
            'STANDARD':   'Basic',
            'PREMIUM':    'VIP',
            'BUSINESS':   'Enterprise',
            'FREE_TRIAL': 'Free Trial',
            'BASIC':      'Basic (legacy)',
        }
        try:
            from django.utils import timezone
            from datetime import timedelta
            today = timezone.now().date()
            # New vendor in trial window — no subscription record needed
            if not obj.is_approved and obj.created_at and obj.created_at >= timezone.now() - timedelta(hours=24):
                return 'Free Trial'
            # Active paid (or admin-granted) subscription
            if obj.is_approved and obj.subscription_expiry and obj.subscription_expiry >= today:
                latest = obj.subscriptions.filter(status='APPROVED').order_by('-created_at').first()
                if latest:
                    return _LABELS.get(latest.package, latest.package)
            return None
        except Exception:
            return None

    def get_is_wholesale(self, obj):
        # Legacy pure-wholesale flag — stays false for BOTH shops so they
        # don't get the shop-wide wholesale-only treatment.
        return getattr(obj, 'shop_type', None) == 'WHOLESALE'

    def get_does_retail(self, obj):
        return getattr(obj, 'shop_type', None) in ('RETAIL', 'BOTH')

    def get_does_wholesale(self, obj):
        return getattr(obj, 'shop_type', None) in ('WHOLESALE', 'BOTH')

    def get_owner_name(self, obj):
        user = obj.user
        full_name = f"{user.first_name} {user.last_name}".strip()
        return full_name if full_name else user.username

    def get_latest_subscription(self, obj):
        """Get latest subscription details"""
        try:
            latest = obj.subscriptions.filter(status='APPROVED').order_by('-created_at').first()
            if latest:
                return VendorSubscriptionSerializer(latest).data
        except Exception:
            pass
        return None

    def get_province_name_en(self, obj):
        return getattr(obj.province, 'name_en', None) if obj.province else None

    def get_province_name_rw(self, obj):
        return getattr(obj.province, 'name_rw', None) if obj.province else None

    def get_district_name_en(self, obj):
        return getattr(obj.district, 'name_en', None) if obj.district else None

    def get_district_name_rw(self, obj):
        return getattr(obj.district, 'name_rw', None) if obj.district else None

    def get_sector_name_en(self, obj):
        return getattr(obj.sector, 'name_en', None) if obj.sector else None

    def get_sector_name_rw(self, obj):
        return getattr(obj.sector, 'name_rw', None) if obj.sector else None

    def get_category_name_en(self, obj):
        return getattr(obj.category, 'name_en', None) if obj.category else None

    def get_category_name_rw(self, obj):
        return getattr(obj.category, 'name_rw', None) if obj.category else None

    def get_category_slug(self, obj):
        return getattr(obj.category, 'slug', None) if obj.category else None

    def get_category_image(self, obj):
        try:
            if not obj.category or not obj.category.image:
                return None
            # Category has no `created_at` column — use `getattr` with a None
            # default. `safe_image_url` handles None gracefully and just falls
            # back to the storage backend's URL resolver.
            cat_created_at = getattr(obj.category, 'created_at', None)
            return safe_image_url(obj.category.image, self.context.get('request'), created_at=cat_created_at)
        except Exception as e:
            print(f"[VendorProfileSerializer.get_category_image] {e}")
            try:
                return obj.category.image.url
            except Exception:
                return None

    def get_top_products(self, obj):
        try:
            from products.models import Product
            request = self.context.get('request')
            qs = (
                Product.objects
                .filter(vendor=obj.user, is_active=True, images__isnull=False)
                .distinct()
                .order_by('-view_count')[:3]
            )
            results = []
            for p in qs:
                image_url = None
                try:
                    first_image = p.images.first()
                    if first_image and first_image.image:
                        try:
                            img_ts = getattr(first_image, 'created_at', None) or p.created_at
                            image_url = safe_image_url(first_image.image, request, created_at=img_ts)
                        except Exception as e:
                            print(f"[VendorProfileSerializer.get_top_products inner] {e}")
                            try:
                                image_url = first_image.image.url
                            except Exception:
                                image_url = None
                except Exception as e:
                    print(f"[VendorProfileSerializer.get_top_products image lookup] {e}")
                results.append({'id': p.id, 'name_en': p.name_en, 'price': str(p.price), 'image': image_url})
            return results
        except Exception as e:
            print(f"[VendorProfileSerializer.get_top_products] {e}")
            return []


class ProductCardVendorProfileSerializer(VendorProfileSerializer):
    """Lean vendor profile for product LIST payloads.

    The full `VendorProfileSerializer` is nested once per product card. Several
    of its fields run their own query per row, so a 24-product page paid for
    them 24 times over:

        latest_subscription   1 query/row   (subscriptions -> APPROVED -> latest)
        top_products          1 query/row   (+1 for that product's images)
        total_visits          2 queries/row (SUM of the vendor's product views)
        visit_breakdown       shares the same aggregate
        social_links          1 query/row
        follower_count        1 query/row
        completed_orders      1 query/row   (distinct OrderItem.order_id)
        vendor_rating         1 query/row
        vendor_review_count   1 query/row

    None of them are read on a product card — `git grep vendor_profile\\.` over
    the frontend shows the card only uses shop_name, handle, id, phone_number,
    whatsapp_number, payment_phone, payment_name, district_name_en and province.
    `completed_orders` is read only on the service DETAIL page, which keeps the
    full serializer.

    Everything the frontend does read is retained, so this is a strict subset —
    no card loses a field. The detail/retrieve path is untouched.

    This mirrors the decision already documented on `VendorProfileSerializer`'s
    storefront block: heavy per-row collections belong on the detail endpoint,
    not on every row of a list page.
    """

    class Meta(VendorProfileSerializer.Meta):
        # NOTE — `email`, `payment_phone` and `payment_name` were dropped in
        # August 2026. They are the vendor's mobile-money payout identity, and
        # a catalogue page was handing them to anonymous visitors for every
        # vendor on the page. Checkout, which genuinely needs them, now reads
        # them for the one vendor being paid from
        # `GET /api/shops/<vendor_user_id>/payment-details/`.
        fields = [
            'id', 'user_id', 'username', 'owner_name',
            'shop_name', 'profile_image',
            'phone_number', 'whatsapp_number',
            'address', 'description_en', 'description_rw',
            'is_approved', 'is_featured', 'is_verified',
            'subscription_expiry', 'vendor_tier',
            'shop_type', 'is_wholesale', 'does_retail', 'does_wholesale',
            'handle', 'shop_url', 'view_count', 'product_count', 'total_views',
            'created_at', 'trial_expiry', 'is_active_subscription',
            'has_accepted_kinyarwanda_terms', 'has_accepted_terms',
            'category', 'category_name_en', 'category_name_rw', 'category_slug',
            'province', 'district', 'sector',
            'latitude', 'longitude',
            'province_name_en', 'province_name_rw',
            'district_name_en', 'district_name_rw',
            'sector_name_en', 'sector_name_rw',
            'subscription_status', 'has_full_access',
            'experience_years', 'response_time_minutes',
            'business_type', 'website_url', 'booking_url',
            'slogan_en', 'slogan_rw',
        ]


class ShopCardSerializer(VendorProfileSerializer):
    """Lean vendor profile for the shop LIST payload (`GET /api/shops/`).

    Same problem as ProductCardVendorProfileSerializer, on a different
    endpoint: the homepage asks for 60 shops (src/app/page.js) and each row
    ran ~12 queries — 603 for one page, ~0.9-1.5 s of MySQL round trips.

    Two fixes here:

    1. Drop the fields no shop card reads — top_products, total_visits,
       visit_breakdown, completed_orders, vendor_rating, vendor_review_count,
       social_links, follower_count, is_following, billing_status. That is 452
       of the 603 queries. Verified by grepping `shop.<field>` access across
       the frontend's home, shops and ShopCard components.

    2. Resolve the subscription-derived fields from the prefetch cache instead
       of re-querying. `ShopViewSet.queryset` already does
       prefetch_related('subscriptions'), but the parent's
       `obj.subscriptions.filter(...)` issues a fresh query — calling .filter()
       on a prefetched manager never uses the cache. Sorting the cached list in
       Python reuses it and drops the remaining ~151 subscription queries.

    `latest_subscription`, `plan_name` and `subscription_status` are KEPT — the
    /shops page reads `shop.latest_subscription.package` for the tier badge.
    """

    class Meta(VendorProfileSerializer.Meta):
        fields = [f for f in VendorProfileSerializer.Meta.fields if f not in {
            'top_products', 'total_visits', 'visit_breakdown',
            'completed_orders', 'vendor_rating', 'vendor_review_count',
            'social_links', 'social_links_data',
            'follower_count', 'is_following', 'billing_status',
            # Payout identity and tax documents are not shop-directory data.
            'email', 'payment_phone', 'payment_name', 'tin_number', 'tin_file',
        }]

    def _cached_latest_approved(self, obj):
        """Latest APPROVED subscription, read from the prefetch cache.

        `obj.subscriptions.all()` hits the prefetched result set; .filter()
        would not. Falls back to a query only when the relation was not
        prefetched (e.g. a caller instantiating this serializer directly).
        """
        try:
            cache = getattr(obj, '_prefetched_objects_cache', None) or {}
            if 'subscriptions' in cache:
                approved = [s for s in cache['subscriptions'] if s.status == 'APPROVED']
                if not approved:
                    return None
                return max(
                    approved,
                    key=lambda s: (s.created_at is not None, s.created_at),
                )
            return obj.subscriptions.filter(status='APPROVED').order_by('-created_at').first()
        except Exception:
            return None

    def get_latest_subscription(self, obj):
        latest = self._cached_latest_approved(obj)
        if latest is None:
            return None
        try:
            return VendorSubscriptionSerializer(latest).data
        except Exception:
            return None

    def get_plan_name(self, obj):
        _LABELS = {
            'STANDARD':   'Basic',
            'PREMIUM':    'VIP',
            'BUSINESS':   'Enterprise',
            'FREE_TRIAL': 'Free Trial',
            'BASIC':      'Basic (legacy)',
        }
        try:
            from django.utils import timezone
            from datetime import timedelta
            today = timezone.now().date()
            if not obj.is_approved and obj.created_at and obj.created_at >= timezone.now() - timedelta(hours=24):
                return 'Free Trial'
            if obj.is_approved and obj.subscription_expiry and obj.subscription_expiry >= today:
                latest = self._cached_latest_approved(obj)
                if latest:
                    return _LABELS.get(latest.package, latest.package)
            return None
        except Exception:
            return None


class UserSettingsSerializer(serializers.ModelSerializer):
    """Read/write serializer for per-user app preferences (theme, language,
    notifications, shopping filters). Shared by the mobile app and the website."""

    class Meta:
        model = UserSettings
        fields = [
            'theme', 'language', 'notifications',
            'wholesale_only', 'shopping_location_label',
            'shopping_location_districts', 'updated_at',
        ]
        read_only_fields = ['updated_at']

    def validate_shopping_location_districts(self, value):
        if value in (None, ''):
            return []
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise serializers.ValidationError(
                'shopping_location_districts must be a list of district names.'
            )
        return value


class UserSerializer(serializers.ModelSerializer):
    vendor_profile = serializers.SerializerMethodField()
    settings = serializers.SerializerMethodField()
    has_signed_contract = serializers.BooleanField(read_only=True)
    # Single source of truth the frontend gate reads to decide whether to show
    # the vendor Partner Agreement modal. True when the contract has been
    # stamped on the User (contract_signed_at) OR the VendorProfile already has
    # has_accepted_terms=True — the latter covers vendors who accepted before
    # the User timestamp was being recorded, so the modal never re-appears for
    # anyone who has already signed, on any device.
    has_accepted_contract = serializers.SerializerMethodField()
    role = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            'id', 'username', 'email', 'role',
            'phone_number', 'payment_number',
            'national_id', 'address', 'contract_signed_at', 'has_signed_contract',
            'has_accepted_contract',
            'is_verified', 'is_superuser', 'vendor_profile', 'settings',
        ]
        read_only_fields = [
            'id', 'username', 'email',
            'role', 'is_verified', 'is_superuser', 'is_staff', 'is_active',
            'contract_signed_at', 'has_signed_contract',
        ]

    def get_settings(self, obj):
        try:
            return UserSettingsSerializer(UserSettings.for_user(obj)).data
        except Exception:
            return None

    def get_has_accepted_contract(self, obj):
        if obj.contract_signed_at is not None:
            return True
        try:
            return bool(obj.vendor_profile.has_accepted_terms)
        except VendorProfile.DoesNotExist:
            return False

    def get_role(self, obj):
        try:
            if obj.delivery_driver and obj.delivery_driver.is_active:
                return 'DRIVER'
        except Exception:
            pass
        return obj.role

    def get_vendor_profile(self, obj):
        try:
            vp = obj.vendor_profile
        except VendorProfile.DoesNotExist:
            return None
        try:
            return VendorProfileSerializer(vp, context=self.context).data
        except Exception:
            # Fall back to a minimal, safe representation to avoid bubbling serialization errors
            return {
                'id': getattr(vp, 'id', None),
                'shop_name': getattr(vp, 'shop_name', None),
                'profile_image': getattr(vp, 'profile_image', None) and getattr(vp.profile_image, 'url', None),
                'payment_phone': getattr(vp, 'payment_phone', None),
                'address': getattr(vp, 'address', None),
                'is_approved': getattr(vp, 'is_approved', None),
            }

    # VendorProfile nested helpers for null-safe access
    def _safe_name(self, related_obj, attr_name='name_en'):
        if not related_obj:
            return None
        return getattr(related_obj, attr_name, None)

class RegisterSerializer(serializers.ModelSerializer):
    # The frontend collects a single "Full name" field and sends it as
    # `username`. Treat it as a display name — split into first_name/last_name
    # and generate a unique URL-safe slug for User.username server-side so two
    # users with the same name never collide.
    # Declared explicitly (not via ModelSerializer auto-generation) so the
    # default UniqueValidator on User.username is bypassed — uniqueness is
    # enforced by our own slug-suffix logic in create().
    username = serializers.CharField(write_only=True, required=True, max_length=150)
    password = serializers.CharField(write_only=True)
    # Accepts either a real dict (JSON body) or a JSON string (multipart form-data).
    vendor_details = serializers.DictField(write_only=True, required=False)
    # Top-level multipart image uploads. The frontend POSTs them as separate
    # parts (not nested in vendor_details JSON) because multipart forms can't
    # carry a File inside a JSON string.
    profile_image = serializers.ImageField(write_only=True, required=False, allow_null=True)
    cover_image = serializers.ImageField(write_only=True, required=False, allow_null=True)

    class Meta:
        model = User
        fields = ['username', 'email', 'password', 'role', 'phone_number',
                  'vendor_details', 'profile_image', 'cover_image']
        # Privilege-escalation guard: these fields must never be set by a
        # registration request even if they are somehow included in the payload.
        read_only_fields = ['is_staff', 'is_superuser', 'is_active', 'is_verified',
                            'date_joined', 'last_login', 'groups', 'user_permissions']

    # Top-level shop fields the frontend may send flat (alongside account
    # fields) instead of nested in vendor_details. Promoted into
    # vendor_details by to_internal_value() so the create() path below
    # only has to deal with one shape.
    _VENDOR_FLAT_FIELDS = (
        'shop_name', 'name', 'shopName', 'shop', 'businessName', 'business_name',
        'payment_phone', 'paymentPhone', 'momo_number', 'momoNumber',
        'payment_name', 'paymentName',
        'whatsapp_number', 'whatsappNumber', 'whatsapp',
        'address', 'description', 'description_en', 'description_rw',
        'descriptionEn', 'descriptionRw',
        'category', 'category_id', 'categoryId',
        'province', 'province_id', 'provinceId',
        'district', 'district_id', 'districtId',
        'sector', 'sector_id', 'sectorId',
        'handle',
    )

    def to_internal_value(self, data):
        """
        Normalise the vendor payload into a single `vendor_details` dict so
        the rest of the pipeline only deals with one shape:

        1. If `vendor_details` arrives as a JSON string (multipart form-data),
           parse it.
        2. If the frontend sends shop fields flat at the top level instead of
           nested under `vendor_details`, gather them into vendor_details so
           the registration flow accepts both layouts.
        """
        import json as _json
        mutable = data.copy() if hasattr(data, 'copy') else dict(data)

        # The "username" field is treated as a display name (full name).
        # Accept the common alternative keys the frontend might send so
        # registration doesn't 400 with "username: This field may not be blank."
        if not (mutable.get('username') or '').strip():
            alt = (
                mutable.get('full_name')
                or mutable.get('fullName')
                or mutable.get('name')
                or mutable.get('display_name')
                or ''
            ).strip()
            if not alt:
                first = (mutable.get('first_name') or mutable.get('firstName') or '').strip()
                last = (mutable.get('last_name') or mutable.get('lastName') or '').strip()
                alt = f'{first} {last}'.strip()
            if alt:
                mutable['username'] = alt

        vd = mutable.get('vendor_details')
        if isinstance(vd, str) and vd.strip():
            try:
                vd = _json.loads(vd)
                mutable['vendor_details'] = vd
            except _json.JSONDecodeError as exc:
                raise serializers.ValidationError({'vendor_details': f'Invalid JSON: {exc}'})

        # Promote flat top-level shop fields into vendor_details. Only do this
        # for VENDOR registrations so customer signups aren't affected.
        role = (mutable.get('role') or '').strip().upper()
        if role == 'VENDOR':
            details = dict(vd) if isinstance(vd, dict) else {}
            for field in self._VENDOR_FLAT_FIELDS:
                if field in mutable and field not in details:
                    val = mutable.get(field)
                    # QueryDict.get returns the last value; lists pass through too.
                    if val not in (None, ''):
                        details[field] = val
            if details:
                mutable['vendor_details'] = details

        return super().to_internal_value(mutable)

    # Only these two roles may be self-selected at registration.
    # Every other role (ADMIN, MODERATOR, SUPPORT, FINANCE, AGENT, DRIVER, …)
    # must be assigned by an admin after the account is created.
    _ALLOWED_ROLES = {'CUSTOMER', 'VENDOR'}

    def validate_role(self, value):
        if value not in self._ALLOWED_ROLES:
            raise serializers.ValidationError(
                "Invalid role. Allowed values at registration: CUSTOMER, VENDOR."
            )
        return value

    def validate_email(self, value):
        """
        Reject duplicate registrations. Django's AbstractUser does not
        enforce email uniqueness at the DB level, so we enforce it here.

        Intentionally vague error message: we never confirm whether an
        address is already registered. Tells legit users to log in instead;
        denies attackers an easy account-enumeration oracle.
        """
        normalized = (value or '').strip().lower()
        if not normalized:
            raise serializers.ValidationError("Email is required.")
        if User.objects.filter(email__iexact=normalized).exists():
            raise serializers.ValidationError(
                "Could not create account. If you already have an account, "
                "please sign in or use the password reset flow."
            )
        return value

    def validate_phone_number(self, value):
        """Validate phone number is provided and in correct format"""
        if not value:
            raise serializers.ValidationError("Phone number is required.")
        
        # Clean the phone number
        cleaned = value.replace(' ', '').replace('-', '')
        
        # Check if it contains only digits and optional + prefix
        if not cleaned.replace('+', '').isdigit():
            raise serializers.ValidationError("Phone number must contain only digits.")
        
        # Check Rwanda format (optional)
        if not (cleaned.startswith('+250') or cleaned.startswith('250') or cleaned.startswith('07') or cleaned.startswith('+')):
            raise serializers.ValidationError("Please provide a valid phone number (e.g., +250788123456 or 0788123456).")
        
        return value

    def create(self, validated_data):
        vendor_details = validated_data.pop('vendor_details', None)
        profile_image = validated_data.pop('profile_image', None)
        cover_image = validated_data.pop('cover_image', None)

        # Hard clamp: regardless of what validated_data contains, only
        # CUSTOMER and VENDOR may be assigned at registration time.
        # This is the second line of defence after validate_role().
        role = validated_data.get('role', 'CUSTOMER')
        if role not in self._ALLOWED_ROLES:
            role = 'CUSTOMER'

        # Build first_name/last_name from the display name and generate a
        # unique URL-safe username slug. The user typed e.g. "John Smith" —
        # we save first_name="John", last_name="Smith", username="john-smith"
        # (or "john-smith-a3f9" if that slug is already taken). The user is
        # never shown a "username already exists" error.
        from django.utils.text import slugify
        import secrets

        full_name = (validated_data.get('username') or '').strip()
        parts = full_name.split(None, 1)
        first_name = parts[0] if parts else ''
        last_name = parts[1] if len(parts) > 1 else ''

        base_slug = slugify(full_name) or 'user'
        username = base_slug
        while User.objects.filter(username=username).exists():
            username = f'{base_slug}-{secrets.token_hex(2)}'

        user = User.objects.create_user(
            username=username,
            email=validated_data.get('email'),
            password=validated_data['password'],
            role=role,
            phone_number=validated_data.get('phone_number'),
            first_name=first_name,
            last_name=last_name,
        )

        if role == 'VENDOR':
            # vendor_details may be absent if the frontend sent neither nested
            # vendor_details nor any flat shop fields. Fall through to the
            # per-field required check below so the response calls out exactly
            # which shop fields are missing instead of a single vague message.
            details = dict(vendor_details) if vendor_details else {}

            # Normalise common camelCase / alternate keys the frontend might
            # send into the snake_case names the backend stores.  Each pair is
            # (alias_key, canonical_key) — only copied if the canonical isn't
            # already populated.
            _ALIASES = (
                ('name', 'shop_name'),
                ('shopName', 'shop_name'),
                ('shop', 'shop_name'),
                ('businessName', 'shop_name'),
                ('business_name', 'shop_name'),
                ('paymentPhone', 'payment_phone'),
                ('momo_number', 'payment_phone'),
                ('momoNumber', 'payment_phone'),
                ('paymentName', 'payment_name'),
                ('whatsappNumber', 'whatsapp_number'),
                ('whatsapp', 'whatsapp_number'),
                ('descriptionEn', 'description_en'),
                ('descriptionRw', 'description_rw'),
                ('province_id', 'province'),
                ('district_id', 'district'),
                ('sector_id', 'sector'),
                ('category_id', 'category'),
                ('categoryId', 'category'),
                ('provinceId', 'province'),
                ('districtId', 'district'),
                ('sectorId', 'sector'),
            )
            for alias, canonical in _ALIASES:
                if alias in details and canonical not in details:
                    val = details.pop(alias)
                    if val not in (None, ''):
                        details[canonical] = val
                elif alias in details:
                    details.pop(alias, None)

            # frontend sends `description` — map to `description_en`
            if 'description' in details and 'description_en' not in details:
                details['description_en'] = details.pop('description')
            # Ensure description_rw is always a string, never absent
            details.setdefault('description_rw', '')

            # TIN collection was removed from the form. If an older frontend
            # build still sends these, ignore them silently rather than 400.
            details.pop('tin_number', None)
            details.pop('tin_file', None)

            # Strip every field the backend controls exclusively so the
            # frontend can never accidentally (or maliciously) pre-set
            # subscription state, approval flags, or auto fields.
            _SYSTEM_FIELDS = {
                'is_approved', 'subscription_expiry', 'view_count',
                'created_at', 'updated_at', 'user', 'user_id',
                'onboarded_by', 'onboarded_by_id',
                'whatsapp_clicks', 'whatsapp_order_count',
                'is_verified', 'has_accepted_terms',
                'has_accepted_kinyarwanda_terms', 'vendor_tier',
                'handle', 'profile_image', 'cover_image',
            }
            for field in _SYSTEM_FIELDS:
                details.pop(field, None)

            # Required fields enforced at registration time. The model itself
            # leaves category / province / district nullable, but a real shop
            # is unusable without them — surface clean per-field 400s rather
            # than letting a half-populated row reach the database.
            REQUIRED_VENDOR_FIELDS = (
                'shop_name', 'payment_phone', 'address',
                'category', 'province', 'district',
            )
            missing = {
                f: ['This field is required.']
                for f in REQUIRED_VENDOR_FIELDS
                if not details.get(f)
            }
            if missing:
                user.delete()
                # Include the keys we actually received so the frontend / logs
                # can see exactly what was submitted vs. what we expected.
                # Helps diagnose alias mismatches without needing to inspect
                # raw network traffic.
                received_keys = sorted(details.keys()) if isinstance(details, dict) else []
                raise serializers.ValidationError({
                    'vendor_details': missing,
                    'vendor_details_received_keys': received_keys,
                })

            try:
                from products.models import Category
                from locations.models import Province, District, Sector

                fk_errors = {}

                def resolve_fk(field_name, model, details_dict):
                    """Resolve an FK by PK, falling back to a case-insensitive
                    name lookup so frontend dropdowns that submit the option
                    label (e.g. "Hotels") still register a valid shop."""
                    val = details_dict.get(field_name)
                    if val in (None, ''):
                        return None
                    # Try PK first when the value looks numeric.
                    try:
                        if isinstance(val, int) or (isinstance(val, str) and val.isdigit()):
                            instance = model.objects.get(pk=int(val))
                            details_dict[field_name] = instance
                            return None
                    except model.DoesNotExist:
                        pass
                    except Exception as e:
                        return str(e)
                    # Fall back to name lookup. Models in this project use
                    # name_en (Category, Province, District, Sector) as the
                    # primary label; some also have plain `name`.
                    if isinstance(val, str):
                        for name_field in ('name_en', 'name_rw', 'name'):
                            if hasattr(model, name_field):
                                instance = (
                                    model.objects
                                    .filter(**{f'{name_field}__iexact': val.strip()})
                                    .first()
                                )
                                if instance:
                                    details_dict[field_name] = instance
                                    return None
                    return f"Invalid {field_name}: {val}"

                for fname, mdl in (('category', Category), ('province', Province), ('district', District), ('sector', Sector)):
                    if fname in details:
                        err = resolve_fk(fname, mdl, details)
                        if err:
                            fk_errors[fname] = [err]

                if fk_errors:
                    user.delete()
                    raise serializers.ValidationError({'vendor_details': fk_errors})

                # File uploads are top-level multipart fields, not inside
                # vendor_details JSON. (TIN document removed.)
                if profile_image:
                    details['profile_image'] = profile_image
                if cover_image:
                    details['cover_image'] = cover_image

                VendorProfile.objects.create(user=user, **details)

            except serializers.ValidationError:
                raise
            except Exception as e:
                user.delete()
                raise serializers.ValidationError({'vendor_details': str(e)})

        # New users start unverified and must complete the email-verification
        # flow before they can log in. Send the verification code now.
        # Imported lazily to avoid a circular import (views imports serializers).
        from .views import send_verification_email
        send_verification_email(user)

        return user


class TargetedPremiumBrandSerializer(serializers.ModelSerializer):
    """
    Read+write serializer for TargetedPremiumBrand.
    logo / cover_image are writable ImageFields for multipart uploads;
    their read representation is an absolute URL.
    """
    logo_url = serializers.SerializerMethodField(read_only=True)
    cover_image_url = serializers.SerializerMethodField(read_only=True)
    category_name = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = TargetedPremiumBrand
        fields = ['id', 'name', 'logo', 'logo_url', 'cover_image', 'cover_image_url',
                  'is_active', 'created_at', 'category_name']
        read_only_fields = ['id', 'created_at', 'logo_url', 'cover_image_url', 'category_name']
        extra_kwargs = {
            'logo':         {'required': False, 'allow_null': True},
            'cover_image':  {'required': False, 'allow_null': True},
            'is_active':    {'default': True},
        }

    def get_category_name(self, obj):
        return None

    def get_logo_url(self, obj):
        try:
            if not obj.logo:
                return None
            return safe_image_url(obj.logo, self.context.get('request'), created_at=obj.created_at)
        except Exception as e:
            print(f"[TargetedPremiumBrandSerializer.get_logo_url] {e}")
            try:
                return obj.logo.url
            except Exception:
                return None

    def get_cover_image_url(self, obj):
        try:
            if not obj.cover_image:
                return None
            return safe_image_url(obj.cover_image, self.context.get('request'), created_at=obj.created_at)
        except Exception as e:
            print(f"[TargetedPremiumBrandSerializer.get_cover_image_url] {e}")
            try:
                return obj.cover_image.url
            except Exception:
                return None
