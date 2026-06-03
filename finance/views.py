from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
import os

from django.db.models import Count, Sum
from rest_framework import filters, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from products.pagination import AdminPagination
from users.models import VendorSubscription
from users.permissions import IsAdminRole

from .models import BusinessExpense
from .serializers import BusinessExpenseSerializer


# Exchange rate used to normalise USD spend into RWF for headline metrics.
# Editable in production without a deploy by setting USD_TO_RWF_RATE on the
# Railway service; falls back to 1300 (≈ June 2026 BNR mid-market rate)
# when the env var is missing or unparseable.
def _usd_to_rwf_rate():
    raw = os.environ.get('USD_TO_RWF_RATE', '').strip()
    try:
        rate = Decimal(raw) if raw else Decimal('1300')
    except Exception:
        rate = Decimal('1300')
    return rate if rate > 0 else Decimal('1300')


def _to_rwf(amount, currency, rate):
    """Convert a (Decimal amount, currency) pair into RWF using `rate`."""
    if amount is None:
        return Decimal('0')
    if currency == 'USD':
        return Decimal(amount) * rate
    return Decimal(amount)


def _parse_date(raw):
    """Return a `date` parsed from YYYY-MM-DD, or None on bad input."""
    if not raw:
        return None
    try:
        return datetime.strptime(raw, '%Y-%m-%d').date()
    except (ValueError, TypeError):
        return None


def _previous_period_bounds(start, end):
    """For a [start, end] window of N days, return the equally-sized window
    immediately preceding it. Used to compute the period-over-period
    comparison chip. Returns (prev_start, prev_end) inclusive on both ends.
    """
    span_days = (end - start).days
    prev_end = start - timedelta(days=1)
    prev_start = prev_end - timedelta(days=span_days)
    return prev_start, prev_end


class BusinessExpenseViewSet(viewsets.ModelViewSet):
    """
    Admin-only CRUD over the OpEx ledger, plus a monthly_summary action
    that feeds the KPI header on the Finance dashboard.
    """
    queryset = BusinessExpense.objects.select_related('created_by')
    serializer_class = BusinessExpenseSerializer
    permission_classes = (IsAuthenticated, IsAdminRole)
    pagination_class = AdminPagination
    parser_classes = (MultiPartParser, FormParser, JSONParser)
    filter_backends = (filters.OrderingFilter, filters.SearchFilter)
    ordering_fields = ('date_incurred', 'amount', 'category', 'created_at')
    ordering = ('-date_incurred', '-created_at')
    search_fields = ('title', 'notes')

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)

    @action(detail=False, methods=('get',), url_path='monthly-summary')
    def monthly_summary(self, request):
        """
        Financial overview for an optional date window.

        Query params (all optional, both must be valid YYYY-MM-DD or the
        bound is ignored):
          ?start=YYYY-MM-DD&end=YYYY-MM-DD

        When BOTH bounds are missing the response covers ALL TIME — every
        expense in the ledger and every approved subscription ever. That's
        the sensible default because a brand-new admin landing on the
        page wants to know the cumulative state, not "what changed
        today." Date filters are the override, not the baseline.

        When a window is provided AND it's exactly the current calendar
        month, the response includes a period-over-period comparison
        (mom_change_pct) against the immediately preceding equal-length
        window. For "all time" or arbitrary ranges, the comparison field
        is null since "previous all-time" is meaningless.

        Amounts in different currencies are normalised into RWF using the
        USD_TO_RWF_RATE env var (default 1300) so a single headline
        number is meaningful. The per-currency breakdown is retained so
        the admin can see exactly what was spent in which currency.
        """
        today = date.today()
        rate = _usd_to_rwf_rate()

        # --- Resolve the requested window ---
        raw_start = request.query_params.get('start')
        raw_end = request.query_params.get('end')
        start = _parse_date(raw_start)
        end = _parse_date(raw_end)

        # Period label drives the UI's KPI subtitle ("This month",
        # "Custom range", "All time", etc.) without the frontend having
        # to re-derive it.
        if start and end:
            period_label = 'Custom range'
            # Detect "current calendar month" so the MoM chip stays
            # meaningful for the most common preset.
            if start == today.replace(day=1) and end == today:
                period_label = 'This month'
        elif start and not end:
            end = today
            period_label = 'From start date'
        elif end and not start:
            start = end.replace(day=1)
            period_label = 'Up to end date'
        else:
            start = None
            end = None
            period_label = 'All time'

        # --- Build expense queryset, applying the optional window ---
        expense_qs = BusinessExpense.objects.all()
        if start:
            expense_qs = expense_qs.filter(date_incurred__gte=start)
        if end:
            expense_qs = expense_qs.filter(date_incurred__lte=end)

        rows = list(
            expense_qs
            .values('currency', 'category')
            .annotate(total=Sum('amount'), count=Count('id'))
        )

        per_currency = defaultdict(lambda: {
            'total': Decimal('0'),
            'total_rwf': Decimal('0'),
            'count': 0,
            'by_category': {},
        })
        category_totals_rwf = defaultdict(lambda: {
            'total_rwf': Decimal('0'),
            'count': 0,
        })
        grand_total_rwf = Decimal('0')

        for row in rows:
            cur = row['currency']
            cat = row['category']
            raw_total = row['total'] or Decimal('0')
            rwf_total = _to_rwf(raw_total, cur, rate)

            bucket = per_currency[cur]
            bucket['total'] += raw_total
            bucket['total_rwf'] += rwf_total
            bucket['count'] += row['count']
            bucket['by_category'][cat] = {
                'total': str(raw_total),
                'total_rwf': str(rwf_total),
                'count': row['count'],
            }

            category_totals_rwf[cat]['total_rwf'] += rwf_total
            category_totals_rwf[cat]['count'] += row['count']
            grand_total_rwf += rwf_total

        # --- Period-over-period comparison (only when a window is set) ---
        mom_change_pct = None
        prev_total_rwf = Decimal('0')
        if start and end:
            prev_start, prev_end = _previous_period_bounds(start, end)
            for row in (
                BusinessExpense.objects
                .filter(date_incurred__gte=prev_start, date_incurred__lte=prev_end)
                .values('currency')
                .annotate(total=Sum('amount'))
            ):
                prev_total_rwf += _to_rwf(row['total'], row['currency'], rate)
            if prev_total_rwf > 0:
                mom_change_pct = round(
                    float(((grand_total_rwf - prev_total_rwf) / prev_total_rwf) * 100),
                    2,
                )

        # --- Category breakdown sorted heaviest first with share% ---
        by_category = []
        for cat, vals in sorted(
            category_totals_rwf.items(),
            key=lambda kv: kv[1]['total_rwf'],
            reverse=True,
        ):
            share = (
                float(vals['total_rwf'] / grand_total_rwf * 100)
                if grand_total_rwf > 0 else 0.0
            )
            by_category.append({
                'category': cat,
                'total_rwf': str(vals['total_rwf']),
                'share_pct': round(share, 2),
                'count': vals['count'],
            })
        top_category = by_category[0]['category'] if by_category else None

        # --- Currency breakdown for the transparency strip ---
        by_currency = []
        for cur, bucket in sorted(
            per_currency.items(),
            key=lambda kv: kv[1]['total_rwf'],
            reverse=True,
        ):
            by_currency.append({
                'currency': cur,
                'total': str(bucket['total']),
                'total_rwf': str(bucket['total_rwf']),
                'count': bucket['count'],
                'by_category': [
                    {'category': cat, **vals}
                    for cat, vals in sorted(
                        bucket['by_category'].items(),
                        key=lambda kv: Decimal(kv[1]['total_rwf']),
                        reverse=True,
                    )
                ],
            })

        # --- Subscription revenue for the same window ---
        revenue_qs = VendorSubscription.objects.filter(status='APPROVED')
        if start:
            revenue_qs = revenue_qs.filter(approved_at__date__gte=start)
        if end:
            revenue_qs = revenue_qs.filter(approved_at__date__lte=end)
        revenue_agg = revenue_qs.aggregate(total=Sum('amount'), count=Count('id'))
        revenue_total = revenue_agg['total'] or Decimal('0')
        revenue_count = revenue_agg['count'] or 0

        net_rwf = revenue_total - grand_total_rwf

        return Response({
            'period': {
                'start': start.isoformat() if start else None,
                'end': end.isoformat() if end else None,
                'label': period_label,
            },
            # Legacy compatibility — older frontend reads `month` and `as_of`.
            'month': start.isoformat()[:7] if start else None,
            'as_of': today.isoformat(),
            'usd_to_rwf_rate': str(rate),
            'expense': {
                'total_rwf': str(grand_total_rwf),
                'previous_period_total_rwf': str(prev_total_rwf),
                'mom_change_pct': mom_change_pct,
                'by_category': by_category,
                'top_category': top_category,
                'by_currency': by_currency,
            },
            'revenue': {
                'total_rwf': str(revenue_total),
                'count': revenue_count,
            },
            'net': {
                'rwf': str(net_rwf),
            },
            # Legacy alias retained for any older client still polling.
            'currencies': by_currency,
        })

