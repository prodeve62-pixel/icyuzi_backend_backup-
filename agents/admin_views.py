"""
Admin-only views for managing Field Agents.

All endpoints require the ADMIN role (or Django superuser).
Routes are mounted under /api/admin/agents/ in config/urls.py.
"""
from django.contrib.auth import get_user_model
from django.db.models import Count
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from users.models import VendorProfile, VendorSubscription
from users.permissions import IsAdminRole, IsFinanceOrAdmin
from config.image_utils import safe_image_url
from .models import AgentTerritory, AgentCommission

User = get_user_model()

# Agent referral commission schedule (RWF paid by Icyuzi to the agent,
# NOT a fee charged to the vendor).  Keys match VendorSubscription.PACKAGE_PRICES.
COMMISSION_MAP = {
    3000:  1000,   # retired BASIC tier — historical only
    5000:  1500,   # Basic (STANDARD)
    10000: 2000,   # VIP (PREMIUM)
    40000: 6000,   # Enterprise (BUSINESS)
}

PLAN_LABELS = {
    'STANDARD': 'Basic – 5,000 RWF/month',
    'PREMIUM':  'VIP – 10,000 RWF/month',
    'BUSINESS': 'Enterprise – 40,000 RWF/month',
    'BASIC':    'Basic (legacy) – 3,000 RWF/month',
}


def _commission_for_sub(sub):
    """Return the RWF commission integer for a VendorSubscription instance."""
    try:
        return COMMISSION_MAP.get(int(sub.amount), 0)
    except (TypeError, ValueError):
        return 0


def _sub_is_expired(sub):
    """Return True if the subscription's end_date has passed."""
    if hasattr(sub, 'is_expired'):
        return sub.is_expired()
    return sub.end_date is not None and sub.end_date < timezone.now().date()


def _sync_commission_records(agent, approved_subs):
    """
    Ensure an AgentCommission row exists for every APPROVED subscription
    belonging to vendors onboarded by this agent.  New rows default to
    is_paid=False.

    Returns a dict keyed by subscription_id for fast lookups.
    """
    for sub in approved_subs:
        AgentCommission.objects.get_or_create(
            agent=agent,
            subscription=sub,
            defaults={
                'vendor': sub.vendor,
                'amount': _commission_for_sub(sub),
                'is_paid': False,
            },
        )
    records = AgentCommission.objects.filter(agent=agent)
    return {r.subscription_id: r for r in records}


def _agent_territory_rows(agent, today_only=False):
    """
    Return a list of territory dicts for an agent.
    If today_only=True, restrict to today's claims; otherwise return all.
    """
    qs = AgentTerritory.objects.filter(agent=agent).order_by('-date', '-created_at')
    if today_only:
        qs = qs.filter(date=timezone.now().date())
    return [
        {
            'id': t.id,
            'location_name': t.location_name,
            'notes': t.notes,
            'date': t.date.isoformat(),
            'claimed_at': t.created_at.isoformat(),
        }
        for t in qs
    ]


# ─────────────────────────────────────────────────────────────────────────────
# GET /api/admin/agents/
# ─────────────────────────────────────────────────────────────────────────────

@api_view(['GET'])
@permission_classes([IsAdminRole])
def admin_agent_list(request):
    """
    GET /api/admin/agents/

    Returns all agents with aggregated performance data, plus top-level
    summary stats for the admin dashboard header cards.

    Per-agent fields:
      id, username, email, phone_number, date_joined
      total_vendors_onboarded  – count of vendors where onboarded_by = agent
      pending_commission       – RWF integer sum of unpaid commissions
      total_paid               – RWF integer sum of paid commissions
      claimed_places           – list of all territory claims for this agent
                                 (location_name, date, claimed_at)
      last_active_territory    – most recent location_name (or null)
      last_active_date         – date of that claim (or null)

    Top-level summary:
      total_agents             – number of agents on the platform
      total_pending_payouts    – RWF sum of all unpaid commissions across agents
      total_agent_vendors      – total vendors onboarded by any agent
    """
    # Fetch agents — no annotation needed; we build counts separately below.
    agents = User.objects.filter(role__iexact='AGENT').order_by('-date_joined')

    # Debug log — visible in Railway container logs.
    agent_count = agents.count()
    print(f"[admin_agent_list] Found {agent_count} agents with role='AGENT'")

    # Build a vendor-count dict keyed by agent (User) ID.
    # Querying VendorProfile directly avoids the multi-FK JOIN ambiguity that
    # can make Count('onboarded_vendors') return 0 on the User queryset.
    vendor_count_by_agent = dict(
        VendorProfile.objects.filter(onboarded_by__isnull=False)
        .values('onboarded_by_id')
        .annotate(cnt=Count('id'))
        .values_list('onboarded_by_id', 'cnt')
    )
    print(f"[admin_agent_list] vendor_count_by_agent={vendor_count_by_agent}")

    # Summary-level total: every vendor onboarded by any agent.
    total_agent_vendors = sum(vendor_count_by_agent.values())

    agent_rows = []
    total_pending_payouts = 0

    for agent in agents:
        vendor_count = vendor_count_by_agent.get(agent.id, 0)

        # Get vendor IDs via a direct filter — avoids multi-FK reverse-relation issues.
        vendor_ids = list(
            VendorProfile.objects.filter(onboarded_by_id=agent.id)
            .values_list('id', flat=True)
        )
        print(f"[admin_agent_list] Agent {agent.username} (id={agent.id}) → vendor_count={vendor_count}, vendor_ids={vendor_ids}")

        approved_subs = list(
            VendorSubscription.objects.filter(
                vendor_id__in=vendor_ids, status='APPROVED'
            ).select_related('vendor')
        )

        # Sync commission rows, get back a sub_id → record dict
        commission_by_sub = _sync_commission_records(agent, approved_subs)

        pending_commission = sum(
            int(r.amount) for r in commission_by_sub.values() if not r.is_paid
        )
        total_paid = sum(
            int(r.amount) for r in commission_by_sub.values() if r.is_paid
        )
        total_pending_payouts += pending_commission

        # Territory claims
        claimed_places = _agent_territory_rows(agent)
        last_territory = claimed_places[0] if claimed_places else None

        agent_rows.append({
            'id': agent.id,
            'username': agent.username,
            'email': agent.email,
            'phone_number': agent.phone_number,
            'payment_number': agent.payment_number,
            'date_joined': agent.date_joined,
            'total_vendors_onboarded': vendor_count,
            'pending_commission': pending_commission,
            'total_paid': total_paid,
            'total_commission': pending_commission + total_paid,
            'claimed_places': claimed_places,
            'last_active_territory': last_territory['location_name'] if last_territory else None,
            'last_active_date': last_territory['date'] if last_territory else None,
        })

    return Response({
        'summary': {
            'total_agents': len(agent_rows),
            'total_vendors': total_agent_vendors,
            'pending_payouts': total_pending_payouts,
        },
        'agents': agent_rows,
    })


# ─────────────────────────────────────────────────────────────────────────────
# GET /api/admin/agents/<agent_id>/
# ─────────────────────────────────────────────────────────────────────────────

@api_view(['GET'])
@permission_classes([IsAdminRole])
def admin_agent_detail(request, agent_id):
    """
    GET /api/admin/agents/<agent_id>/

    Detailed commission + territory breakdown for a single agent.
    Per-vendor row includes: plan_name, subscription_status, commission,
    commission_paid, paid_at.
    """
    try:
        agent = User.objects.get(id=agent_id, role__iexact='AGENT')
    except User.DoesNotExist:
        return Response(
            {'error': f'Agent with id {agent_id} not found.'},
            status=status.HTTP_404_NOT_FOUND,
        )

    vendors = VendorProfile.objects.filter(
        onboarded_by=agent
    ).select_related('user', 'category')

    vendor_ids = list(vendors.values_list('id', flat=True))
    approved_subs = list(
        VendorSubscription.objects.filter(
            vendor_id__in=vendor_ids, status='APPROVED'
        ).select_related('vendor')
    )

    commission_by_sub = _sync_commission_records(agent, approved_subs)
    sub_by_vendor = {s.vendor_id: s for s in approved_subs}

    vendor_rows = []
    for profile in vendors:
        sub = sub_by_vendor.get(profile.id)
        if sub:
            record = commission_by_sub.get(sub.id)
            commission_amount = int(record.amount) if record else _commission_for_sub(sub)
            is_paid = record.is_paid if record else False
            paid_at = record.paid_at if record else None
            sub_status = 'Expired' if _sub_is_expired(sub) else 'Active'
            plan_name = PLAN_LABELS.get(sub.package, sub.package)
            sub_amount = float(sub.amount)
        else:
            commission_amount = 0
            is_paid = False
            paid_at = None
            sub_status = 'Pending'
            plan_name = None
            sub_amount = None

        vendor_rows.append({
            'id': profile.id,
            'shop_name': profile.shop_name,
            'handle': profile.handle,
            'email': profile.user.email,
            'phone_number': profile.phone_number,
            'subscription_status': sub_status,
            'plan_name': plan_name,
            'subscription_amount': sub_amount,
            'commission': commission_amount,
            'commission_paid': is_paid,
            'paid_at': paid_at,
        })

    pending = sum(v['commission'] for v in vendor_rows if not v['commission_paid'])
    total_paid = sum(v['commission'] for v in vendor_rows if v['commission_paid'])
    claimed_places = _agent_territory_rows(agent)

    full_name = f"{agent.first_name} {agent.last_name}".strip() or agent.username
    ceo_signature_url = request.build_absolute_uri('/static/assets/ceo_signature.png')

    return Response({
        # Profile
        'id': agent.id,
        'username': agent.username,
        'full_name': full_name,
        'email': agent.email,
        'phone': agent.phone_number,
        'phone_number': agent.phone_number,   # kept for backwards-compat
        'payment_number': agent.payment_number,
        'national_id': agent.national_id,
        'address': agent.address,
        'contract_signed_at': agent.contract_signed_at,
        'signature_data': agent.signature_data,
        'has_signed_contract': agent.has_signed_contract,
        'ceo_signature_url': ceo_signature_url,
        'date_joined': agent.date_joined,
        # Aggregated stats
        'vendors_onboarded': len(vendor_rows),
        'total_vendors_onboarded': len(vendor_rows),  # backwards-compat alias
        'pending_commission': pending,
        'total_earned': total_paid,
        'total_paid': total_paid,              # backwards-compat alias
        'total_commission': pending + total_paid,
        # Nested data (compact summary — full paginated lists via sub-routes)
        'claimed_places': claimed_places,
        'commission_schedule': {'5000': 1500, '10000': 2000, '40000': 6000, '3000': 1000},
        'vendors': vendor_rows,
    })


# ─────────────────────────────────────────────────────────────────────────────
# POST /api/admin/agents/<agent_id>/payout/
# ─────────────────────────────────────────────────────────────────────────────

@api_view(['POST'])
@permission_classes([IsAdminRole])
def admin_agent_payout(request, agent_id):
    """
    POST /api/admin/agents/<agent_id>/payout/

    Marks pending commissions as paid (is_paid=True, paid_at=now).
    Call this after the admin has sent the MoMo transfer.

    Optional body field:
      vendor_ids  – list of VendorProfile IDs to pay selectively.
                    If omitted, ALL pending commissions for the agent are paid.

    Returns: commissions_paid, total_paid (RWF integer), paid_at.
    """
    try:
        agent = User.objects.get(id=agent_id, role__iexact='AGENT')
    except User.DoesNotExist:
        return Response(
            {'error': f'Agent with id {agent_id} not found.'},
            status=status.HTTP_404_NOT_FOUND,
        )

    vendor_ids_filter = request.data.get('vendor_ids')  # optional list

    # Sync commission rows first
    vendors = VendorProfile.objects.filter(onboarded_by=agent)
    vendor_ids = list(vendors.values_list('id', flat=True))
    approved_subs = list(
        VendorSubscription.objects.filter(
            vendor_id__in=vendor_ids, status='APPROVED'
        ).select_related('vendor')
    )
    _sync_commission_records(agent, approved_subs)

    # Build queryset of commissions to pay
    pending_qs = AgentCommission.objects.filter(agent=agent, is_paid=False)
    if vendor_ids_filter:
        pending_qs = pending_qs.filter(vendor_id__in=vendor_ids_filter)

    if not pending_qs.exists():
        return Response(
            {'message': 'No pending commissions found for this agent.', 'total_paid': 0},
            status=status.HTTP_200_OK,
        )

    paid_at = timezone.now()
    total_paid = int(sum(c.amount for c in pending_qs))
    count = pending_qs.count()

    pending_qs.update(is_paid=True, paid_at=paid_at)

    return Response({
        'message': (
            f'Successfully paid out {count} commission(s) totalling '
            f'{total_paid:,} RWF to {agent.username}.'
        ),
        'agent_id': agent.id,
        'agent_username': agent.username,
        'commissions_paid': count,
        'total_paid': total_paid,
        'paid_at': paid_at.isoformat(),
    }, status=status.HTTP_200_OK)


# ─────────────────────────────────────────────────────────────────────────────
# GET /api/admin/agents/<agent_id>/vendors/
# ─────────────────────────────────────────────────────────────────────────────

@api_view(['GET'])
@permission_classes([IsAdminRole])
def admin_agent_vendors(request, agent_id):
    """
    GET /api/admin/agents/<agent_id>/vendors/

    Returns the list of shops onboarded by this agent.

    Optional query param:
      ?subscription_status=active|pending|expired
        active  — has APPROVED subscription whose end_date >= today
        expired — has APPROVED subscription whose end_date < today
        pending — has no APPROVED subscription (most recent is PENDING/REJECTED
                  or no subscription at all)
    """
    try:
        agent = User.objects.get(id=agent_id, role__iexact='AGENT')
    except User.DoesNotExist:
        return Response({'error': f'Agent {agent_id} not found.'}, status=status.HTTP_404_NOT_FOUND)

    status_filter = request.query_params.get('subscription_status', '').lower()
    today = timezone.now().date()

    vendors = VendorProfile.objects.filter(
        onboarded_by=agent
    ).select_related('user', 'category')

    vendor_ids = list(vendors.values_list('id', flat=True))
    approved_subs = list(
        VendorSubscription.objects.filter(
            vendor_id__in=vendor_ids, status='APPROVED'
        ).select_related('vendor')
    )
    commission_by_sub = _sync_commission_records(agent, approved_subs)
    sub_by_vendor = {s.vendor_id: s for s in approved_subs}

    rows = []
    for profile in vendors:
        sub = sub_by_vendor.get(profile.id)
        if sub:
            is_expired = _sub_is_expired(sub)
            computed_status = 'expired' if is_expired else 'active'
            plan_name = PLAN_LABELS.get(sub.package, sub.package)
            record = commission_by_sub.get(sub.id)
            commission = int(record.amount) if record else _commission_for_sub(sub)
            commission_paid = record.is_paid if record else False
            paid_at = record.paid_at if record else None
            end_date = sub.end_date
        else:
            computed_status = 'pending'
            plan_name = None
            commission = 0
            commission_paid = False
            paid_at = None
            end_date = None

        # Apply filter
        if status_filter and computed_status != status_filter:
            continue

        rows.append({
            'id': profile.id,
            'shop_name': profile.shop_name,
            'handle': profile.handle,
            'email': profile.user.email,
            'phone_number': profile.phone_number,
            'subscription_status': computed_status,
            'plan_name': plan_name,
            'subscription_expiry': end_date,
            'commission': commission,
            'commission_paid': commission_paid,
            'paid_at': paid_at,
        })

    return Response({'agent_id': agent_id, 'count': len(rows), 'vendors': rows})


# ─────────────────────────────────────────────────────────────────────────────
# GET /api/admin/agents/<agent_id>/territories/
# ─────────────────────────────────────────────────────────────────────────────

@api_view(['GET'])
@permission_classes([IsAdminRole])
def admin_agent_territories(request, agent_id):
    """
    GET /api/admin/agents/<agent_id>/territories/

    Full territory claim history for an agent, newest first.
    Optional query param: ?date=YYYY-MM-DD to filter to a specific day.
    """
    try:
        agent = User.objects.get(id=agent_id, role__iexact='AGENT')
    except User.DoesNotExist:
        return Response({'error': f'Agent {agent_id} not found.'}, status=status.HTTP_404_NOT_FOUND)

    qs = AgentTerritory.objects.filter(agent=agent).order_by('-date', '-created_at')

    date_filter = request.query_params.get('date')
    if date_filter:
        qs = qs.filter(date=date_filter)

    rows = [
        {
            'id': t.id,
            'location_name': t.location_name,
            'notes': t.notes,
            'date': t.date.isoformat(),
            'claimed_at': t.created_at.isoformat(),
        }
        for t in qs
    ]

    return Response({'agent_id': agent_id, 'count': len(rows), 'territories': rows})


# ─────────────────────────────────────────────────────────────────────────────
# GET /api/admin/agents/<agent_id>/payouts/
# ─────────────────────────────────────────────────────────────────────────────

@api_view(['GET'])
@permission_classes([IsAdminRole])
def admin_agent_payouts(request, agent_id):
    """
    GET /api/admin/agents/<agent_id>/payouts/

    Payout ledger for an agent — every AgentCommission record ordered by
    paid_at descending (most recent first).  Includes both paid and unpaid
    rows so the frontend can show a full commission history.

    Optional query param: ?paid=true|false to filter by payment state.
    """
    try:
        agent = User.objects.get(id=agent_id, role__iexact='AGENT')
    except User.DoesNotExist:
        return Response({'error': f'Agent {agent_id} not found.'}, status=status.HTTP_404_NOT_FOUND)

    qs = AgentCommission.objects.filter(
        agent=agent
    ).select_related('vendor', 'subscription').order_by('-paid_at', '-created_at')

    paid_filter = request.query_params.get('paid', '').lower()
    if paid_filter == 'true':
        qs = qs.filter(is_paid=True)
    elif paid_filter == 'false':
        qs = qs.filter(is_paid=False)

    rows = []
    for record in qs:
        sub = record.subscription
        rows.append({
            'id': record.id,
            'vendor_id': record.vendor_id,
            'vendor_name': record.vendor.shop_name if record.vendor else None,
            'subscription_id': record.subscription_id,
            'plan_name': PLAN_LABELS.get(sub.package, sub.package) if sub else None,
            'subscription_amount': float(sub.amount) if sub else None,
            'commission_amount': int(record.amount),
            'is_paid': record.is_paid,
            'paid_at': record.paid_at.isoformat() if record.paid_at else None,
            'earned_at': record.created_at.isoformat(),
        })

    total_earned = sum(r['commission_amount'] for r in rows)
    total_paid = sum(r['commission_amount'] for r in rows if r['is_paid'])
    total_pending = sum(r['commission_amount'] for r in rows if not r['is_paid'])

    return Response({
        'agent_id': agent_id,
        'summary': {
            'total_earned': total_earned,
            'total_paid': total_paid,
            'total_pending': total_pending,
        },
        'count': len(rows),
        'payouts': rows,
    })


# ---------------------------------------------------------------------------
# Vendor free-trial grant
# ---------------------------------------------------------------------------

@api_view(['GET'])
@permission_classes([IsFinanceOrAdmin])
def admin_vendor_list(request):
    """
    GET /api/admin/vendors/

    Returns vendors with optional ?status= filter:
      - inactive : no active subscription
      - active   : has a live approved subscription or trial
      - (omitted): all vendors

    When the caller is a staff/admin user the ?status= filter is ignored and
    results are ordered by -created_at (newest first) so the full pipeline
    is always visible regardless of approval state.

    Used by the frontend to populate the trial-grant dropdown and admin table.
    """
    from datetime import timedelta

    today = timezone.now().date()
    grace_cutoff = timezone.now() - timedelta(hours=24)

    is_admin_caller = request.user.is_staff or getattr(request.user, 'role', '') == 'ADMIN'

    if is_admin_caller:
        qs = VendorProfile.objects.select_related('user').prefetch_related('subscriptions').order_by('-created_at')
        status_filter = ''  # admins always see everything
    else:
        qs = VendorProfile.objects.select_related('user').prefetch_related('subscriptions').order_by('shop_name')
        status_filter = request.query_params.get('status', '').lower()

    def billing_status(vendor):
        on_auto_trial = (
            not vendor.is_approved
            and vendor.created_at
            and vendor.created_at >= grace_cutoff
        )
        if on_auto_trial:
            return 'Trial'
        if vendor.is_approved and vendor.subscription_expiry and vendor.subscription_expiry >= today:
            latest_active = vendor.subscriptions.filter(
                status='APPROVED', is_active=True
            ).order_by('-created_at').first()
            if latest_active and latest_active.package == 'FREE_TRIAL':
                return 'Trial'
            return 'Premium'
        return 'Expired'

    rows = []
    for vendor in qs:
        b_status = billing_status(vendor)
        is_active = b_status in ('Premium', 'Trial')

        if status_filter == 'active' and not is_active:
            continue
        if status_filter == 'inactive' and is_active:
            continue

        rows.append({
            'id': vendor.id,
            'user_id': vendor.user_id,
            'shop_name': vendor.shop_name,
            'email': vendor.user.email,
            'phone_number': vendor.phone_number,
            'is_approved': vendor.is_approved,
            'approval_status': 'Approved' if vendor.is_approved else 'Pending',
            'billing_status': b_status,
            'subscription_expiry': vendor.subscription_expiry,
            'created_at': vendor.created_at,
            'logo_url': safe_image_url(vendor.profile_image, request, created_at=vendor.created_at),
            'cover_image_url': safe_image_url(vendor.cover_image, request, created_at=vendor.created_at),
        })

    return Response({'vendors': rows, 'count': len(rows)})


@api_view(['POST'])
@permission_classes([IsFinanceOrAdmin])
def admin_grant_trial(request):
    """
    POST /api/admin/subscriptions/grant-trial/

    Payload: { "vendor_id": <int>, "days": 14 }

    Creates a FREE_TRIAL VendorSubscription (amount=0, status=APPROVED)
    and updates the vendor's subscription_expiry / is_approved accordingly.
    Always returns a JSON response — never a bare 500 — so CORS headers
    are preserved even on errors.
    """
    from datetime import timedelta
    from django.db import transaction
    from django.utils import timezone as tz

    try:
        vendor_id = request.data.get('vendor_id')
        if not vendor_id:
            return Response({'error': 'vendor_id is required.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            days = int(request.data.get('days', 14))
        except (TypeError, ValueError):
            return Response({'error': 'days must be a positive integer.'}, status=status.HTTP_400_BAD_REQUEST)
        if days < 1:
            return Response({'error': 'days must be a positive integer.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            vendor = VendorProfile.objects.select_related('user').get(pk=vendor_id)
        except VendorProfile.DoesNotExist:
            return Response({'error': f'Vendor with id {vendor_id} not found.'}, status=status.HTTP_404_NOT_FOUND)

        today = tz.now().date()

        # Extend from existing future expiry so the vendor doesn't lose remaining time
        existing_expiry = vendor.subscription_expiry
        base_date = existing_expiry if (existing_expiry and existing_expiry > today) else today
        new_expiry = base_date + timedelta(days=days)

        with transaction.atomic():
            sub = VendorSubscription.objects.create(
                vendor=vendor,
                package='FREE_TRIAL',
                amount=0,
                status='APPROVED',
                is_active=True,
                start_date=today,
                end_date=new_expiry,
                approved_by=request.user,
                approved_at=tz.now(),
            )
            vendor.is_approved = True
            vendor.subscription_expiry = new_expiry
            vendor.save(update_fields=['is_approved', 'subscription_expiry'])

        return Response({
            'message': f'Free trial of {days} day(s) granted to {vendor.shop_name}.',
            'subscription': {
                'id': sub.id,
                'vendor_id': vendor.id,
                'vendor_name': vendor.shop_name,
                'package': sub.package,
                'amount': str(sub.amount),
                'status': sub.status,
                'start_date': str(sub.start_date),
                'end_date': str(sub.end_date),
                'approved_by': request.user.username,
                'approved_at': sub.approved_at.isoformat(),
            },
        }, status=status.HTTP_200_OK)

    except Exception as exc:
        return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
