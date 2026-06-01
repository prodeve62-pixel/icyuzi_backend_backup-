from collections import defaultdict
from datetime import date
from decimal import Decimal

from django.db.models import Count, Sum
from rest_framework import filters, viewsets
from rest_framework.decorators import action
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from products.pagination import AdminPagination
from users.permissions import IsAdminRole

from .models import BusinessExpense
from .serializers import BusinessExpenseSerializer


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
        Aggregate the current month's spend. Split by (currency, category)
        because summing USD and RWF together would be meaningless. Each
        currency bucket reports its total, count, top category, and a
        sorted category breakdown. The frontend picks which currency to
        feature in the KPI header.
        """
        today = date.today()
        first_of_month = today.replace(day=1)

        rows = (
            BusinessExpense.objects
            .filter(date_incurred__gte=first_of_month, date_incurred__lte=today)
            .values('currency', 'category')
            .annotate(total=Sum('amount'), count=Count('id'))
        )

        buckets = defaultdict(lambda: {'total': Decimal('0.00'), 'count': 0, 'by_category': {}})
        for row in rows:
            bucket = buckets[row['currency']]
            cat_total = row['total'] or Decimal('0.00')
            bucket['total'] += cat_total
            bucket['count'] += row['count']
            bucket['by_category'][row['category']] = {
                'total': str(cat_total),
                'count': row['count'],
            }

        currencies = []
        for currency, bucket in buckets.items():
            top = max(
                bucket['by_category'].items(),
                key=lambda kv: Decimal(kv[1]['total']),
                default=(None, None),
            )[0]
            currencies.append({
                'currency': currency,
                'total': str(bucket['total']),
                'count': bucket['count'],
                'top_category': top,
                'by_category': [
                    {'category': cat, **vals}
                    for cat, vals in sorted(
                        bucket['by_category'].items(),
                        key=lambda kv: Decimal(kv[1]['total']),
                        reverse=True,
                    )
                ],
            })

        # Heaviest-spending currency first so the frontend can default
        # the KPI cards to it without an extra round trip.
        currencies.sort(key=lambda c: Decimal(c['total']), reverse=True)

        return Response({
            'month': first_of_month.isoformat()[:7],   # YYYY-MM
            'as_of': today.isoformat(),
            'currencies': currencies,
        })
