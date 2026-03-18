"""
Admin-only views for managing Field Agents.

All endpoints require the ADMIN role (or Django superuser).
Routes are mounted under /api/admin/agents/ in config/urls.py.
"""
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from users.models import VendorProfile, VendorSubscription
from users.permissions import IsAdminRole
from .models import AgentTerritory, AgentCommission

User = get_user_model()

# Commission schedule: subscription amount (RWF) → agent commission (RWF)
COMMISSION_MAP = {
    3000:  1000,
    5000:  1500,
    10000: 2000,
}

PLAN_LABELS = {
    'BASIC':    'VIP Basic – 3,000 RWF/month',
    'STANDARD': 'VIP Standard – 5,000 RWF/month',
    'PREMIUM':  'VIP Premium – 10,000 RWF/month',
}


def _commission_for_sub(sub):
    """Return the RWF commission amount for a VendorSubscription instance."""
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
    Ensure an AgentCommission record exists for every APPROVED subscription
    belonging to vendors onboarded by this agent.  Records are created with
    is_paid=False so they can be paid out later.

    Returns the queryset of all AgentCommission records for this agent.
    """
    for sub in approved_subs:
        commission_amount = _commission_for_sub(sub)
        AgentCommission.objects.get_or_create(
            agent=agent,
            subscription=sub,
            defaults={
                'vendor': sub.vendor,
                'amount': commission_amount,
                'is_paid': False,
            },
        )
    return AgentCommission.objects.filter(agent=agent)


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
      total_vendors_onboarded  – vendors where onboarded_by = agent
      pending_commission       – RWF sum of unpaid (is_paid=False) commissions
      total_earned             – RWF sum of paid (is_paid=True) commissions
      last_active_territory    – most recent location claim (or null)
      last_active_date         – date of that claim

    Top-level summary:
      total_agents             – number of agents on the platform
      total_pending_payouts    – RWF sum of all unpaid commissions across agents
      total_agent_vendors      – total vendors onboarded by any agent
    """
    agents = User.objects.filter(role='AGENT').order_by('-date_joined')

    agent_rows = []
    total_pending_payouts = 0
    total_agent_vendors = 0

    for agent in agents:
        # Vendors onboarded by this agent
        vendors = VendorProfile.objects.filter(onboarded_by=agent)
        vendor_count = vendors.count()
        total_agent_vendors += vendor_count

        # Latest APPROVED subscriptions for each onboarded vendor
        vendor_ids = vendors.values_list('id', flat=True)
        approved_subs = VendorSubscription.objects.filter(
            vendor_id__in=vendor_ids, status='APPROVED'
        ).select_related('vendor')

        # Sync commission records so every approved sub has a row
        all_commissions = _sync_commission_records(agent, approved_subs)

        pending_commission = sum(
            int(c.amount) for c in all_commissions if not c.is_paid
        )
        total_earned = sum(
            int(c.amount) for c in all_commissions if c.is_paid
        )
        total_pending_payouts += pending_commission

        # Last territory claim by this agent
        last_territory = (
            AgentTerritory.objects.filter(agent=agent)
            .order_by('-date', '-created_at')
            .first()
        )

        agent_rows.append({
            'id': agent.id,
            'username': agent.username,
            'email': agent.email,
            'phone_number': getattr(agent, 'phone_number', None),
            'date_joined': agent.date_joined,
            'total_vendors_onboarded': vendor_count,
            'pending_commission': pending_commission,
            'total_earned': total_earned,
            'last_active_territory': last_territory.location_name if last_territory else None,
            'last_active_date': last_territory.date.isoformat() if last_territory else None,
        })

    return Response({
        'total_agents': len(agent_rows),
        'total_pending_payouts': total_pending_payouts,
        'total_agent_vendors': total_agent_vendors,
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

    Returns detailed commission breakdown for a single agent, including every
    onboarded vendor with their plan, commission amount, and payout status.
    """
    try:
        agent = User.objects.get(id=agent_id, role='AGENT')
    except User.DoesNotExist:
        return Response(
            {'error': f'Agent with id {agent_id} not found.'},
            status=status.HTTP_404_NOT_FOUND,
        )

    vendors = VendorProfile.objects.filter(
        onboarded_by=agent
    ).select_related('user', 'category')

    vendor_ids = vendors.values_list('id', flat=True)
    approved_subs = VendorSubscription.objects.filter(
        vendor_id__in=vendor_ids, status='APPROVED'
    ).select_related('vendor')

    all_commissions = _sync_commission_records(agent, approved_subs)
    commission_map = {c.subscription_id: c for c in all_commissions}
    sub_by_vendor = {s.vendor_id: s for s in approved_subs}

    vendor_rows = []
    for profile in vendors:
        sub = sub_by_vendor.get(profile.id)
        if sub:
            commission_record = commission_map.get(sub.id)
            commission_amount = int(commission_record.amount) if commission_record else _commission_for_sub(sub)
            is_paid = commission_record.is_paid if commission_record else False
            paid_at = commission_record.paid_at if commission_record else None
            is_expired = _sub_is_expired(sub)
            sub_status = 'Expired' if is_expired else 'Active'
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
    earned = sum(v['commission'] for v in vendor_rows if v['commission_paid'])

    return Response({
        'id': agent.id,
        'username': agent.username,
        'email': agent.email,
        'phone_number': getattr(agent, 'phone_number', None),
        'total_vendors_onboarded': len(vendor_rows),
        'pending_commission': pending,
        'total_earned': earned,
        'total_commission': pending + earned,
        'commission_schedule': {'3000': 1000, '5000': 1500, '10000': 2000},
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

    Marks all of this agent's pending commissions as paid (is_paid=True).
    Call this after the admin has sent the MoMo transfer to the agent.

    Optional body field:
      vendor_ids  – list of VendorProfile IDs to pay selectively.
                    If omitted, ALL pending commissions for the agent are paid.

    Returns:
      agents_paid     – number of commission records marked paid
      total_paid      – RWF total transferred in this payout
      paid_at         – timestamp of the payout
    """
    try:
        agent = User.objects.get(id=agent_id, role='AGENT')
    except User.DoesNotExist:
        return Response(
            {'error': f'Agent with id {agent_id} not found.'},
            status=status.HTTP_404_NOT_FOUND,
        )

    vendor_ids_filter = request.data.get('vendor_ids')  # optional list

    # Ensure commission records exist for all approved subs
    vendors = VendorProfile.objects.filter(onboarded_by=agent)
    vendor_ids = vendors.values_list('id', flat=True)
    approved_subs = VendorSubscription.objects.filter(
        vendor_id__in=vendor_ids, status='APPROVED'
    ).select_related('vendor')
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
    total_paid = sum(int(c.amount) for c in pending_qs)
    count = pending_qs.count()

    pending_qs.update(is_paid=True, paid_at=paid_at)

    return Response({
        'message': f'Successfully paid out {count} commission(s) totalling {total_paid:,} RWF to {agent.username}.',
        'agent_id': agent.id,
        'agent_username': agent.username,
        'commissions_paid': count,
        'total_paid': total_paid,
        'paid_at': paid_at.isoformat(),
    }, status=status.HTTP_200_OK)
