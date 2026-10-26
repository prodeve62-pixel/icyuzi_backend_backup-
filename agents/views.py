import threading

from rest_framework import status, generics, filters
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response
from django.utils import timezone
from django.db import IntegrityError
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.conf import settings
from users.handles import handle_problem, normalize_handle, shop_url as build_shop_url

from users.models import VendorProfile, VendorSubscription
from users.serializers import VendorProfileSerializer
from users.permissions import IsAgentOrAdmin
from .models import AgentTerritory, AgentCommission, Territory, ShopVisit
from .serializers import AgentTerritorySerializer, TerritorySerializer, ShopVisitSerializer

User = get_user_model()

# Agent referral commission schedule (RWF paid by Icyuzi to the agent,
# NOT a fee charged to the vendor). Keys match VendorSubscription.PACKAGE_PRICES.
# The legacy 3,000 RWF row is intentionally retained so commissions on
# old BASIC subscriptions can still be calculated (historical accounting);
# the 3,000 entry will never be hit for NEW subscriptions because the
# BASIC tier is no longer offered.
COMMISSION_MAP = {
    3000:  1000,   # retired BASIC tier — historical only
    5000:  1500,   # Basic (STANDARD)
    10000: 2000,   # VIP (PREMIUM)
    40000: 6000,   # Enterprise (BUSINESS) — scaled proportionally
}


# ─────────────────────────────────────────────────────────────────────────────
# Internal helpers
# ─────────────────────────────────────────────────────────────────────────────

def _send_welcome_email(vendor_email, full_name, shop_name, handle, password):
    """
    Fire-and-forget welcome email sent in a daemon thread so it never blocks
    the HTTP response.  Uses the project's configured email backend.
    """
    shop_url = build_shop_url(handle)
    subject = "Welcome to Icyuzi Market - Your Shop is Ready!"
    body = (
        f"Dear {full_name},\n\n"
        f"Welcome to Icyuzi Market! Your shop has been set up by one of our "
        f"field agents and is ready to go.\n\n"
        f"  Shop Name : {shop_name}\n"
        f"  Shop URL  : {shop_url}\n\n"
        f"Your login credentials\n"
        f"  Email    : {vendor_email}\n"
        f"  Password : {password}\n\n"
        f"For security, please log in at https://icyuzi.rw/login and change "
        f"your password as soon as possible.\n\n"
        f"To start selling:\n"
        f"  1. Log in to your vendor dashboard.\n"
        f"  2. Add your products.\n"
        f"  3. Submit a subscription request to make your shop publicly visible.\n\n"
        f"If you have any questions, our support team is always here to help.\n\n"
        f"Welcome aboard!\n"
        f"The Icyuzi Market Team\n"
    )

    def _send():
        try:
            send_mail(
                subject=subject,
                message=body,
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[vendor_email],
                fail_silently=True,
            )
            print(f"[welcome-email] Sent to {vendor_email}")
        except Exception as exc:
            print(f"[welcome-email] Failed for {vendor_email}: {exc}")

    thread = threading.Thread(target=_send, daemon=True)
    thread.start()


# ─────────────────────────────────────────────────────────────────────────────
# Endpoints
# ─────────────────────────────────────────────────────────────────────────────

@api_view(['GET', 'POST'])
@permission_classes([IsAgentOrAdmin])
def territories(request):
    """
    GET  /api/agent/territories/  – list ALL agents' claims for today
    POST /api/agent/territories/  – claim a new territory for today

    GET response lets any agent see which locations are already taken today.

    POST body:
      location_name  (required) – e.g. "Kicukiro Centre"
      notes          (optional) – free-text notes about the visit

    The agent and date are assigned automatically from request.user / today.
    Returns 201 on success, 409 if that location is already claimed today.
    """
    today = timezone.now().date()

    if request.method == 'GET':
        claims = (
            AgentTerritory.objects.filter(date=today)
            .select_related('agent')
            .order_by('-created_at')
        )
        serializer = AgentTerritorySerializer(claims, many=True)
        return Response(serializer.data)

    # POST — claim a territory
    location_name = (request.data.get('location_name') or '').strip()
    if not location_name:
        return Response(
            {'error': 'location_name is required.'},
            status=status.HTTP_400_BAD_REQUEST,
        )
    notes = (request.data.get('notes') or '').strip()

    try:
        territory = AgentTerritory.objects.create(
            agent=request.user,
            location_name=location_name,
            notes=notes,
            date=today,
        )
    except IntegrityError:
        return Response(
            {
                'error': f'The location "{location_name}" is already claimed for today.',
                'location_name': location_name,
                'date': today.isoformat(),
            },
            status=status.HTTP_409_CONFLICT,
        )

    serializer = AgentTerritorySerializer(territory)
    return Response(serializer.data, status=status.HTTP_201_CREATED)


@api_view(['GET'])
@permission_classes([IsAgentOrAdmin])
def today_territories(request):
    """
    GET /api/agent/territory/today/
    GET /api/agent/territories/today/

    Returns all territory claims for today across all agents.
    Agents use this to see which locations are already taken.
    """
    today = timezone.now().date()
    claims = AgentTerritory.objects.filter(date=today).select_related('agent')
    serializer = AgentTerritorySerializer(claims, many=True)
    return Response(serializer.data)


@api_view(['GET', 'POST'])
@permission_classes([IsAgentOrAdmin])
def vendors(request):
    """
    GET  /api/agent/vendors/   – list vendors onboarded by this agent
    POST /api/agent/vendors/   – register a new vendor on the spot
    """
    if request.method == 'GET':
        return _list_vendors(request)
    return _register_vendor(request)


def _list_vendors(request):
    """Return all vendors onboarded by the requesting agent."""
    profiles = VendorProfile.objects.filter(
        onboarded_by=request.user
    ).select_related('user', 'province', 'district', 'sector', 'category').order_by('-id')
    serializer = VendorProfileSerializer(profiles, many=True, context={'request': request})
    return Response(serializer.data)


def _register_vendor(request):
    """
    POST /api/agent/vendors/

    Agent registers a new vendor on the spot.

    Required body fields:
      full_name   – vendor's real name (split into first/last on User)
      email       – must be unique across all users
      password    – min 6 characters; hashed via set_password()
      phone       – used for phone_number and payment_phone on profile
      shop_name   – display name for the shop
      handle      – vanity URL handle (e.g. "infinitystore"); must be unique
      address     – physical address of the shop

    Optional (full store profile — matches the customer "Become a vendor" flow;
    the mobile client omits any field left blank, so the old minimal payload
    keeps working):
      category        – category name string (e.g. "Fashion") or integer PK
      province        – Province PK
      district        – District PK
      sector          – Sector PK
      description     – stored as description_en
      description_rw  – Kinyarwanda description
      payment_phone   – MoMo/Airtel payout number (defaults to `phone`)
      payment_name    – payout account holder name
      whatsapp_number – WhatsApp contact number
      profile_image   – shop logo/avatar (multipart file)
      cover_image     – shop banner (multipart file)

    On success:
      • User is created with role=VENDOR
      • VendorProfile is created with onboarded_by = request.user (the agent)
      • A welcome email is dispatched in a background thread containing the
        shop URL (https://{handle}.icyuzi.rw) and the plaintext password so
        the vendor can log in for the first time.

    Returns 400 with a field-keyed error dict if validation fails.
    """
    # ── Extract fields ─────────────────────────────────────────────────────
    full_name   = (request.data.get('full_name')   or '').strip()
    email       = (request.data.get('email')        or '').strip().lower()
    password    = (request.data.get('password')     or '')
    phone       = (request.data.get('phone')        or '').strip()
    shop_name   = (request.data.get('shop_name')    or '').strip()
    handle      = normalize_handle(request.data.get('handle'))
    address     = (request.data.get('address')      or '').strip()
    category_raw = request.data.get('category')

    # ── Full-profile optional fields (additive; blank when omitted) ─────────
    description    = (request.data.get('description')     or '').strip()
    description_rw = (request.data.get('description_rw')  or '').strip()
    payment_phone  = (request.data.get('payment_phone')   or '').strip()
    payment_name   = (request.data.get('payment_name')    or '').strip()
    whatsapp_number = (request.data.get('whatsapp_number') or '').strip()

    def _int(key):
        """Parse an optional integer FK id; treat '', None, 'null' as absent."""
        raw = request.data.get(key)
        if raw in (None, '', 'null'):
            return None
        try:
            return int(raw)
        except (TypeError, ValueError):
            return None

    # ── Required-field validation ──────────────────────────────────────────
    errors = {}
    if not full_name:
        errors['full_name'] = 'Full name is required.'
    if not email:
        errors['email'] = 'Email is required.'
    if not password:
        errors['password'] = 'Password is required.'
    elif len(password) < 6:
        errors['password'] = 'Password must be at least 6 characters.'
    if not phone:
        errors['phone'] = 'Phone number is required.'
    if not shop_name:
        errors['shop_name'] = 'Shop name is required.'
    if not handle:
        errors['handle'] = 'Shop handle (@ username) is required.'
    elif handle_problem(handle):
        # The handle becomes the shop's subdomain — see users/handles.py.
        errors['handle'] = handle_problem(handle)
    if not address:
        errors['address'] = 'Address is required.'
    if errors:
        return Response(errors, status=status.HTTP_400_BAD_REQUEST)

    # ── Uniqueness checks ──────────────────────────────────────────────────
    if User.objects.filter(email__iexact=email).exists():
        return Response(
            {'error': f'The email address "{email}" is already registered.', 'field': 'email'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    if VendorProfile.objects.filter(handle=handle).exists():
        return Response(
            {'error': f'The handle "@{handle}" is already taken. Please choose another.', 'field': 'handle'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    # ── Resolve optional FK: category (accepts name string or integer PK) ──
    category = None
    if category_raw not in (None, ''):
        from products.models import Category
        # Try integer PK first
        try:
            category = Category.objects.get(pk=int(category_raw))
        except (ValueError, TypeError):
            # Not an int — treat as a name string; find by name_en (case-insensitive) or create
            category_name = str(category_raw).strip()
            category = Category.objects.filter(name_en__iexact=category_name).first()
            if not category:
                slug = category_name.lower().replace(' ', '-')
                # Ensure slug uniqueness
                base_slug = slug
                counter = 1
                while Category.objects.filter(slug=slug).exists():
                    slug = f'{base_slug}-{counter}'
                    counter += 1
                category = Category.objects.create(
                    name_en=category_name,
                    name_rw=category_name,
                    slug=slug,
                )
        except Category.DoesNotExist:
            return Response(
                {'error': f'Category with id "{category_raw}" does not exist.', 'field': 'category'},
                status=status.HTTP_400_BAD_REQUEST,
            )

    # ── Derive a collision-free username from email prefix ─────────────────
    base_username = email.split('@')[0]
    username = base_username
    counter = 1
    while User.objects.filter(username=username).exists():
        username = f'{base_username}{counter}'
        counter += 1

    # ── Parse full_name → first_name + last_name ───────────────────────────
    name_parts = full_name.split(' ', 1)
    first_name = name_parts[0]
    last_name  = name_parts[1] if len(name_parts) > 1 else ''

    # ── Create user & profile ──────────────────────────────────────────────
    vendor_user = None
    try:
        vendor_user = User(
            username=username,
            email=email,
            first_name=first_name,
            last_name=last_name,
            role='VENDOR',
            phone_number=phone,
        )
        vendor_user.set_password(password)   # explicitly hash via Django's PBKDF2
        vendor_user.save()

        vendor_profile = VendorProfile.objects.create(
            user=vendor_user,
            shop_name=shop_name,
            handle=handle,
            address=address,
            phone_number=phone,
            payment_phone=payment_phone or phone,
            payment_name=payment_name,
            whatsapp_number=whatsapp_number,
            description_en=description,
            description_rw=description_rw,
            category=category,
            onboarded_by=request.user,
        )

        # ── Location FKs (set by id only when provided & valid) ────────────
        prov_id = _int('province')
        dist_id = _int('district')
        sect_id = _int('sector')
        if prov_id is not None:
            vendor_profile.province_id = prov_id
        if dist_id is not None:
            vendor_profile.district_id = dist_id
        if sect_id is not None:
            vendor_profile.sector_id = sect_id

        # ── Images (multipart uploads) ─────────────────────────────────────
        if 'profile_image' in request.FILES:
            vendor_profile.profile_image = request.FILES['profile_image']
        if 'cover_image' in request.FILES:
            vendor_profile.cover_image = request.FILES['cover_image']

        vendor_profile.save()

    except Exception as exc:
        # Roll back the user row if profile creation failed
        if vendor_user and vendor_user.pk:
            vendor_user.delete()
        import traceback
        return Response(
            {'error': str(exc), 'detail': traceback.format_exc()},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    # ── Send welcome email (non-blocking) ──────────────────────────────────
    _send_welcome_email(
        vendor_email=email,
        full_name=full_name,
        shop_name=shop_name,
        handle=handle,
        password=password,
    )

    serializer = VendorProfileSerializer(vendor_profile, context={'request': request})
    return Response(
        {
            'message': (
                f'Vendor "{shop_name}" registered successfully. '
                f'A welcome email with login credentials has been sent to {email}.'
            ),
            'vendor': serializer.data,
        },
        status=status.HTTP_201_CREATED,
    )


@api_view(['GET'])
@permission_classes([IsAgentOrAdmin])
def agent_dashboard(request):
    """
    GET /api/agent/dashboard/

    Returns the agent's daily overview:
    - today_territories: locations the agent claimed today
    - vendors_onboarded: all vendors this agent has registered
    - total_earnings: commission sum from all onboarded vendors' active subscriptions
    - vendor_count: total number of vendors onboarded

    Commission schedule:
       5,000 RWF subscription (Basic)      → 1,500 RWF commission
      10,000 RWF subscription (VIP)        → 2,000 RWF commission
      40,000 RWF subscription (Enterprise) → 6,000 RWF commission
      3,000 RWF subscription (legacy BASIC, retired) → 1,000 RWF commission
    """
    agent = request.user
    today = timezone.now().date()

    # Today's territories for this agent
    my_territories = AgentTerritory.objects.filter(
        agent=agent, date=today
    ).order_by('-created_at')
    territory_data = AgentTerritorySerializer(my_territories, many=True).data

    # Vendors onboarded by this agent
    onboarded_profiles = VendorProfile.objects.filter(
        onboarded_by=agent
    ).select_related('user', 'province', 'district', 'sector', 'category')

    PLAN_LABELS = {
        'STANDARD': 'Basic – 5,000 RWF/month',
        'PREMIUM':  'VIP – 10,000 RWF/month',
        'BUSINESS': 'Enterprise – 40,000 RWF/month',
        'BASIC':    'Basic (legacy) – 3,000 RWF/month',
    }

    vendor_list = []
    total_commission = 0

    for profile in onboarded_profiles:
        latest_sub = VendorSubscription.objects.filter(
            vendor=profile, status='APPROVED'
        ).order_by('-created_at').first()

        commission = 0
        subscription_amount = None
        plan_name = None
        vendor_sub_status = 'Pending'

        if latest_sub:
            subscription_amount = float(latest_sub.amount)
            commission = COMMISSION_MAP.get(int(latest_sub.amount), 0)
            is_expired = latest_sub.is_expired() if hasattr(latest_sub, 'is_expired') else (
                latest_sub.end_date is not None and latest_sub.end_date < today
            )
            vendor_sub_status = 'Expired' if is_expired else 'Active'
            plan_name = PLAN_LABELS.get(latest_sub.package, latest_sub.package)
            total_commission += commission

        vendor_list.append({
            'id': profile.id,
            'user_id': profile.user_id,
            'shop_name': profile.shop_name,
            'handle': profile.handle,
            'email': profile.user.email,
            'phone_number': profile.phone_number,
            'is_approved': profile.is_approved,
            'subscription_status': vendor_sub_status,
            'plan_name': plan_name,
            'subscription_amount': subscription_amount,
            'commission': commission,
        })

    return Response({
        'today_territories': territory_data,
        'vendors_onboarded': vendor_list,
        'vendor_count': len(vendor_list),
        'total_commission': total_commission,
        'unpaid_commission': total_commission,
        'earned_commission': 0,
        'commission_schedule': {
            '5000': 1500,    # Basic
            '10000': 2000,   # VIP
            '40000': 6000,   # Enterprise
            '3000': 1000,    # legacy BASIC (retired)
        },
    })


@api_view(['GET'])
@permission_classes([IsAgentOrAdmin])
def agent_earnings(request):
    """
    GET /api/agent/earnings/

    Returns a full commission breakdown for the agent.

    Commission rules (based on the vendor's latest APPROVED subscription):
      No active/approved subscription  → commission = 0,  status = 'Pending'
      APPROVED, plan  5,000 RWF (Basic)      → commission = 1,500 RWF
      APPROVED, plan 10,000 RWF (VIP)        → commission = 2,000 RWF
      APPROVED, plan 40,000 RWF (Enterprise) → commission = 6,000 RWF
      APPROVED, plan  3,000 RWF (legacy BASIC, retired) → commission = 1,000 RWF

    Response fields:
      total_commission   – sum of all commissions from APPROVED vendors
      unpaid_commission  – commissions not yet paid out to the agent
      earned_commission  – commissions already paid out (requires payout tracking; 0 until implemented)
      vendor_count       – total vendors onboarded by this agent
      active_vendor_count – vendors with a current APPROVED (non-expired) subscription
      commission_schedule – the fixed commission map
      vendors             – per-vendor detail rows
    """
    agent = request.user
    from django.utils import timezone as tz

    onboarded_profiles = VendorProfile.objects.filter(
        onboarded_by=agent
    ).select_related('user', 'category').order_by('-id')

    vendor_rows = []
    total_commission = 0
    active_vendor_count = 0

    PLAN_LABELS = {
        'STANDARD': 'Basic – 5,000 RWF/month',
        'PREMIUM':  'VIP – 10,000 RWF/month',
        'BUSINESS': 'Enterprise – 40,000 RWF/month',
        'BASIC':    'Basic (legacy) – 3,000 RWF/month',
    }

    for profile in onboarded_profiles:
        # Latest APPROVED subscription
        latest_sub = VendorSubscription.objects.filter(
            vendor=profile, status='APPROVED'
        ).order_by('-created_at').first()

        commission = 0
        subscription_amount = None
        plan_name = None
        vendor_sub_status = 'Pending'   # no active subscription

        if latest_sub:
            subscription_amount = float(latest_sub.amount)
            commission = COMMISSION_MAP.get(int(latest_sub.amount), 0)

            # Check whether the subscription is still active (not expired)
            is_expired = latest_sub.is_expired() if hasattr(latest_sub, 'is_expired') else (
                latest_sub.end_date is not None and latest_sub.end_date < tz.now().date()
            )

            if is_expired:
                vendor_sub_status = 'Expired'
            else:
                vendor_sub_status = 'Active'
                active_vendor_count += 1

            plan_name = PLAN_LABELS.get(latest_sub.package, latest_sub.package)
            total_commission += commission

        vendor_rows.append({
            'id': profile.id,
            'shop_name': profile.shop_name,
            'handle': profile.handle,
            'email': profile.user.email,
            'phone_number': profile.phone_number,
            'subscription_status': vendor_sub_status,
            'plan_name': plan_name,
            'subscription_amount': subscription_amount,
            'commission': commission,
        })

    # Pull real payout state from AgentCommission records
    commission_records = AgentCommission.objects.filter(agent=agent)
    earned_commission = int(sum(r.amount for r in commission_records if r.is_paid))
    unpaid_commission = int(sum(r.amount for r in commission_records if not r.is_paid))
    # total_commission from live subscription data is the ground truth;
    # align it with the sum of all commission records.
    total_commission = earned_commission + unpaid_commission

    return Response({
        'total_commission': total_commission,
        'unpaid_commission': unpaid_commission,
        'earned_commission': earned_commission,
        'vendor_count': len(vendor_rows),
        'active_vendor_count': active_vendor_count,
        'commission_schedule': {
            '5000': 1500,    # Basic
            '10000': 2000,   # VIP
            '40000': 6000,   # Enterprise
            '3000': 1000,    # legacy BASIC (retired)
        },
        'vendors': vendor_rows,
    })


@api_view(['POST'])
@permission_classes([IsAgentOrAdmin])
def sign_contract(request):
    """
    POST /api/agent/contract/sign/

    Accepts national_id, address, and signature_data.
    Updates the authenticated user's profile and stamps contract_signed_at.
    """
    user = request.user

    national_id = request.data.get('national_id', '').strip()
    address = request.data.get('address', '').strip()
    signature_data = request.data.get('signature_data', '').strip()

    errors = {}
    if not national_id:
        errors['national_id'] = 'National ID is required.'
    if not address:
        errors['address'] = 'Address is required.'
    if not signature_data:
        errors['signature_data'] = 'Signature data is required.'
    if errors:
        return Response(errors, status=status.HTTP_400_BAD_REQUEST)

    user.national_id = national_id
    user.address = address
    user.signature_data = signature_data
    user.contract_signed_at = timezone.now()
    user.save(update_fields=['national_id', 'address', 'signature_data', 'contract_signed_at'])

    return Response({
        'message': 'Contract signed successfully.',
        'contract_signed_at': user.contract_signed_at,
        'has_signed_contract': True,
    }, status=status.HTTP_200_OK)


# ─────────────────────────────────────────────────────────────────────────────
# Territory CRUD (admin: full CRUD; agents: read-only)
# ─────────────────────────────────────────────────────────────────────────────

class TerritoryListView(generics.ListCreateAPIView):
    """
    GET  /api/agent/territories-list/   – list all territories (agents + admins)
    POST /api/agent/territories-list/   – create a territory (admins only)
    """
    serializer_class = TerritorySerializer
    queryset = Territory.objects.all()
    filter_backends = [filters.SearchFilter]
    search_fields = ['name', 'city_or_district']

    def get_permissions(self):
        if self.request.method == 'POST':
            return [IsAdminUser()]
        return [IsAgentOrAdmin()]


class TerritoryDetailView(generics.RetrieveUpdateDestroyAPIView):
    """
    GET    /api/agent/territories-list/<pk>/  – retrieve (agents + admins)
    PATCH  /api/agent/territories-list/<pk>/  – update (admins only)
    DELETE /api/agent/territories-list/<pk>/  – delete (admins only)
    """
    serializer_class = TerritorySerializer
    queryset = Territory.objects.all()

    def get_permissions(self):
        if self.request.method in ('PATCH', 'PUT', 'DELETE'):
            return [IsAdminUser()]
        return [IsAgentOrAdmin()]


# ─────────────────────────────────────────────────────────────────────────────
# ShopVisit CRUD with filters
# ─────────────────────────────────────────────────────────────────────────────

class ShopVisitListView(generics.ListCreateAPIView):
    """
    GET  /api/agent/shop-visits/   – list visits
    POST /api/agent/shop-visits/   – log a new visit (agent or admin)

    Query params:
      ?date=today          – filter by today's scheduled_date
      ?date=YYYY-MM-DD     – filter by specific date
      ?agent=me            – only my visits
      ?territory_id=<pk>   – filter by territory
      ?status=PENDING|ONBOARDED|REJECTED|FOLLOW_UP
    """
    serializer_class = ShopVisitSerializer
    permission_classes = [IsAgentOrAdmin]

    def get_queryset(self):
        qs = ShopVisit.objects.select_related('territory', 'agent').all()
        request = self.request
        params = request.query_params

        date_param = params.get('date')
        if date_param == 'today':
            qs = qs.filter(scheduled_date=timezone.now().date())
        elif date_param:
            qs = qs.filter(scheduled_date=date_param)

        if params.get('agent') == 'me':
            qs = qs.filter(agent=request.user)

        territory_id = params.get('territory_id')
        if territory_id:
            qs = qs.filter(territory_id=territory_id)

        visit_status = params.get('status')
        if visit_status:
            qs = qs.filter(status=visit_status.upper())

        return qs

    def perform_create(self, serializer):
        # scheduled_date is optional on the wire (the mobile client omits it
        # when the agent doesn't pick a date); default it to today.
        extra = {'agent': self.request.user}
        if not serializer.validated_data.get('scheduled_date'):
            extra['scheduled_date'] = timezone.now().date()
        serializer.save(**extra)


class ShopVisitDetailView(generics.RetrieveUpdateDestroyAPIView):
    """
    GET    /api/agent/shop-visits/<pk>/  – retrieve
    PATCH  /api/agent/shop-visits/<pk>/  – update status/notes (owner or admin)
    DELETE /api/agent/shop-visits/<pk>/  – delete (admin only)
    """
    serializer_class = ShopVisitSerializer
    queryset = ShopVisit.objects.select_related('territory', 'agent').all()

    def get_permissions(self):
        if self.request.method == 'DELETE':
            return [IsAdminUser()]
        return [IsAgentOrAdmin()]
