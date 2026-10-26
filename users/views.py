from rest_framework import generics, serializers, status, permissions, viewsets
from rest_framework.response import Response
from rest_framework.decorators import api_view, permission_classes, authentication_classes, parser_classes, throttle_classes
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework_simplejwt.views import TokenObtainPairView
from rest_framework_simplejwt.tokens import RefreshToken
from django.shortcuts import get_object_or_404
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.core.cache import cache
from django.core.mail import send_mail
from django.conf import settings
from django.utils import timezone
from django.db.models import Sum, Count, Q, F
# Re-export from products.views so the same correlated-subquery total_views
# annotation is used everywhere — see _shop_total_views_expr() docstring
# there for the join-cartesian bug it's working around.
from products.views import _shop_total_views_expr
from django.db.models.functions import TruncDate, Coalesce
from datetime import timedelta
import logging
import requests
import secrets
import hashlib

logger = logging.getLogger(__name__)
from .serializers import RegisterSerializer, UserSerializer, VendorSubscriptionSerializer, VendorProfileSerializer, EmailTokenObtainPairSerializer, TargetedPremiumBrandSerializer, UserSettingsSerializer
from .models import VendorProfile, VendorSubscription, TargetedPremiumBrand, UserSettings
from config.image_utils import safe_image_url
from .permissions import IsAdminRole, IsStaffRole, IsFinanceOrAdmin, IsSupportOrAdmin, IsModeratorOrAdmin, IsAdminOrCatalogManager, require_role
from .throttles import AuthRateThrottle
from .cookies import set_jwt_cookies, clear_jwt_cookies
from .handles import shop_url as build_shop_url

User = get_user_model()

class EmailTokenObtainPairView(TokenObtainPairView):
    """Custom JWT view that uses email instead of username"""
    serializer_class = EmailTokenObtainPairSerializer
    permission_classes = [AllowAny]
    throttle_classes = [AuthRateThrottle]

    def post(self, request, *args, **kwargs):
        from rest_framework_simplejwt.exceptions import TokenError, InvalidToken
        serializer = self.get_serializer(data=request.data)
        try:
            serializer.is_valid(raise_exception=True)
        except TokenError as e:
            raise InvalidToken(e.args[0])
        data = serializer.validated_data
        # Verification gate: serializer returns this shape (not raises) so we
        # can emit clean booleans in the response, not DRF list-wrapped errors.
        if isinstance(data, dict) and data.get('requires_verification'):
            return Response(data, status=status.HTTP_400_BAD_REQUEST)
        if data.get('requires_2fa'):
            return Response(data, status=status.HTTP_202_ACCEPTED)

        # Phase 1 of the cookie auth migration: response body still contains
        # the JSON tokens (so the current Bearer-token frontend keeps working
        # unchanged), AND we additionally set HttpOnly cookies so the new
        # cookie-based frontend can read them once Phase 2 ships.
        response = Response(data, status=status.HTTP_200_OK)
        if 'access' in data and 'refresh' in data:
            set_jwt_cookies(response, access=data['access'], refresh=data['refresh'], request=request)
        return response

class RegisterView(generics.CreateAPIView):
    serializer_class = RegisterSerializer
    permission_classes = [AllowAny]
    throttle_classes = [AuthRateThrottle]
    parser_classes = (MultiPartParser, FormParser, JSONParser)

    @staticmethod
    def _flatten_errors(errors):
        """Walk DRF's nested ValidationError dict and return a flat list of
        'field: message' strings — one per leaf error. Used for logging and
        for the top-level `detail` summary on the 400 response so the
        frontend can toast something meaningful even without parsing the
        full nested structure."""
        out = []

        def walk(node, prefix=''):
            if isinstance(node, dict):
                for k, v in node.items():
                    walk(v, f'{prefix}.{k}' if prefix else str(k))
            elif isinstance(node, list):
                for v in node:
                    walk(v, prefix)
            else:
                out.append(f'{prefix}: {node}' if prefix else str(node))

        walk(errors)
        return out

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        if not serializer.is_valid():
            messages = self._flatten_errors(serializer.errors)
            logger.warning(
                'Registration rejected — email=%r role=%r errors=%s',
                request.data.get('email'),
                request.data.get('role'),
                messages,
            )
            return Response(
                {
                    'detail': messages[0] if messages else 'Registration data is invalid.',
                    'errors': serializer.errors,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            user = serializer.save()
        except serializers.ValidationError as exc:
            messages = self._flatten_errors(exc.detail)
            logger.warning(
                'Registration save() rejected — email=%r errors=%s',
                request.data.get('email'),
                messages,
            )
            return Response(
                {
                    'detail': messages[0] if messages else 'Registration failed.',
                    'errors': exc.detail,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        # No JWT is issued at registration. The user must verify their email
        # via the code sent in RegisterSerializer.create() before they can log
        # in. The frontend reads `requires_verification` and `email` to route
        # the user to the /verify-email page.
        #
        # `verification_code` is conditionally exposed: present ONLY when the
        # primary Django send_mail call FAILED (cache flag
        # `primary_sent: False`). When the primary succeeded, omitting the
        # field prevents the frontend's /api/email fallback from firing and
        # sending the user a second, identical email. Earlier revision echoed
        # the code unconditionally → users reported duplicate emails.
        cached = cache.get(_get_verification_cache_key(user.email))
        verification_code = None
        if isinstance(cached, dict) and not cached.get('primary_sent', False):
            verification_code = cached.get('code')
        return Response(
            {
                'message': 'Account created. Please check your email for a verification code.',
                'requires_verification': True,
                'email': user.email,
                'user_id': user.id,
                'verification_code': verification_code,
            },
            status=status.HTTP_201_CREATED,
        )

class UserProfileView(generics.RetrieveUpdateAPIView):
    """Profile endpoint.

    GET is open so the frontend can probe auth state on every page load
    without polluting the browser console with 401s. Unauthenticated GET
    returns HTTP 200 with a `null` body; the SPA treats that as "logged out".

    PUT / PATCH still require authentication — only the owner may update.
    """
    serializer_class = UserSerializer

    def get_permissions(self):
        if self.request.method in ('GET', 'HEAD', 'OPTIONS'):
            return [AllowAny()]
        return [IsAuthenticated()]

    def get_object(self):
        return self.request.user

    def retrieve(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return Response(None, status=status.HTTP_200_OK)
        try:
            return super().retrieve(request, *args, **kwargs)
        except Exception as e:
            import traceback
            tb = traceback.format_exc()
            return Response({'error': str(e), 'traceback': tb}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@api_view(['DELETE'])
@permission_classes([IsAuthenticated])
def delete_account(request):
    """
    DELETE /api/users/delete-account/

    Permanently removes the authenticated user's account and ALL related data:
      • VendorProfile  → VendorSubscription  (CASCADE)
      • Product        → ProductImage, ProductComment  (CASCADE)
      • Cart, Orders, Likes, Notifications, Agent records  (CASCADE)

    Uploaded files (profile image, cover image, TIN document, payment proofs,
    product images) are deleted from storage before the DB rows are removed so
    no orphaned files are left on disk / Railway volume.

    Returns 204 No Content on success.  The user is logged out implicitly
    because their JWT tokens reference a non-existent user_id after deletion.
    """
    user = request.user

    # ── 1. Collect every file path while the rows still exist ──────────────
    files_to_delete = []

    try:
        vp = user.vendor_profile
        for field_val in (vp.profile_image, vp.cover_image, vp.tin_file):
            if field_val:
                files_to_delete.append(field_val.name)
        for sub in vp.subscriptions.all():
            if sub.payment_proof:
                files_to_delete.append(sub.payment_proof.name)
    except VendorProfile.DoesNotExist:
        pass

    for product in user.products.prefetch_related('images').all():
        for img in product.images.all():
            if img.image:
                files_to_delete.append(img.image.name)

    # ── 2. Delete the user — cascades wipe all related DB rows ─────────────
    user.delete()

    # ── 3. Remove files from storage (best-effort; never block on failure) ─
    from django.core.files.storage import default_storage
    for path in files_to_delete:
        try:
            if path and default_storage.exists(path):
                default_storage.delete(path)
        except Exception:
            pass

    return Response(status=status.HTTP_204_NO_CONTENT)


# Google OAuth View
@api_view(['POST'])
@authentication_classes([])   # Skip JWT auth — avoids 401 if client sends an expired token
@permission_classes([AllowAny])
def google_login(request):
    """
    Handle Google OAuth login.
    Accepts either:
    - credential: Google ID token (from One Tap / Sign-in with Google button)
    - access_token: Google OAuth access token (from redirect flow)
    """
    from google.oauth2 import id_token as google_id_token
    from google.auth.transport import requests as google_requests
    from django.conf import settings

    credential = request.data.get('credential')
    access_token = request.data.get('access_token')

    if not credential and not access_token:
        return Response(
            {'error': 'credential or access_token is required'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:
        email = None
        first_name = ''
        last_name = ''

        if credential:
            # Verify the Google ID token signature, audience, and expiry
            idinfo = google_id_token.verify_oauth2_token(
                credential,
                google_requests.Request(),
                settings.GOOGLE_CLIENT_ID,
            )
            email = idinfo.get('email')
            first_name = idinfo.get('given_name', '')
            last_name = idinfo.get('family_name', '')
        else:
            # Verify access token by calling Google's userinfo endpoint
            google_response = requests.get(
                'https://www.googleapis.com/oauth2/v3/userinfo',
                headers={'Authorization': f'Bearer {access_token}'},
                timeout=10,
            )
            if google_response.status_code != 200:
                return Response(
                    {'error': 'Invalid Google access token'},
                    status=status.HTTP_401_UNAUTHORIZED,
                )
            google_data = google_response.json()
            email = google_data.get('email')
            first_name = google_data.get('given_name', '')
            last_name = google_data.get('family_name', '')

        if not email:
            return Response(
                {'error': 'Email not provided by Google'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Generate a collision-free username derived from the email prefix
        base_username = email.split('@')[0]
        username = base_username
        counter = 1
        while User.objects.filter(username=username).exclude(email=email).exists():
            username = f"{base_username}{counter}"
            counter += 1

        # Get or create user. Google has already proven the user owns the
        # email address, so newly created accounts pass the email-verification
        # gate immediately. The vendor badge (is_verified) is left untouched —
        # admin approval or PREMIUM tier still controls that.
        user, created = User.objects.get_or_create(
            email=email,
            defaults={
                'username': username,
                'first_name': first_name,
                'last_name': last_name,
                'email_verified': True,
            },
        )

        if not created:
            updated_fields = []
            if first_name and not user.first_name:
                user.first_name = first_name
                updated_fields.append('first_name')
            if last_name and not user.last_name:
                user.last_name = last_name
                updated_fields.append('last_name')
            # Existing users who never went through the email-verification
            # flow get implicitly verified by completing a successful Google
            # OAuth — Google has already attested email ownership.
            if not user.email_verified:
                user.email_verified = True
                updated_fields.append('email_verified')
            if updated_fields:
                user.save(update_fields=updated_fields)

        refresh = RefreshToken.for_user(user)
        access = refresh.access_token

        response = Response({
            'access': str(access),
            'refresh': str(refresh),
            'requires_2fa': False,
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
            'created': created,
        })
        # Phase 1 cookie auth: set HttpOnly cookies in addition to the JSON
        # body so the new frontend can authenticate via cookie once Phase 2
        # ships, without breaking the current Bearer-token frontend.
        set_jwt_cookies(response, access=access, refresh=refresh, request=request)
        return response

    except ValueError as e:
        # google_id_token.verify_oauth2_token raises ValueError for invalid tokens
        return Response(
            {'error': f'Invalid Google token: {e}'},
            status=status.HTTP_401_UNAUTHORIZED,
        )
    except Exception as e:
        import traceback
        return Response(
            {'error': str(e), 'traceback': traceback.format_exc()},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([AuthRateThrottle])
def checkout_account(request):
    """
    POST /api/users/checkout-account/

    Create a CUSTOMER account from checkout details so guest shoppers are
    saved as real customers instead of being lost after a single order.

    The account is created **email-verified** (the shopper is actively
    transacting, same rationale as Google sign-in) and JWT cookies are set
    on the response so the shopper is logged in for the rest of the session;
    the orders they place next are then linked to this account. They set a
    password later via the normal "forgot password" flow.

    Behaviour:
      - Already authenticated → no-op, returns {created: False}.
      - No / blank email      → {created: False, reason: 'no_email'} (the
                                 caller simply continues as a guest order).
      - Email already in use  → {created: False, reason: 'exists'} (we never
                                 touch an existing account, and to avoid
                                 account-enumeration we don't say so loudly).
      - Otherwise             → {created: True, user: {...}} + auth cookies.
    """
    from django.utils.text import slugify

    if request.user and request.user.is_authenticated:
        return Response({'created': False, 'reason': 'already_authenticated'})

    email = (request.data.get('email') or '').strip().lower()
    name = (request.data.get('name') or request.data.get('customer_name') or '').strip()
    phone = (request.data.get('phone') or request.data.get('customer_phone') or '').strip()

    if not email or '@' not in email:
        return Response({'created': False, 'reason': 'no_email'})

    if User.objects.filter(email__iexact=email).exists():
        return Response({'created': False, 'reason': 'exists'})

    # Split the typed full name into first / last and generate a unique,
    # URL-safe username slug — same approach as RegisterSerializer.create().
    parts = name.split(None, 1)
    first_name = parts[0] if parts else ''
    last_name = parts[1] if len(parts) > 1 else ''

    base_slug = slugify(name) or email.split('@')[0] or 'customer'
    username = base_slug
    while User.objects.filter(username=username).exists():
        username = f'{base_slug}-{secrets.token_hex(2)}'

    try:
        user = User.objects.create_user(
            username=username,
            email=email,
            password=secrets.token_urlsafe(12),  # random; user resets later
            role='CUSTOMER',
            phone_number=phone or None,
            first_name=first_name,
            last_name=last_name,
        )
    except Exception as e:
        logger.warning('checkout_account create failed for %r: %s', email, e)
        return Response({'created': False, 'reason': 'error'})

    # Auto-verify: the shopper proved email ownership-of-intent by checking
    # out. Without this they'd be blocked from logging in later (login gates
    # on email_verified).
    if not user.email_verified:
        user.email_verified = True
        user.save(update_fields=['email_verified'])

    refresh = RefreshToken.for_user(user)
    access = refresh.access_token

    response = Response(
        {
            'created': True,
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
        },
        status=status.HTTP_201_CREATED,
    )
    set_jwt_cookies(response, access=access, refresh=refresh, request=request)
    return response


# Subscription Views
@api_view(['GET'])
@permission_classes([IsAuthenticated])
def get_subscription_status(request):
    """
    Get current vendor subscription status
    Returns subscription details, grace period status, and visibility status
    """
    try:
        try:
            vendor_profile = request.user.vendor_profile
        except VendorProfile.DoesNotExist:
            return Response(
                {'error': 'Vendor profile not found'},
                status=status.HTTP_404_NOT_FOUND
            )

        # Get subscription status
        subscription_status = vendor_profile.get_subscription_status()
        can_be_visible = vendor_profile.can_shop_be_visible()
        is_within_grace = vendor_profile.is_within_grace_period()

        # Get latest subscription
        latest_subscription = vendor_profile.subscriptions.order_by('-created_at').first()

        # Calculate grace period expiry
        from django.utils import timezone
        from datetime import timedelta, datetime, time
        grace_period_end = vendor_profile.user.date_joined + timedelta(hours=24)
        grace_hours_remaining = 0
        if is_within_grace:
            delta = grace_period_end - timezone.now()
            grace_hours_remaining = max(0, delta.total_seconds() / 3600)

        # ── Mobile-app contract ──────────────────────────────────────────
        # The Flutter app keys premium-feature unlocks off these four
        # fields, so they MUST be present on every response (even when the
        # vendor has no subscription at all). Map our internal vocabulary
        # to the simpler enum the app understands:
        #   'active'        — paid plan, not yet expired
        #   'grace_period'  — inside the free 24h trial
        #   'expired'       — was paid/trial, now lapsed
        #   'none'          — never subscribed and never had a trial
        if subscription_status == 'active':
            mobile_status = 'active'
        elif subscription_status == 'grace_period' or is_within_grace:
            mobile_status = 'grace_period'
        elif subscription_status in ('expired', 'PENDING'):
            mobile_status = 'expired'
        else:
            mobile_status = 'none'

        # Tier — null when there's no active plan (so the app can show
        # "Subscribe" CTA without inferring it from an empty string).
        tier = None
        if (latest_subscription
                and latest_subscription.status == 'APPROVED'
                and mobile_status == 'active'):
            pkg = latest_subscription.package or ''
            if pkg in ('STANDARD', 'PREMIUM', 'BUSINESS'):
                tier = pkg

        # expires_at — concrete ISO timestamp the app can subtract from now()
        # to render "X days left" without having to know our trial rules.
        expires_at = None
        trial_ends_at = None
        if mobile_status == 'active' and vendor_profile.subscription_expiry:
            # subscription_expiry is a date — return midnight of next day
            # so the client treats the whole expiry day as still active.
            expires_at = datetime.combine(
                vendor_profile.subscription_expiry, time.max
            ).isoformat()
        if is_within_grace:
            trial_ends_at = grace_period_end.isoformat()
            if not expires_at:
                expires_at = trial_ends_at

        response_data = {
            # Mobile-app contract
            'tier': tier,
            'status': mobile_status,
            'is_on_trial': bool(is_within_grace),
            'expires_at': expires_at,
            'trial_ends_at': trial_ends_at,
            # Legacy keys retained for the existing web frontend
            'subscription_status': subscription_status,
            'can_shop_be_visible': can_be_visible,
            'is_within_grace_period': is_within_grace,
            'grace_hours_remaining': round(grace_hours_remaining, 1),
            'payment_info': {
                'momo_code':    '1883967',
                'account_name': 'Diane',
                'currency':     'RWF',
                'discount_tiers': {
                    1:  {'discount_percent': 0,  'label': '1 month  – no discount'},
                    3:  {'discount_percent': 10, 'label': '3 months – 10% off'},
                    6:  {'discount_percent': 15, 'label': '6 months – 15% off'},
                    12: {'discount_percent': 20, 'label': '12 months – 20% off'},
                },
                'packages': {
                    'STANDARD': {
                        'monthly_price': 5000,
                        'label': 'Basic',
                        'multi_month_prices': {
                            1:  5000,
                            3:  round(5000 * 3 * 0.90),
                            6:  round(5000 * 6 * 0.85),
                            12: round(5000 * 12 * 0.80),
                        },
                    },
                    'PREMIUM': {
                        'monthly_price': 10000,
                        'label': 'VIP',
                        'multi_month_prices': {
                            1:  10000,
                            3:  round(10000 * 3 * 0.90),
                            6:  round(10000 * 6 * 0.85),
                            12: round(10000 * 12 * 0.80),
                        },
                    },
                    'BUSINESS': {
                        'monthly_price': 40000,
                        'label': 'Enterprise',
                        'multi_month_prices': {
                            1:  40000,
                            3:  round(40000 * 3 * 0.90),
                            6:  round(40000 * 6 * 0.85),
                            12: round(40000 * 12 * 0.80),
                        },
                    },
                },
            }
        }

        if latest_subscription:
            response_data['latest_subscription'] = VendorSubscriptionSerializer(latest_subscription).data

        return Response(response_data)
    except Exception as e:
        # Never leak a Django traceback as an HTML 500 — the mobile app
        # surfaces error text verbatim. Return a safe JSON shape that
        # still answers the contract (`tier`, `status`, `is_on_trial`)
        # so the client keeps rendering its dashboard.
        import traceback
        print(f"[subscription/status] unhandled error: {e}")
        traceback.print_exc()
        return Response({
            'tier': None,
            'status': 'none',
            'is_on_trial': False,
            'expires_at': None,
            'trial_ends_at': None,
            'detail': 'Could not load subscription status right now.',
        }, status=status.HTTP_200_OK)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
@parser_classes([MultiPartParser, FormParser, JSONParser])
def request_subscription(request):
    """
    POST /api/users/subscription/request/

    Submit a subscription payment request.  The backend enforces all pricing
    and duration math — do NOT trust any price sent by the frontend.

    Required body fields:
        payment_reference  – MoMo transaction ID
        package            – STANDARD (Basic 5k) | PREMIUM (VIP 10k) | BUSINESS (Enterprise 40k)
        months             – 1 | 3 | 6 | 12  (defaults to 1)

    Optional body fields:
        payment_phone, payer_name, payment_message, payment_proof (file)

    Discount tiers (applied server-side):
        1  month  →  0 % discount
        3  months → 10 % discount
        6  months → 15 % discount
        12 months → 20 % discount

    Returns the created subscription record plus a summary of the
    calculated values so the frontend can confirm backend math.
    """
    try:
        vendor_profile = request.user.vendor_profile
    except VendorProfile.DoesNotExist:
        return Response(
            {'error': 'Vendor profile not found'},
            status=status.HTTP_404_NOT_FOUND
        )

    # ── Pricing tables (canonical values from the model — never trust the request) ──
    PACKAGE_PRICES = VendorSubscription.PACKAGE_PRICES
    DISCOUNT_TIERS = {1: 0, 3: 10, 6: 15, 12: 20}
    VALID_MONTHS   = frozenset(DISCOUNT_TIERS)

    # ── Extract and validate package ───────────────────────────────────────
    package = str(request.data.get('package', 'STANDARD')).strip().upper()
    if package not in PACKAGE_PRICES:
        return Response(
            {'error': f'Invalid package. Choose from: {", ".join(PACKAGE_PRICES)}'},
            status=status.HTTP_400_BAD_REQUEST
        )

    # ── Extract and validate months ────────────────────────────────────────
    raw_months = request.data.get('months', 1)
    try:
        months = int(raw_months)
    except (TypeError, ValueError):
        months = 1

    if months not in VALID_MONTHS:
        return Response(
            {'error': f'months must be one of {sorted(VALID_MONTHS)}, got: {raw_months}'},
            status=status.HTTP_400_BAD_REQUEST
        )

    # ── Server-side pricing math ───────────────────────────────────────────
    base_monthly   = PACKAGE_PRICES[package]
    discount_pct   = DISCOUNT_TIERS[months]
    amount         = round(base_monthly * months * (1 - discount_pct / 100), 2)

    # ── Proposed end date (informational; actual end_date set on approval) ─
    from django.utils import timezone as tz
    existing_expiry = vendor_profile.subscription_expiry
    today           = tz.now().date()
    base_date       = existing_expiry if (existing_expiry and existing_expiry > today) else today
    proposed_end_date = base_date + timedelta(days=30 * months)

    # ── Validate required fields ───────────────────────────────────────────
    payment_reference = request.data.get('payment_reference', '').strip()
    if not payment_reference:
        return Response(
            {'error': 'payment_reference is required'},
            status=status.HTTP_400_BAD_REQUEST
        )

    payment_phone   = request.data.get('payment_phone', vendor_profile.payment_phone)
    payer_name      = request.data.get('payer_name') or request.data.get('name')
    payment_message = request.data.get('payment_message') or request.data.get('message')
    payment_proof   = request.FILES.get('payment_proof')

    # ── Persist ────────────────────────────────────────────────────────────
    try:
        subscription = VendorSubscription.objects.create(
            vendor=vendor_profile,
            package=package,
            months=months,
            discount_percent=discount_pct,
            amount=amount,
            payment_reference=payment_reference,
            payment_phone=payment_phone,
            payer_name=payer_name,
            payment_message=payment_message,
            payment_proof=payment_proof,
            status='PENDING',
        )
    except Exception as e:
        import traceback
        return Response(
            {'error': str(e), 'traceback': traceback.format_exc()},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR
        )

    return Response(
        {
            'message':    'Subscription request submitted successfully',
            'message_rw': "Icyifuzo cy'ifatabuguzi cyakiriwe neza",
            # Echo the server-calculated values so the frontend can verify
            'pricing_summary': {
                'package':            package,
                'months':             months,
                'base_monthly_price': base_monthly,
                'discount_percent':   discount_pct,
                'total_amount':       amount,
                'proposed_end_date':  proposed_end_date.isoformat(),
            },
            'subscription': VendorSubscriptionSerializer(subscription).data,
        },
        status=status.HTTP_201_CREATED
    )


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def get_my_subscriptions(request):
    """Get all subscriptions for current vendor"""
    try:
        vendor_profile = request.user.vendor_profile
    except VendorProfile.DoesNotExist:
        return Response(
            {'error': 'Vendor profile not found'},
            status=status.HTTP_404_NOT_FOUND
        )

    subscriptions = vendor_profile.subscriptions.all()
    serializer = VendorSubscriptionSerializer(subscriptions, many=True)
    return Response(serializer.data)


# Admin views for subscription approval
@api_view(['POST'])
@permission_classes([IsAdminRole])
def approve_subscription(request, subscription_id):
    """Admin only: Approve a subscription"""
    from django.db import close_old_connections
    close_old_connections()
    try:
        subscription = get_object_or_404(VendorSubscription, id=subscription_id)
        subscription.approve(admin_user=request.user)
        return Response({
            'success': True,
            'message': 'Subscription approved successfully',
            'subscription': VendorSubscriptionSerializer(subscription).data,
        })
    except Exception as e:
        import traceback
        return Response(
            {
                'success': False,
                'error': str(e),
                'traceback': traceback.format_exc(),
            },
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )


@api_view(['POST'])
@permission_classes([IsAdminRole])
def reject_subscription(request, subscription_id):
    """Admin only: Reject a subscription"""
    from django.db import close_old_connections
    close_old_connections()
    try:
        subscription = get_object_or_404(VendorSubscription, id=subscription_id)
        subscription.reject(admin_user=request.user)
        return Response({
            'success': True,
            'message': 'Subscription rejected',
            'subscription': VendorSubscriptionSerializer(subscription).data,
        })
    except Exception as e:
        import traceback
        return Response(
            {
                'success': False,
                'error': str(e),
                'traceback': traceback.format_exc(),
            },
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )


@api_view(['POST'])
@permission_classes([IsAdminRole])
def revoke_subscription(request, subscription_id):
    """
    Admin only — force-expire a previously APPROVED subscription.

    POST /api/users/subscription/<id>/revoke/

    Used when an admin needs to push a paying vendor back into the
    'expired' state (refund, terms violation, fraud, etc.) without
    deleting the row. We deliberately keep the shop visible — the
    public _public_shop_q() filter still surfaces approved-but-lapsed
    shops as a catalogue — but the storefront's order CTAs and the
    customer-info reveal on incoming orders both gate on a live
    subscription, so the vendor immediately loses the ability to take
    new system orders or see existing customer details until they
    re-subscribe.

    Concretely we:
      1. Mark this VendorSubscription as is_active=False (history kept).
      2. Mark the subscription record as REVOKED (audit trail).
      3. Backdate the VendorProfile's subscription_expiry to yesterday
         so every is_active_subscription / public-shop check flips false
         the moment this call returns.
    """
    from django.db import close_old_connections
    close_old_connections()
    try:
        subscription = get_object_or_404(
            VendorSubscription.objects.select_related('vendor'),
            id=subscription_id,
        )

        if subscription.status != 'APPROVED':
            return Response(
                {'success': False, 'error': 'Only APPROVED subscriptions can be revoked.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        subscription.is_active = False
        # Clear the subscription window so the admin UI doesn't show a
        # future 'Expires at' line for a record we just terminated.
        subscription.end_date = None
        # Use a model-level status if the choice exists; otherwise fall back
        # to REJECTED so legacy callers still see a non-active state. The
        # admin column in subscriptions tables already handles non-APPROVED
        # as 'not active'.
        try:
            subscription.status = 'REVOKED'
            subscription.save(update_fields=['is_active', 'status', 'end_date'])
        except Exception:
            subscription.status = 'REJECTED'
            subscription.save(update_fields=['is_active', 'status', 'end_date'])

        # Pull the vendor's subscription_expiry to null so the shop falls
        # into the expired state right now. is_active_subscription / the
        # public-shop filter both treat null expiry as 'no active plan'.
        vendor = subscription.vendor
        if vendor and vendor.subscription_expiry is not None:
            vendor.subscription_expiry = None
            vendor.save(update_fields=['subscription_expiry'])

        return Response({
            'success': True,
            'message': 'Subscription revoked. Shop is now in expired state.',
            'subscription': VendorSubscriptionSerializer(subscription).data,
        })
    except Exception as e:
        import traceback
        return Response(
            {
                'success': False,
                'error': str(e),
                'traceback': traceback.format_exc(),
            },
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )


@api_view(['PUT', 'PATCH'])
@permission_classes([IsFinanceOrAdmin])
def update_subscription_status(request, subscription_id):
    """
    PUT /api/users/subscriptions/<id>/status/

    Finance and Admin only: update a subscription's status.

    Accepted body:
        { "status": "APPROVED" | "REJECTED" | "PENDING" }

    - APPROVED  → calls subscription.approve() which sets dates, syncs VendorProfile,
                  and marks is_active=True.
    - REJECTED  → calls subscription.reject() which marks is_active=False.
    - PENDING   → resets the subscription back to an unreviewed state (e.g. re-queue
                  after a mistaken rejection).

    Returns the full updated subscription payload including plan_name and computed_status.
    Always includes a top-level 'success' boolean so the frontend can branch without
    inspecting the HTTP status code.
    """
    from django.db import close_old_connections
    close_old_connections()

    subscription = get_object_or_404(VendorSubscription, id=subscription_id)

    new_status = str(request.data.get('status', '')).strip().upper()
    allowed = {'APPROVED', 'REJECTED', 'PENDING'}

    if not new_status:
        return Response(
            {'success': False, 'error': 'status field is required.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    if new_status not in allowed:
        return Response(
            {
                'success': False,
                'error': f'Invalid status. Allowed values: {", ".join(sorted(allowed))}',
                'received': request.data.get('status'),
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:
        if new_status == 'APPROVED':
            subscription.approve(admin_user=request.user)
        elif new_status == 'REJECTED':
            subscription.reject(admin_user=request.user)
        else:
            # PENDING — revert to unreviewed state
            subscription.status = 'PENDING'
            subscription.is_active = False
            subscription.start_date = None
            subscription.end_date = None
            subscription.approved_by = None
            subscription.approved_at = None
            subscription.save(update_fields=[
                'status', 'is_active', 'start_date', 'end_date', 'approved_by', 'approved_at'
            ])
    except Exception as e:
        import traceback
        return Response(
            {
                'success': False,
                'error': str(e),
                'traceback': traceback.format_exc(),
            },
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    return Response(
        {
            'success': True,
            'message': f'Subscription status updated to {new_status}.',
            'subscription': VendorSubscriptionSerializer(subscription).data,
        },
        status=status.HTTP_200_OK,
    )


# Admin Views
@api_view(['GET'])
@permission_classes([IsFinanceOrAdmin])
def get_all_subscriptions(request):
    """Admin/Finance only: Get all subscriptions with filtering"""

    # Filter by status if provided
    status_filter = request.query_params.get('status')
    try:
        subscriptions = VendorSubscription.objects.select_related(
            'vendor', 'vendor__user', 'approved_by'
        ).order_by('-created_at')

        if status_filter and status_filter in ['PENDING', 'APPROVED', 'REJECTED']:
            subscriptions = subscriptions.filter(status=status_filter)

        serializer = VendorSubscriptionSerializer(subscriptions, many=True, context={'request': request})
        return Response(serializer.data)
    except Exception as e:
        import traceback
        tb = traceback.format_exc()
        return Response({'error': str(e), 'traceback': tb}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@api_view(['GET'])
@permission_classes([IsFinanceOrAdmin])
def get_finance_stats(request):
    """
    GET /api/users/finance/stats/

    Finance and Admin only. Returns aggregated financial analytics:

    {
      "summary": {
        "total_count":    <int>,   # all subscriptions ever
        "pending_count":  <int>,   # awaiting approval
        "approved_count": <int>,   # active (approved, not expired)
        "expired_count":  <int>,   # approved but end_date passed
        "rejected_count": <int>,
        "total_revenue":  <decimal> # sum of amount for all APPROVED records
      },
      "chart_data": [
        { "date": "2026-03-14", "revenue": 15000.00 },
        ...                        # one entry per day with revenue in last 30 days
      ]
    }

    chart_data is keyed on approved_at date so it reflects when payments were
    confirmed, not when they were submitted.
    """
    try:
        today = timezone.now().date()
        thirty_days_ago = today - timedelta(days=29)  # inclusive → 30 days

        all_subs = VendorSubscription.objects.all()

        # ── counts ──────────────────────────────────────────────────────────
        total_count    = all_subs.count()
        pending_count  = all_subs.filter(status='PENDING').count()
        rejected_count = all_subs.filter(status='REJECTED').count()

        approved_qs    = all_subs.filter(status='APPROVED')
        approved_count = approved_qs.filter(
            Q(end_date__isnull=True) | Q(end_date__gte=today)
        ).count()
        expired_count  = approved_qs.filter(end_date__lt=today).count()

        # ── total revenue ────────────────────────────────────────────────────
        # Sum all APPROVED subscriptions regardless of expiry — revenue is
        # realised when the payment is confirmed.
        total_revenue = (
            approved_qs.aggregate(total=Sum('amount'))['total'] or 0
        )

        # ── 30-day daily revenue chart ───────────────────────────────────────
        # Group by the date the subscription was approved (approved_at).
        # Only include records approved within the last 30 days.
        daily_revenue = (
            approved_qs
            .filter(approved_at__date__gte=thirty_days_ago)
            .annotate(day=TruncDate('approved_at'))
            .values('day')
            .annotate(revenue=Sum('amount'))
            .order_by('day')
        )

        # Build a complete date range so days with no revenue appear as 0.
        revenue_by_day = {
            row['day']: float(row['revenue'])
            for row in daily_revenue
        }
        chart_data = []
        for i in range(30):
            day = thirty_days_ago + timedelta(days=i)
            chart_data.append({
                'date':    day.isoformat(),
                'revenue': revenue_by_day.get(day, 0.0),
            })

        return Response({
            'summary': {
                'total_count':    total_count,
                'pending_count':  pending_count,
                'approved_count': approved_count,
                'expired_count':  expired_count,
                'rejected_count': rejected_count,
                'total_revenue':  float(total_revenue),
            },
            'chart_data': chart_data,
        })

    except Exception as e:
        import traceback
        return Response(
            {'error': str(e), 'traceback': traceback.format_exc()},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )


@api_view(['GET'])
@permission_classes([IsStaffRole])
def get_admin_stats(request):
    """Staff only: Get platform statistics"""
    import logging
    logger = logging.getLogger(__name__)

    try:
        from products.models import Product
        from orders.models import Order

        total_vendors = VendorProfile.objects.count()
        logger.info(f"Total vendors: {total_vendors}")
        
        active_subscriptions = VendorSubscription.objects.filter(
            status='APPROVED',
            is_active=True
        ).count()
        logger.info(f"Active subscriptions: {active_subscriptions}")
        
        pending_subscriptions = VendorSubscription.objects.filter(status='PENDING').count()
        logger.info(f"Pending subscriptions: {pending_subscriptions}")
        
        total_products = Product.objects.count()
        logger.info(f"Total products: {total_products}")
        
        try:
            total_orders = Order.objects.count()
        except Exception:
            total_orders = 0
        logger.info(f"Total orders: {total_orders}")
            
        total_users = User.objects.count()
        logger.info(f"Total users: {total_users}")

        stats = {
            'total_vendors': total_vendors,
            'active_subscriptions': active_subscriptions,
            'pending_subscriptions': pending_subscriptions,
            'total_products': total_products,
            'total_orders': total_orders,
            'total_users': total_users
        }
        logger.info(f"Returning stats: {stats}")
        return Response(stats)
    except Exception as e:
        import traceback
        return Response({
            'error': str(e),
            'traceback': traceback.format_exc(),
            'total_vendors': 0,
            'active_subscriptions': 0,
            'pending_subscriptions': 0,
            'total_products': 0,
            'total_orders': 0,
            'total_users': 0
        })



# A user picker needs a shortlist, not the table.
_USER_SEARCH_LIMIT = 25

@api_view(['GET'])
@permission_classes([IsStaffRole])
def get_all_users(request):
    """Staff only: Get all users"""
    
    try:
        users = User.objects.all().order_by('-date_joined')

        # `?search=` — the broadcast page's user picker sends it on every
        # keystroke. It used to be ignored, so the dropdown answered every
        # query with the same newest-first slice of the whole table and looked
        # broken. Matching is case-insensitive across the fields an admin would
        # actually type: name, username, email.
        search = (request.query_params.get('search') or '').strip()
        if search:
            users = users.filter(
                Q(username__icontains=search)
                | Q(email__icontains=search)
                | Q(first_name__icontains=search)
                | Q(last_name__icontains=search)
            )
            # A picker shows a handful of rows; without a bound a two-letter
            # query serialises the entire user table on every keystroke.
            users = users[:_USER_SEARCH_LIMIT]

        user_list = []
        for u in users:
            user_list.append({
                'id': u.id,
                'username': u.username,
                'email': u.email,
                'first_name': u.first_name,
                'last_name': u.last_name,
                'role': u.role or 'CUSTOMER',
                'is_active': u.is_active,
                'is_verified': getattr(u, 'is_verified', False),
                'date_joined': u.date_joined.isoformat() if u.date_joined else None,
            })
        return Response(user_list)
    except Exception as e:
        import traceback
        traceback.print_exc()
        return Response(
            {'error': str(e)},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR
        )


@api_view(['GET'])
@permission_classes([IsAdminOrCatalogManager])
def get_all_vendors(request):
    """
    Admin / Catalog Manager: get every vendor profile.

    Returns ALL vendors regardless of approval/subscription state, ordered
    newest-first, so the Add Product page can populate its vendor dropdown
    without hiding inactive or pending shops.
    """

    try:
        vendors = VendorProfile.objects.select_related(
            'user', 'province', 'district', 'sector', 'category'
        ).prefetch_related(
            'subscriptions', 'subscriptions__vendor', 'subscriptions__vendor__user'
        ).annotate(
            product_count=Count(
                'user__products',
                filter=Q(user__products__is_active=True),
                distinct=True,
            ),
            total_views=_shop_total_views_expr(),
        ).order_by('-created_at')
        serializer = VendorProfileSerializer(vendors, many=True, context={'request': request})
        return Response(serializer.data)
    except Exception as e:
        import traceback
        traceback.print_exc()
        return Response(
            {'error': str(e), 'detail': 'Error fetching vendors'},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR
        )


@api_view(['POST'])
@permission_classes([IsAdminRole])
def approve_vendor(request, vendor_id):
    """Admin only: mark a vendor as approved."""

    vendor = get_object_or_404(VendorProfile, id=vendor_id)
    vendor.is_approved = True
    vendor.save(update_fields=['is_approved'])

    serializer = VendorProfileSerializer(vendor, context={'request': request})
    return Response(serializer.data, status=status.HTTP_200_OK)


@api_view(['POST'])
@permission_classes([IsAdminRole])
def toggle_vendor_verify(request, vendor_id):
    """
    Admin only — flip the Verified badge on a vendor's account.

    POST /api/users/admin/vendors/<id>/toggle-verify/

    Allowed only for ADMIN role or Django superusers (IsAdminRole).
    Returns the new boolean value plus enough shop context for the
    frontend to update its row immediately without a full re-fetch.
    """
    vendor = get_object_or_404(
        VendorProfile.objects.select_related('user'),
        id=vendor_id,
    )
    user = vendor.user
    user.is_verified = not user.is_verified
    user.save(update_fields=['is_verified'])

    return Response({
        'success': True,
        'vendor_id': vendor.id,
        'shop_name': vendor.shop_name,
        'is_verified': user.is_verified,
        'profile_image': safe_image_url(vendor.profile_image, request, created_at=vendor.created_at),
    })


@api_view(['POST'])
@permission_classes([IsAdminRole])
def toggle_vendor_featured(request, vendor_id):
    """
    Admin only — flip the Featured flag on a shop.

    POST /api/users/admin/vendors/<id>/toggle-featured/

    A featured shop appears in the /shops page "Featured" strip even when its
    subscription tier wouldn't normally qualify it (BUSINESS / PREMIUM are
    auto-featured by the frontend; everyone else needs this manual override).
    Returns the new value and minimal shop context so the admin UI can update
    its row without a full re-fetch.
    """
    vendor = get_object_or_404(VendorProfile, id=vendor_id)
    vendor.is_featured = not vendor.is_featured
    vendor.save(update_fields=['is_featured'])

    return Response({
        'success': True,
        'vendor_id': vendor.id,
        'shop_name': vendor.shop_name,
        'is_featured': vendor.is_featured,
    })


@api_view(['PATCH', 'DELETE'])
@permission_classes([IsAdminRole])
def manage_vendor(request, vendor_id):
    """Admin only: update vendor details or delete the vendor account."""

    vendor = get_object_or_404(VendorProfile, id=vendor_id)

    if request.method == 'PATCH':
        serializer = VendorProfileSerializer(
            vendor,
            data=request.data,
            partial=True,
            context={'request': request}
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    # DELETE
    try:
        # Removing the user cascades to vendor profile and related objects
        vendor.user.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
    except Exception as exc:
        return Response(
            {'error': str(exc)},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR
        )


# Bulk-action verbs accepted by bulk_vendor_action(). Kept as a module-level
# constant so the error message can list them and tests can import it.
VENDOR_BULK_ACTIONS = (
    'approve', 'unapprove',
    'feature', 'unfeature',
    'verify', 'unverify',
    'grant_trial', 'extend', 'expire',
    'set_tier', 'delete',
)

# Ceiling on a single grant_trial / extend call. An admin fat-fingering an
# extra digit shouldn't hand out a decade of free service.
MAX_GRANT_DAYS = 730


@api_view(['POST'])
@permission_classes([IsAdminRole])
def bulk_vendor_action(request):
    """
    Admin only — run one action over a set of stores in a single request.

    POST /api/users/admin/vendors/bulk-action/
        {
          "action": "approve|unapprove|feature|unfeature|verify|unverify|
                     grant_trial|extend|expire|set_tier|delete",
          "ids": [1, 2, 3],          # VendorProfile PKs
          "days": 30,                # grant_trial / extend
          "tier": "REGULAR|PREMIUM"  # set_tier
        }

    Returns { "action", "affected", "detail", "vendors": [...] } where
    `vendors` is the re-serialized set so the admin table can patch its rows
    without a full re-fetch. `delete` returns an empty `vendors` list.

    Every branch runs inside one transaction: a partially applied bulk action
    is worse than a failed one, because the admin can't tell which half landed.
    """
    from django.db import transaction, close_old_connections

    close_old_connections()

    action_name = (request.data.get('action') or '').strip().lower()
    ids = request.data.get('ids') or []

    if action_name not in VENDOR_BULK_ACTIONS:
        return Response(
            {'detail': f'Unknown action. Expected one of: {", ".join(VENDOR_BULK_ACTIONS)}.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    if not isinstance(ids, list) or not ids:
        return Response({'detail': 'No store ids provided.'},
                        status=status.HTTP_400_BAD_REQUEST)
    try:
        ids = [int(i) for i in ids]
    except (TypeError, ValueError):
        return Response({'detail': 'ids must be integers.'},
                        status=status.HTTP_400_BAD_REQUEST)

    qs = VendorProfile.objects.select_related('user').filter(id__in=ids)
    found = qs.count()
    if not found:
        return Response({'detail': 'No matching stores found.'},
                        status=status.HTTP_404_NOT_FOUND)

    today = timezone.now().date()

    def _days():
        """Validated day count for grant_trial / extend. Returns (days, error)."""
        raw = request.data.get('days')
        try:
            days = int(raw) if raw not in (None, '') else 30
        except (TypeError, ValueError):
            return None, Response({'detail': 'days must be an integer.'},
                                  status=status.HTTP_400_BAD_REQUEST)
        if days < 1:
            return None, Response({'detail': 'days must be >= 1.'},
                                  status=status.HTTP_400_BAD_REQUEST)
        if days > MAX_GRANT_DAYS:
            return None, Response({'detail': f'days must be <= {MAX_GRANT_DAYS}.'},
                                  status=status.HTTP_400_BAD_REQUEST)
        return days, None

    def _extend_expiry(vendor, days):
        """
        Push a store's subscription_expiry out by `days`.

        Mirrors VendorSubscription.approve(): time the vendor already has is
        never taken away, so a store with a live expiry is extended from that
        date and a lapsed / brand-new one starts counting from today.
        """
        existing = vendor.subscription_expiry
        base = existing if (existing and existing > today) else today
        return base + timedelta(days=days)

    try:
        with transaction.atomic():
            if action_name == 'approve':
                affected = qs.update(is_approved=True)
                detail = f'{affected} store(s) approved.'

            elif action_name == 'unapprove':
                affected = qs.update(is_approved=False)
                detail = f'{affected} store(s) un-approved.'

            elif action_name == 'feature':
                affected = qs.update(is_featured=True)
                detail = f'{affected} store(s) featured.'

            elif action_name == 'unfeature':
                affected = qs.update(is_featured=False)
                detail = f'{affected} store(s) un-featured.'

            elif action_name in ('verify', 'unverify'):
                # The Verified badge lives on User, not VendorProfile.
                new_value = action_name == 'verify'
                affected = User.objects.filter(
                    id__in=list(qs.values_list('user_id', flat=True))
                ).update(is_verified=new_value)
                detail = (f'{affected} store owner(s) '
                          f'{"verified" if new_value else "un-verified"}.')

            elif action_name == 'grant_trial':
                days, err = _days()
                if err:
                    return err
                affected = 0
                for vendor in qs:
                    expiry = _extend_expiry(vendor, days)
                    # A FREE_TRIAL row is what makes billing_status report
                    # "Trial" instead of "Premium" — see
                    # VendorProfileSerializer.get_billing_status().
                    VendorSubscription.objects.create(
                        vendor=vendor,
                        package='FREE_TRIAL',
                        months=1,
                        amount=0,
                        status='APPROVED',
                        is_active=True,
                        start_date=today,
                        end_date=expiry,
                        approved_by=request.user,
                        approved_at=timezone.now(),
                        payment_message=f'Admin-granted {days}-day free trial.',
                    )
                    vendor.is_approved = True
                    vendor.subscription_expiry = expiry
                    vendor.save(update_fields=['is_approved', 'subscription_expiry'])
                    affected += 1
                detail = f'{affected} store(s) granted a {days}-day free trial.'

            elif action_name == 'extend':
                days, err = _days()
                if err:
                    return err
                affected = 0
                for vendor in qs:
                    vendor.subscription_expiry = _extend_expiry(vendor, days)
                    vendor.is_approved = True
                    vendor.save(update_fields=['is_approved', 'subscription_expiry'])
                    affected += 1
                detail = f'{affected} store(s) extended by {days} day(s).'

            elif action_name == 'expire':
                # Mirrors revoke_subscription(): null the expiry so every
                # is_active_subscription / public-shop check flips false now,
                # and stand down the active subscription rows behind it —
                # otherwise the next serializer read still reports "Premium".
                vendor_ids = list(qs.values_list('id', flat=True))
                VendorSubscription.objects.filter(
                    vendor_id__in=vendor_ids, is_active=True,
                ).update(is_active=False, end_date=None)
                affected = qs.update(subscription_expiry=None)
                detail = f'{affected} store(s) moved to the expired state.'

            elif action_name == 'set_tier':
                tier = (request.data.get('tier') or '').strip().upper()
                valid_tiers = [t[0] for t in VendorProfile.TIER_CHOICES]
                if tier not in valid_tiers:
                    return Response(
                        {'detail': f'tier must be one of: {", ".join(valid_tiers)}.'},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                affected = qs.update(vendor_tier=tier)
                detail = f'{affected} store(s) set to the {tier} tier.'

            else:  # delete
                # Deleting the User cascades to the profile, products and
                # subscriptions — same path as manage_vendor's DELETE.
                user_ids = list(qs.values_list('user_id', flat=True))
                affected = found
                User.objects.filter(id__in=user_ids).delete()
                detail = f'{affected} store(s) deleted.'
                return Response({
                    'action': action_name,
                    'affected': affected,
                    'detail': detail,
                    'vendors': [],
                })
    except Exception as exc:
        logger.exception('Vendor bulk action %r failed', action_name)
        return Response({'detail': str(exc)},
                        status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    # Re-read from the DB so computed fields (billing_status,
    # subscription_status, is_active_subscription) reflect the write above.
    refreshed = VendorProfile.objects.select_related(
        'user', 'province', 'district', 'sector', 'category'
    ).prefetch_related('subscriptions').annotate(
        product_count=Count(
            'user__products',
            filter=Q(user__products__is_active=True),
            distinct=True,
        ),
        total_views=_shop_total_views_expr(),
    ).filter(id__in=ids)

    return Response({
        'action': action_name,
        'affected': affected,
        'detail': detail,
        'vendors': VendorProfileSerializer(
            refreshed, many=True, context={'request': request}
        ).data,
    })


# ============= PASSWORD RESET VIEWS =============

def _get_reset_cache_key(email, code):
    """Generate a secure cache key for password reset codes"""
    combined = f"{email.lower().strip()}:{code}"
    return f"password_reset:{hashlib.sha256(combined.encode()).hexdigest()}"


def _get_email_cache_key(email):
    """Generate cache key to track reset codes by email"""
    return f"password_reset_email:{hashlib.sha256(email.lower().strip().encode()).hexdigest()}"


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([AuthRateThrottle])
def request_password_reset(request):
    """
    Request a password reset code.
    
    POST /api/users/request-password-reset/
    { "email": "user@example.com" }
    """
    email = request.data.get('email', '').lower().strip()
    
    if not email:
        return Response(
            {'error': 'Email is required'},
            status=status.HTTP_400_BAD_REQUEST
        )
    
    # Always return success message for security (don't reveal if email exists)
    success_message = "If an account exists with this email, a reset code has been sent."
    
    try:
        # Check if user exists
        user = User.objects.filter(email=email).first()
        
        if not user:
            return Response({'message': success_message})
        
        # Generate a 6-digit code
        reset_code = ''.join([str(secrets.randbelow(10)) for _ in range(6)])
        
        # Store the code in cache with 15-minute expiry
        cache_key = _get_reset_cache_key(email, reset_code)
        email_key = _get_email_cache_key(email)
        
        # Invalidate any previous codes for this email
        old_code = cache.get(email_key)
        if old_code:
            old_cache_key = _get_reset_cache_key(email, old_code)
            cache.delete(old_cache_key)
        
        # Store new code
        cache.set(cache_key, {
            'user_id': user.id,
            'email': email,
            'created_at': timezone.now().isoformat()
        }, timeout=900)  # 15 minutes
        
        cache.set(email_key, reset_code, timeout=900)

        # Send the code via email. Failures are logged but never surfaced —
        # we always return the same generic message to avoid leaking whether
        # the email exists in our database.
        primary_send_succeeded = False
        try:
            send_mail(
                subject='Icyuzi password reset code',
                message=(
                    f'Your Icyuzi password reset code is: {reset_code}\n\n'
                    f'This code expires in 15 minutes.\n\n'
                    f'If you did not request a password reset, you can ignore this email.'
                ),
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[email],
                fail_silently=False,
            )
            primary_send_succeeded = True
        except Exception as exc:
            logger.exception('Password reset email send failed for %s: %s', email, exc)

        # Conditional fallback: echo the issued code IF AND ONLY IF the
        # primary send_mail call raised. When it succeeded, the user has
        # already got the email — echoing the code here would make the
        # frontend's /api/email mailer fire and the user receive a
        # duplicate. Earlier revision unconditionally echoed the code →
        # users reported "email arrives twice".
        response_body = {
            'message': success_message,
            'email': email,
        }
        if not primary_send_succeeded:
            response_body['reset_code'] = reset_code
        return Response(response_body)

    except Exception as e:
        import traceback
        print(f"Password reset request error: {e}")
        print(traceback.format_exc())
        return Response({'message': success_message})


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([AuthRateThrottle])
def verify_reset_code(request):
    """
    Verify a password reset code without resetting the password.
    
    POST /api/users/verify-reset-code/
    { "email": "user@example.com", "code": "123456" }
    """
    email = request.data.get('email', '').lower().strip()
    code = request.data.get('code', '').strip()
    
    if not email or not code:
        return Response(
            {'error': 'Email and code are required'},
            status=status.HTTP_400_BAD_REQUEST
        )
    
    if len(code) != 6 or not code.isdigit():
        return Response(
            {'error': 'Invalid code format. Must be 6 digits.'},
            status=status.HTTP_400_BAD_REQUEST
        )
    
    cache_key = _get_reset_cache_key(email, code)
    reset_data = cache.get(cache_key)
    
    if not reset_data:
        return Response(
            {'valid': False, 'error': 'Invalid or expired code'},
            status=status.HTTP_400_BAD_REQUEST
        )
    
    if reset_data.get('email') != email:
        return Response(
            {'valid': False, 'error': 'Invalid code'},
            status=status.HTTP_400_BAD_REQUEST
        )
    
    return Response({
        'valid': True,
        'message': 'Code is valid'
    })


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([AuthRateThrottle])
def reset_password(request):
    """
    Reset password using the verification code.
    
    POST /api/users/reset-password/
    {
        "email": "user@example.com",
        "code": "123456",
        "new_password": "newSecurePassword123"
    }
    """
    email = request.data.get('email', '').lower().strip()
    code = request.data.get('code', '').strip()
    new_password = request.data.get('new_password', '')
    
    # Validate inputs
    if not email:
        return Response(
            {'error': 'Email is required'},
            status=status.HTTP_400_BAD_REQUEST
        )
    
    if not code:
        return Response(
            {'error': 'Verification code is required'},
            status=status.HTTP_400_BAD_REQUEST
        )
    
    if len(code) != 6 or not code.isdigit():
        return Response(
            {'error': 'Invalid code format. Must be 6 digits.'},
            status=status.HTTP_400_BAD_REQUEST
        )
    
    if not new_password:
        return Response(
            {'error': 'New password is required'},
            status=status.HTTP_400_BAD_REQUEST
        )
    
    if len(new_password) < 8:
        return Response(
            {'error': 'Password must be at least 8 characters long'},
            status=status.HTTP_400_BAD_REQUEST
        )
    
    try:
        # Look up the code in cache
        cache_key = _get_reset_cache_key(email, code)
        reset_data = cache.get(cache_key)
        
        if not reset_data:
            return Response(
                {'error': 'Invalid or expired verification code. Please request a new one.'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        if reset_data.get('email') != email:
            return Response(
                {'error': 'Invalid verification code'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        user_id = reset_data.get('user_id')
        if not user_id:
            return Response(
                {'error': 'Invalid reset data. Please request a new code.'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        # Fetch the user from database
        try:
            user = User.objects.get(id=user_id, email=email)
        except User.DoesNotExist:
            return Response(
                {'error': 'User not found. Please request a new reset code.'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        # Hash the new password using Django's make_password (PBKDF2)
        hashed_password = make_password(new_password)
        
        # Update the user's password in the database
        user.password = hashed_password
        user.save(update_fields=['password'])
        
        # Verify the password was actually saved
        user.refresh_from_db()
        if not user.check_password(new_password):
            return Response(
                {'error': 'Failed to update password. Please try again.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )
        
        # Delete the reset code from cache (invalidate it)
        cache.delete(cache_key)
        
        # Also delete the email key
        email_key = _get_email_cache_key(email)
        cache.delete(email_key)
        
        print(f"Password reset successful for user: {email}")
        
        return Response({
            'message': 'Password has been reset successfully. You can now log in with your new password.'
        })
        
    except Exception as e:
        import traceback
        error_trace = traceback.format_exc()
        print(f"Password reset error for {email}: {e}")
        print(error_trace)

        return Response(
            {'error': 'An error occurred while resetting your password. Please try again.'},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR
        )


# ============= EMAIL VERIFICATION VIEWS =============

def _get_verification_cache_key(email):
    """Generate a stable cache key for the verification code keyed by email."""
    return f"email_verification:{hashlib.sha256(email.lower().strip().encode()).hexdigest()}"


def send_verification_email(user):
    """
    Generate a 6-digit verification code, cache it for 15 minutes keyed by
    the user's email, and send it via Django send_mail.

    Called from RegisterSerializer.create() and from the resend endpoint.
    Safe to call multiple times — each call replaces any prior code.

    Cache entry shape: {user_id, email, code, primary_sent}
        primary_sent = True  → Django's send_mail succeeded; downstream
                                callers SHOULD NOT echo the code to the
                                frontend (would cause a duplicate email).
        primary_sent = False → Primary delivery failed; downstream callers
                                SHOULD echo the code so the Next.js
                                /api/email mailer can take over.

    Returns: the issued 6-digit code (regardless of delivery outcome) so the
    caller has it for logging / debugging. Whether to surface it to the
    frontend is decided by reading `primary_sent` from the cache.
    """
    email = (user.email or '').lower().strip()
    if not email:
        return None

    code = ''.join([str(secrets.randbelow(10)) for _ in range(6)])
    cache_key = _get_verification_cache_key(email)

    primary_sent = False
    try:
        # fail_silently=False so the except clause actually runs when
        # SMTP / Resend rejects the message — that's how we know whether
        # to enable the frontend fallback.
        send_mail(
            subject='Verify your Icyuzi email address',
            message=(
                f'Welcome to Icyuzi.\n\n'
                f'Your email verification code is: {code}\n\n'
                f'This code expires in 15 minutes.\n\n'
                f'If you did not create an account on Icyuzi, you can ignore this email.'
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[email],
            fail_silently=False,
        )
        primary_sent = True
    except Exception as exc:
        print(f'Verification email send failed for {email}: {exc}')

    cache.set(
        cache_key,
        {'user_id': user.id, 'email': email, 'code': code, 'primary_sent': primary_sent},
        timeout=900,  # 15 min
    )
    return code


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([AuthRateThrottle])
def verify_email(request):
    """
    Verify a user's email address using a code sent to that address.

    POST /api/users/verify-email/
    { "email": "user@example.com", "code": "123456" }
    """
    email = request.data.get('email', '').lower().strip()
    code = request.data.get('code', '').strip()

    if not email or not code:
        return Response(
            {'error': 'Email and code are required.'},
            status=status.HTTP_400_BAD_REQUEST
        )
    if len(code) != 6 or not code.isdigit():
        return Response(
            {'error': 'Invalid code format. Must be 6 digits.'},
            status=status.HTTP_400_BAD_REQUEST
        )

    cache_key = _get_verification_cache_key(email)
    entry = cache.get(cache_key)
    if not entry:
        return Response(
            {'error': 'Invalid or expired verification code. Please request a new one.'},
            status=status.HTTP_400_BAD_REQUEST
        )

    # The cached entry stores the issued code under a hashed key; we also
    # store the user id and email. We need to re-derive the cache key from
    # the submitted code to confirm this submission matches what we issued.
    # Approach: cache key includes only the email; the code itself is the
    # secret stored alongside. So we must compare directly.
    expected_code = entry.get('code')
    if expected_code != code:
        return Response(
            {'error': 'Invalid or expired verification code. Please request a new one.'},
            status=status.HTTP_400_BAD_REQUEST
        )
    if entry.get('email') != email:
        return Response(
            {'error': 'Invalid verification code.'},
            status=status.HTTP_400_BAD_REQUEST
        )

    try:
        user = User.objects.get(id=entry['user_id'], email=email)
    except User.DoesNotExist:
        return Response(
            {'error': 'User not found.'},
            status=status.HTTP_400_BAD_REQUEST
        )

    # Flip email_verified (the email-ownership flag), NOT is_verified.
    # is_verified is reserved for the vendor "verified seller" badge,
    # which is awarded by admin approval or by reaching PREMIUM tier.
    if not user.email_verified:
        user.email_verified = True
        user.save(update_fields=['email_verified'])

    cache.delete(cache_key)

    return Response({'message': 'Email verified successfully. You can now log in.'})


@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([AuthRateThrottle])
def resend_verification_email(request):
    """
    Resend a verification code to an unverified user.

    POST /api/users/resend-verification-email/
    { "email": "user@example.com" }

    Always returns the same generic success message regardless of whether
    the email exists or is already verified, so callers can't enumerate
    the user table.
    """
    email = request.data.get('email', '').lower().strip()
    success_message = 'If an unverified account exists with this email, a new code has been sent.'

    if not email:
        return Response(
            {'error': 'Email is required.'},
            status=status.HTTP_400_BAD_REQUEST
        )

    # Invalidate any prior cached code for this email so the previous one
    # can no longer be used, regardless of whether we ultimately issue a
    # new one (i.e. even when the email belongs to no/already-verified user).
    cache.delete(_get_verification_cache_key(email))

    user = User.objects.filter(email__iexact=email).first()
    if user and not user.email_verified:
        send_verification_email(user)

    # Conditional fallback: only echo `verification_code` when the
    # primary Django send_mail attempt failed. Reading the
    # `primary_sent` flag from cache mirrors the registration flow in
    # RegisterView.create() — when send succeeded, omitting the field
    # prevents the frontend's /api/email mailer from firing a second
    # identical email.
    cached = cache.get(_get_verification_cache_key(email))
    code = None
    if isinstance(cached, dict) and not cached.get('primary_sent', False):
        code = cached.get('code')

    return Response({'message': success_message, 'verification_code': code})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def apply_for_vendor(request):
    """
    Authenticated customer applies to become a vendor.
    Creates a VendorProfile and upgrades role to VENDOR.
    """
    user = request.user

    if user.role == 'VENDOR':
        return Response(
            {'error': 'You are already a vendor.'},
            status=status.HTTP_400_BAD_REQUEST
        )

    business_name = (request.data.get('business_name') or '').strip()
    description   = (request.data.get('description') or '').strip()
    phone         = (request.data.get('phone') or '').strip()
    address       = (request.data.get('address') or '').strip()

    if not business_name:
        return Response({'error': 'Business name is required.'}, status=status.HTTP_400_BAD_REQUEST)
    if not phone:
        return Response({'error': 'Phone number is required.'}, status=status.HTTP_400_BAD_REQUEST)
    if not address:
        return Response({'error': 'Address is required.'}, status=status.HTTP_400_BAD_REQUEST)

    try:
        vendor_profile, created = VendorProfile.objects.get_or_create(
            user=user,
            defaults={
                'shop_name':      business_name,
                'description_en': description,
                'phone_number':   phone,
                'payment_phone':  phone,
                'address':        address,
                'is_approved':    False,
            }
        )

        if not created:
            vendor_profile.shop_name      = business_name
            vendor_profile.description_en = description
            vendor_profile.phone_number   = phone
            vendor_profile.payment_phone  = phone
            vendor_profile.address        = address
            vendor_profile.save()

        user.role = 'VENDOR'
        user.save(update_fields=['role'])

        # Issue fresh tokens so the frontend session reflects the new role
        # immediately — no logout/login required.
        refresh = RefreshToken.for_user(user)

        return Response(
            {
                'message':   'Vendor application successful. Your shop is now active.',
                'role':      user.role,
                'shop_name': vendor_profile.shop_name,
                'access':    str(refresh.access_token),
                'refresh':   str(refresh),
            },
            status=status.HTTP_201_CREATED
        )

    except Exception as e:
        import traceback
        print(f"apply_for_vendor error for {user.username}: {e}")
        print(traceback.format_exc())
        return Response(
            {'error': 'An unexpected error occurred. Please try again.'},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR
        )


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def accept_vendor_contract(request):
    """
    POST /api/vendor/accept-contract/

    Authenticated vendor accepts the Icyuzi Market Vendor Partner Agreement.
    Sets has_accepted_terms=True on their VendorProfile and records the
    acceptance timestamp so it is auditable.
    """
    try:
        vendor_profile = request.user.vendor_profile
    except VendorProfile.DoesNotExist:
        return Response(
            {'error': 'Vendor profile not found. Please apply for a vendor account first.'},
            status=status.HTTP_404_NOT_FOUND
        )

    vendor_profile.has_accepted_terms = True
    vendor_profile.save(update_fields=['has_accepted_terms'])

    # Stamp the acceptance on the User too so `has_signed_contract` reflects it
    # and the profile endpoint can report acceptance from the DB (not a
    # per-device localStorage flag). Only set it once, to preserve the original
    # acceptance timestamp on repeat calls.
    if request.user.contract_signed_at is None:
        request.user.contract_signed_at = timezone.now()
        request.user.save(update_fields=['contract_signed_at'])

    return Response(
        {
            'success': True,
            'message': 'You have successfully accepted the Icyuzi Market Vendor Partner Agreement.',
            'has_accepted_terms': True,
            'has_accepted_contract': True,
        },
        status=status.HTTP_200_OK,
    )


@api_view(['GET', 'PATCH', 'PUT'])
@permission_classes([IsAuthenticated])
def user_settings(request):
    """
    GET   /api/users/settings/   — read the signed-in user's app preferences.
    PATCH /api/users/settings/   — update any subset of them.

    Persists theme, language, notifications, and shopping filters server-side so
    they follow the user across the mobile app and the website. The row is
    auto-created on first access.
    """
    settings_obj = UserSettings.for_user(request.user)

    if request.method == 'GET':
        return Response(UserSettingsSerializer(settings_obj).data)

    serializer = UserSettingsSerializer(settings_obj, data=request.data, partial=True)
    serializer.is_valid(raise_exception=True)
    serializer.save()
    return Response(serializer.data)


@api_view(['GET', 'PATCH', 'PUT'])
@permission_classes([IsAuthenticated])
@parser_classes([MultiPartParser, FormParser, JSONParser])
def my_shop(request):
    """
    GET   /api/users/vendors/my_shop/  — read the authenticated vendor's own shop.
    PATCH /api/users/vendors/my_shop/  — update editable fields. Multipart-safe so
                                         profile_image / cover_image / tin_file can
                                         be uploaded in the same request.

    Editable from the mobile app (Flutter):
        profile_image, cover_image,
        shop_name, description_en, description_rw,
        phone_number, whatsapp_number,
        payment_phone, payment_name,
        address, handle.

    Any non-whitelisted field on PATCH is silently dropped — vendors must
    not be able to set is_approved, vendor_tier, subscription_expiry,
    etc. from this surface (those are admin-only and live behind
    /api/users/admin/vendors/).
    """
    try:
        vendor_profile = VendorProfile.objects.select_related(
            'user', 'province', 'district', 'sector', 'category'
        ).get(user=request.user)
    except VendorProfile.DoesNotExist:
        return Response({'detail': 'No shop found for this account.'},
                        status=status.HTTP_404_NOT_FOUND)

    if request.method == 'GET':
        serializer = VendorProfileSerializer(vendor_profile, context={'request': request})
        return Response(serializer.data)

    # PATCH / PUT — restrict to fields a vendor is allowed to self-edit.
    EDITABLE = {
        'profile_image', 'cover_image', 'tin_file',
        'shop_name', 'description_en', 'description_rw',
        'phone_number', 'whatsapp_number',
        'payment_phone', 'payment_name',
        'address', 'handle',
    }
    payload = {k: v for k, v in request.data.items() if k in EDITABLE}

    if not payload:
        return Response(
            {'detail': 'No editable fields in payload.',
             'editable_fields': sorted(EDITABLE)},
            status=status.HTTP_400_BAD_REQUEST,
        )

    serializer = VendorProfileSerializer(
        vendor_profile, data=payload, partial=True, context={'request': request}
    )
    try:
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)
    except Exception as e:
        import traceback
        print(f"[my_shop PATCH] error: {e}")
        traceback.print_exc()
        # Surface DRF validation errors verbatim; otherwise return a
        # JSON 400 so the mobile app never receives an HTML 500.
        detail = getattr(e, 'detail', None) or {'detail': str(e)}
        return Response(detail, status=status.HTTP_400_BAD_REQUEST)


# ============= STAFF MANAGEMENT VIEWS =============

ASSIGNABLE_STAFF_ROLES = {
    'customer', 'vendor', 'admin', 'moderator', 'support', 'finance',
    'catalog_manager', 'agent', 'driver',
}

# Every non-customer/non-vendor role is considered "staff" for the admin
# Staff Management page, so agents, catalog managers and drivers all appear.
STAFF_LIST_ROLES = [
    'ADMIN', 'MODERATOR', 'SUPPORT', 'FINANCE',
    'CATALOG_MANAGER', 'AGENT', 'DRIVER',
]


@api_view(['GET'])
@permission_classes([IsAdminRole])
def get_staff_list(request):
    """
    GET /api/users/admin/staff/
    Admin only: list every user with a staff role (ADMIN, MODERATOR,
    SUPPORT, FINANCE, CATALOG_MANAGER, AGENT, DRIVER).
    """
    staff_users = User.objects.filter(
        role__in=STAFF_LIST_ROLES
    ).order_by('role', 'date_joined')

    data = [
        {
            'id': u.id,
            'username': u.username,
            'email': u.email,
            'first_name': u.first_name,
            'last_name': u.last_name,
            'role': u.role,
            'phone_number': getattr(u, 'phone_number', '') or '',
            'is_superuser': u.is_superuser,
            'is_active': u.is_active,
            'is_2fa_enabled': getattr(u, 'is_2fa_enabled', False),
            'date_joined': u.date_joined.isoformat() if u.date_joined else None,
        }
        for u in staff_users
    ]
    return Response(data)


@api_view(['PUT'])
@permission_classes([IsAdminRole])
def update_staff_role(request, user_id):
    """
    PUT /api/admin/users/<user_id>/role/
    Also aliased at: PUT /api/users/admin/staff/<user_id>/role/
                     PUT /api/users/admin/users/<user_id>/role/

    Admin only: change any user's role.
    Body: { "role": "CATALOG_MANAGER" }   # case-insensitive

    Allowed roles: CUSTOMER, VENDOR, MODERATOR, SUPPORT, FINANCE, ADMIN, CATALOG_MANAGER.
    Input is normalised to uppercase before saving, so "catalog_manager" and
    "CATALOG_MANAGER" are both accepted.

    Security rules:
      - 403 if caller is not ADMIN or superuser
      - 400 if role value is invalid (includes 'received' key showing what was sent)
      - 404 if target user does not exist
      - 400 if admin tries to demote their own account (anti-lockout)
      - 403 if non-superuser admin tries to assign or change an ADMIN role
    """
    # Debug log — helps trace malformed payloads from the frontend
    print(f"[role-update] user_id={user_id} body={request.data} caller={request.user.email}")

    target_user = get_object_or_404(User, pk=user_id)

    raw_role = request.data.get('role', '')
    if raw_role is None or str(raw_role).strip() == '':
        return Response({'error': 'role field is required.'}, status=status.HTTP_400_BAD_REQUEST)

    # Normalise to lowercase for validation; store as uppercase in DB
    new_role_lower = str(raw_role).strip().lower()
    new_role = new_role_lower.upper()

    if new_role_lower not in ASSIGNABLE_STAFF_ROLES:
        return Response(
            {
                'error': f'Invalid role. Allowed values: {", ".join(sorted(ASSIGNABLE_STAFF_ROLES))}',
                'received': raw_role,
            },
            status=status.HTTP_400_BAD_REQUEST
        )

    # Anti-lockout: an admin cannot demote their own account to a non-admin role.
    # They CAN reassign themselves to ADMIN (no-op) but nothing lower.
    if target_user == request.user and new_role != 'ADMIN':
        return Response(
            {'error': 'You cannot demote your own admin account.', 'received': raw_role},
            status=status.HTTP_400_BAD_REQUEST
        )

    # Only superusers may grant or revoke the ADMIN role for other users
    if new_role == 'ADMIN' and not request.user.is_superuser:
        return Response(
            {'error': 'Only a superuser can assign the ADMIN role.'},
            status=status.HTTP_403_FORBIDDEN
        )

    if target_user.role == 'ADMIN' and target_user != request.user and not request.user.is_superuser:
        return Response(
            {'error': 'Only a superuser can change the role of an ADMIN user.'},
            status=status.HTTP_403_FORBIDDEN
        )

    old_role = target_user.role
    target_user.role = new_role
    target_user.save(update_fields=['role'])
    print(f"[role-update] SUCCESS user_id={user_id} {old_role} -> {new_role}")

    return Response({
        'id': target_user.id,
        'username': target_user.username,
        'email': target_user.email,
        'old_role': old_role,
        'new_role': target_user.role,
        'message': f'Role updated from {old_role} to {new_role}.',
    })


class TargetedBrandAdminViewSet(viewsets.ModelViewSet):
    """
    Admin CRUD for TargetedPremiumBrand (Coming Soon teaser brands).

    GET    /api/admin/targeted-brands/         — list all
    POST   /api/admin/targeted-brands/         — create (multipart with logo/cover)
    GET    /api/admin/targeted-brands/<id>/    — retrieve
    PATCH  /api/admin/targeted-brands/<id>/    — partial update
    PUT    /api/admin/targeted-brands/<id>/    — full update
    DELETE /api/admin/targeted-brands/<id>/    — delete
    """
    queryset = TargetedPremiumBrand.objects.all().order_by('-created_at')
    serializer_class = TargetedPremiumBrandSerializer
    permission_classes = [IsAuthenticated, IsAdminRole]
    parser_classes = [MultiPartParser, FormParser, JSONParser]


# ── Two-Factor Authentication (TOTP) ─────────────────────────────────────────

@api_view(['POST'])
@permission_classes([IsAuthenticated])
def twofa_generate(request):
    """
    POST /api/auth/2fa/generate/

    Generates a fresh TOTP secret, persists it on the user (without enabling
    2FA yet), and returns the provisioning URI so the frontend can render a
    QR code for authenticator apps (Google Authenticator, Authy, etc.).
    """
    import pyotp
    secret = pyotp.random_base32()
    user = request.user
    user.totp_secret = secret
    user.save(update_fields=['totp_secret'])

    uri = pyotp.TOTP(secret).provisioning_uri(
        name=user.email or user.username,
        issuer_name='Icyuzi',
    )
    return Response({'provisioning_uri': uri, 'secret': secret})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def twofa_verify_setup(request):
    """
    POST /api/auth/2fa/verify-setup/

    Accepts {"code": "123456"}.  Verifies the code against the stored secret
    and, on success, flips is_2fa_enabled=True so future logins require TOTP.
    """
    import pyotp
    user = request.user
    code = (request.data.get('code') or '').strip()

    if not user.totp_secret:
        return Response(
            {'detail': 'No TOTP secret found. Call /generate/ first.'},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if not code:
        return Response(
            {'detail': 'code is required.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    totp = pyotp.TOTP(user.totp_secret)
    # valid_window=1 accepts the previous and next 30-second window to tolerate
    # minor clock drift between the server and the user's authenticator app.
    if not totp.verify(code, valid_window=1):
        return Response(
            {'detail': 'Invalid code. Please try again.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    user.is_2fa_enabled = True
    user.save(update_fields=['is_2fa_enabled'])
    return Response({'detail': '2FA has been enabled on your account.'})


@api_view(['POST'])
@permission_classes([AllowAny])
@authentication_classes([])
def twofa_disable(request):
    """
    POST /api/auth/2fa/disable/

    Authenticated endpoint — requires a valid TOTP code to prevent someone
    with a stolen session token from silently disabling 2FA.
    Accepts {"code": "123456"}.
    """
    import pyotp
    from rest_framework_simplejwt.authentication import JWTAuthentication
    # Manually authenticate — the view has no auth class so an expired/missing
    # token doesn't produce a 401 before we even read the body.
    jwt_auth = JWTAuthentication()
    try:
        result = jwt_auth.authenticate(request)
    except Exception:
        result = None
    if result is None:
        return Response({'detail': 'Authentication required.'}, status=status.HTTP_401_UNAUTHORIZED)
    user, _ = result

    code = (request.data.get('code') or '').strip()
    if not user.is_2fa_enabled:
        return Response({'detail': '2FA is not enabled on this account.'}, status=status.HTTP_400_BAD_REQUEST)
    if not code:
        return Response({'detail': 'code is required.'}, status=status.HTTP_400_BAD_REQUEST)

    totp = pyotp.TOTP(user.totp_secret)
    if not totp.verify(code, valid_window=1):
        return Response({'detail': 'Invalid code.'}, status=status.HTTP_400_BAD_REQUEST)

    user.is_2fa_enabled = False
    user.totp_secret = None
    user.save(update_fields=['is_2fa_enabled', 'totp_secret'])
    return Response({'detail': '2FA has been disabled.'})


@api_view(['POST'])
@permission_classes([AllowAny])
@authentication_classes([])
@throttle_classes([AuthRateThrottle])
def twofa_login(request):
    """
    POST /api/auth/2fa/login/

    Second step of a 2FA-gated login.
    Accepts {"temp_token": "<signed token from login response>", "code": "123456"}.
    Verifies the TOTP code and, on success, issues the JWT access + refresh tokens.
    The temp_token is valid for 5 minutes.
    """
    import pyotp
    from django.core import signing
    from django.core.signing import BadSignature, SignatureExpired

    temp_token = (request.data.get('temp_token') or '').strip()
    code = (request.data.get('code') or '').strip()

    if not temp_token or not code:
        return Response(
            {'detail': 'temp_token and code are required.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:
        payload = signing.loads(temp_token, salt='2fa-login', max_age=300)
    except SignatureExpired:
        return Response(
            {'detail': 'Session expired. Please log in again.'},
            status=status.HTTP_401_UNAUTHORIZED,
        )
    except BadSignature:
        return Response(
            {'detail': 'Invalid token.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    user = User.objects.filter(pk=payload.get('user_id')).first()
    if not user or not user.is_active:
        return Response({'detail': 'User not found.'}, status=status.HTTP_400_BAD_REQUEST)

    if not user.totp_secret:
        return Response({'detail': 'TOTP not configured for this account.'}, status=status.HTTP_400_BAD_REQUEST)

    totp = pyotp.TOTP(user.totp_secret)
    if not totp.verify(code, valid_window=1):
        return Response(
            {'detail': 'Invalid authentication code.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    refresh = RefreshToken.for_user(user)
    access = refresh.access_token

    response = Response({
        'refresh': str(refresh),
        'access': str(access),
        'requires_2fa': False,
        # Mirror the user block returned by the standard + Google login
        # endpoints so the mobile client's post-login navigation can
        # treat all three identically.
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
    })
    # Phase 1 cookie auth: cookies + JSON body in parallel.
    set_jwt_cookies(response, access=access, refresh=refresh, request=request)
    return response


# ============================================================================
# COOKIE AUTH ENDPOINTS — Phase 1
# ----------------------------------------------------------------------------
# Three small endpoints supporting the migration from localStorage tokens to
# HttpOnly cookies. The current frontend (Bearer header) is unaffected; these
# are for the new cookie-based frontend that ships in Phase 2.
# ============================================================================

from django.views.decorators.csrf import ensure_csrf_cookie
from django.utils.decorators import method_decorator
from rest_framework.views import APIView
from rest_framework_simplejwt.views import TokenRefreshView


@api_view(['GET'])
@permission_classes([AllowAny])
@authentication_classes([])
@ensure_csrf_cookie
def csrf_token(request):
    """
    GET /api/auth/csrf/

    Forces Django to set the csrftoken cookie on the response. The frontend
    calls this once at app boot to pick up the cookie, then attaches its
    value as the X-CSRFToken header on all subsequent mutating requests.

    Returns 200 with a noop body. The real payload is the Set-Cookie header.
    """
    return Response({'detail': 'CSRF cookie set'})


class CookieTokenRefreshView(TokenRefreshView):
    """
    POST /api/auth/token/refresh/

    Standard SimpleJWT refresh, but with two extras:

    1. If the request body has no `refresh` field, fall back to the
       refresh_token cookie. Cookie-based clients never need to put the
       token in the body.
    2. On a successful refresh, set a new access_token cookie (and, if
       rotation is enabled, a new refresh_token cookie) so the cookie-based
       client doesn't have to read the body to update its state.

    Bearer clients keep working — the JSON body is unchanged.
    """

    def post(self, request, *args, **kwargs):
        if not request.data.get('refresh'):
            refresh_cookie = request.COOKIES.get('refresh_token')
            if refresh_cookie:
                # request.data is a QueryDict; mutate via a copy
                data = request.data.copy()
                data['refresh'] = refresh_cookie
                request._full_data = data

        response = super().post(request, *args, **kwargs)

        if response.status_code == 200 and isinstance(response.data, dict):
            new_access = response.data.get('access')
            new_refresh = response.data.get('refresh')  # present only when ROTATE_REFRESH_TOKENS
            if new_access:
                set_jwt_cookies(response, access=new_access, refresh=new_refresh, request=request)
        return response


class LogoutView(APIView):
    """
    POST /api/auth/logout/

    Blacklists the refresh token (so it can't be used again even if the
    cookie was somehow extracted) and clears both auth cookies.

    Accepts the refresh token from the refresh_token cookie or from the
    request body. Either path is acceptable while we straddle the
    Bearer-to-cookie migration.

    Always returns 200 — even when no refresh is present, because at this
    point we want the client to forget any local tokens unconditionally.
    """
    permission_classes = [AllowAny]
    authentication_classes = []  # logout shouldn't require a valid access token

    def post(self, request, *args, **kwargs):
        from rest_framework_simplejwt.exceptions import TokenError
        refresh_token = (
            request.COOKIES.get('refresh_token')
            or request.data.get('refresh')
        )
        if refresh_token:
            try:
                RefreshToken(refresh_token).blacklist()
            except TokenError:
                pass  # already-blacklisted / malformed tokens are fine

        response = Response({'detail': 'Logged out'}, status=status.HTTP_200_OK)
        clear_jwt_cookies(response, request=request)
        return response


# ---------------------------------------------------------------------------
# Finance: per-vendor renewal reminder
# ---------------------------------------------------------------------------

@api_view(['POST'])
@permission_classes([IsFinanceOrAdmin])
def remind_vendor_renewal(request, vendor_id):
    """
    POST /api/finance/subscriptions/<vendor_id>/remind/

    Restricted to ADMIN / FINANCE roles. Sends a single bilingual renewal
    reminder email to the vendor whose VendorProfile.id == vendor_id.

    Returns
    -------
    200 OK
        {"success": true, "vendor_id": N, "email": "...", "sent": true}
    404
        Vendor not found.
    400
        Vendor has no email on file.
    502
        SMTP / Resend transport error (the vendor row exists but the email
        could not be delivered to the upstream provider).
    """
    from django.template.loader import render_to_string
    from django.core.mail import EmailMultiAlternatives

    vendor = get_object_or_404(
        VendorProfile.objects.select_related('user'),
        pk=vendor_id,
    )
    email = (vendor.user.email or '').strip()
    if not email:
        return Response(
            {'success': False, 'error': 'Vendor has no email address on file.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    frontend_url = getattr(settings, 'FRONTEND_URL', 'https://www.icyuzi.rw')
    subscription_url = f'{frontend_url}/dashboard/vendor/subscription'
    dashboard_url = f'{frontend_url}/dashboard/vendor'
    shop_url = build_shop_url(vendor.handle) or f'{frontend_url}/shop/{vendor.pk}'

    today = timezone.now().date()
    days_expired = None
    if vendor.subscription_expiry:
        try:
            days_expired = max((today - vendor.subscription_expiry).days, 0)
        except Exception:
            days_expired = None

    context = {
        'vendor': vendor,
        'shop_url': shop_url,
        'subscription_url': subscription_url,
        'dashboard_url': dashboard_url,
        'frontend_url': frontend_url,
        'subscription_expiry': vendor.subscription_expiry,
        'days_expired': days_expired,
        'sent_by': getattr(request.user, 'email', '') or '',
    }

    html_body = render_to_string('notifications/finance_renewal_reminder.html', context)
    text_lines = [
        f'Hello {vendor.shop_name},',
        '',
        ('Your Icyuzi Market premium subscription has expired and your '
         'products may no longer be visible to customers.'),
    ]
    if days_expired is not None:
        text_lines.append(f'It expired {days_expired} day(s) ago.')
    text_lines += [
        '',
        f'Renew now via MoMo: {subscription_url}',
        f'Dashboard         : {dashboard_url}',
        '',
        '— The Icyuzi Finance Team',
    ]

    subject = (
        '⚠️ Action Required: Renew your Icyuzi Market Subscription / '
        'Vugurura ifatabuguzi ryawe'
    )

    try:
        msg = EmailMultiAlternatives(
            subject=subject,
            body='\n'.join(text_lines),
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[email],
        )
        msg.attach_alternative(html_body, 'text/html')
        msg.send(fail_silently=False)
    except Exception as exc:
        logger.exception('Renewal reminder send failed for vendor %s: %s', vendor_id, exc)
        return Response(
            {
                'success': False,
                'vendor_id': vendor.id,
                'email': email,
                'error': f'Email transport error: {exc}',
            },
            status=status.HTTP_502_BAD_GATEWAY,
        )

    return Response(
        {
            'success': True,
            'vendor_id': vendor.id,
            'shop_name': vendor.shop_name,
            'email': email,
            'sent': True,
            'days_expired': days_expired,
        },
        status=status.HTTP_200_OK,
    )
