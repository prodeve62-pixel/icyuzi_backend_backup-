from collections import defaultdict
from datetime import date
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


def _month_range(today):
    """Return (start_of_month, today, start_of_prev_month, end_of_prev_month)."""
    start = today.replace(day=1)
    if start.month == 1:
        prev_start = start.replace(year=start.year - 1, month=12)
    else:
        prev_start = start.replace(month=start.month - 1)
    prev_end = start  # exclusive
    return start, today, prev_start, prev_end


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
        Current-month financial overview. Everything is normalised into RWF
        for headline numbers using the USD_TO_RWF_RATE env var (default
        1300 RWF/USD). The per-currency breakdown is retained for full
        transparency about what's been spent in which currency.

        Response shape:
        {
          "month": "2026-06",
          "as_of": "2026-06-02",
          "usd_to_rwf_rate": "1300",
          "expense": {
            "total_rwf": "245000.00",
            "previous_month_total_rwf": "180000.00",
            "mom_change_pct": 36.11,             // null if no prior month
            "by_category": [
              {"category": "Marketing", "total_rwf": "150000.00",
               "share_pct": 61.22, "count": 3},
              ...
            ],
            "top_category": "Marketing",
            "by_currency": [
              {"currency": "RWF", "total": "215000.00", "count": 7, ...},
              {"currency": "USD", "total": "23.08", "total_rwf": "30000.00", ...}
            ]
          },
          "revenue": {
            "total_rwf": "173000.00",            // approved subscriptions
            "count": 127                         // approved subscriptions
          },
          "net": {
            "rwf": "-72000.00"                   // revenue - expense
          }
        }
        """
        today = date.today()
        start, today_dt, prev_start, prev_end = _month_range(today)
        rate = _usd_to_rwf_rate()

        # --- Current-month expenses, grouped by (currency, category) ---
        rows = list(
            BusinessExpense.objects
            .filter(date_incurred__gte=start, date_incurred__lte=today_dt)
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

        # --- Previous month expense total (RWF, for MoM comparison) ---
        prev_total_rwf = Decimal('0')
        for row in (
            BusinessExpense.objects
            .filter(date_incurred__gte=prev_start, date_incurred__lt=prev_end)
            .values('currency')
            .annotate(total=Sum('amount'))
        ):
            prev_total_rwf += _to_rwf(row['total'], row['currency'], rate)

        mom_change_pct = None
        if prev_total_rwf > 0:
            mom_change_pct = float(
                ((grand_total_rwf - prev_total_rwf) / prev_total_rwf) * 100
            )
            mom_change_pct = round(mom_change_pct, 2)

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

        # --- Subscription revenue for the current month (RWF only) ---
        revenue_agg = (
            VendorSubscription.objects
            .filter(
                status='APPROVED',
                approved_at__date__gte=start,
                approved_at__date__lte=today_dt,
            )
            .aggregate(total=Sum('amount'), count=Count('id'))
        )
        revenue_total = revenue_agg['total'] or Decimal('0')
        revenue_count = revenue_agg['count'] or 0

        net_rwf = revenue_total - grand_total_rwf

        return Response({
            'month': start.isoformat()[:7],
            'as_of': today_dt.isoformat(),
            'usd_to_rwf_rate': str(rate),
            'expense': {
                'total_rwf': str(grand_total_rwf),
                'previous_month_total_rwf': str(prev_total_rwf),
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
            # Legacy field name kept for any older client still polling.
            # New frontend should read `expense.by_currency`.
            'currencies': by_currency,
        })
