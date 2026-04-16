from rest_framework import status as http_status
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated, AllowAny, IsAdminUser
from django.utils import timezone
from django.db import transaction
from django.db.models import Sum

from .models import ShareSystemConfig, ShareTransaction, SharePortfolio
from .serializers import BuySharesSerializer, ShareTransactionSerializer, AdminSharePortfolioSerializer
from users.models import VendorSubscription


# ─────────────────────────────────────────────────────────────────────────────
# Internal helper
# ─────────────────────────────────────────────────────────────────────────────

def _compute_current_price():
    """
    Returns (price, active_sub_count, config).
    Live formula: base_price + (active_subscriptions × subscription_multiplier)
    An "active" subscription is APPROVED with end_date >= today.
    """
    config = ShareSystemConfig.get()
    today = timezone.now().date()
    active_subs = VendorSubscription.objects.filter(
        status='APPROVED',
        end_date__isnull=False,
        end_date__gte=today,
    ).count()
    price = config.base_price + (active_subs * config.subscription_multiplier)
    return price, active_subs, config


# ─────────────────────────────────────────────────────────────────────────────
# GET /api/shares/current-price/
# ─────────────────────────────────────────────────────────────────────────────

class CurrentPriceView(APIView):
    """
    Public endpoint — no authentication required.
    Returns the live share price and price history for charting.
    """
    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        price, active_subs, config = _compute_current_price()

        # Build price history from approved transactions (snapshot price at each purchase).
        # These give real historical data points the frontend can chart.
        history_rows = (
            ShareTransaction.objects
            .filter(status=ShareTransaction.STATUS_APPROVED)
            .order_by('created_at')
            .values('created_at', 'price_per_share_at_time')
        )
        # Deduplicate consecutive identical prices to keep the chart clean
        price_history = []
        seen_prices = set()
        for row in history_rows:
            point = {
                'date': row['created_at'].date().isoformat(),
                'price': float(row['price_per_share_at_time']),
            }
            key = (point['date'], point['price'])
            if key not in seen_prices:
                price_history.append(point)
                seen_prices.add(key)

        # Always include today's live price as the final (rightmost) point
        today_point = {'date': timezone.now().date().isoformat(), 'price': float(price)}
        if not price_history or price_history[-1] != today_point:
            price_history.append(today_point)

        return Response({
            'current_price': float(price),
            'base_price': float(config.base_price),
            'subscription_multiplier': float(config.subscription_multiplier),
            'active_subscriptions': active_subs,
            'minimum_shares': 10,
            'price_history': price_history,
        })


# ─────────────────────────────────────────────────────────────────────────────
# POST /api/shares/buy/
# ─────────────────────────────────────────────────────────────────────────────

class BuySharesView(APIView):
    """
    Authenticated users submit a share purchase request.
    Creates a PENDING transaction at the *current* live price.
    Admin approves → shares are credited via the admin action.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = BuySharesSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=http_status.HTTP_400_BAD_REQUEST)

        shares_amount = serializer.validated_data['shares_amount']
        payment_reference = serializer.validated_data.get('payment_reference', '')

        price, _, _ = _compute_current_price()
        total_cost = price * shares_amount

        tx = ShareTransaction.objects.create(
            user=request.user,
            shares_amount=shares_amount,
            price_per_share_at_time=price,
            total_cost=total_cost,
            payment_reference=payment_reference,
        )

        return Response(
            ShareTransactionSerializer(tx).data,
            status=http_status.HTTP_201_CREATED,
        )


# ─────────────────────────────────────────────────────────────────────────────
# GET /api/shares/portfolio/
# ─────────────────────────────────────────────────────────────────────────────

class PortfolioView(APIView):
    """
    Returns the authenticated user's equity position including live ROI.
    ROI = (current_price × total_shares) − total_invested
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        portfolio, _ = SharePortfolio.objects.get_or_create(user=request.user)
        price, _, _ = _compute_current_price()

        current_value = price * portfolio.total_shares
        roi = current_value - portfolio.total_invested
        roi_percent = (
            float(roi / portfolio.total_invested * 100)
            if portfolio.total_invested
            else 0.0
        )

        transactions = (
            ShareTransaction.objects
            .filter(user=request.user)
            .order_by('-created_at')
        )

        return Response({
            'total_shares': portfolio.total_shares,
            'total_invested': float(portfolio.total_invested),
            'current_price': float(price),
            'current_value': float(current_value),
            'roi': float(roi),
            'roi_percent': round(roi_percent, 2),
            'transactions': ShareTransactionSerializer(transactions, many=True).data,
        })


# ─────────────────────────────────────────────────────────────────────────────
# ShareViewSet — /api/shares/price/, /api/shares/price-history/,
#                /api/shares/my-transactions/
# ─────────────────────────────────────────────────────────────────────────────

class ShareViewSet(viewsets.GenericViewSet):
    """
    Router-registered viewset that exposes the three URL paths the frontend
    expects.  Uses GenericViewSet (no list/detail) so only the custom
    @actions are registered — no conflict with the existing APIView paths.
    """
    serializer_class = ShareTransactionSerializer

    # ── GET /api/shares/price/ ──────────────────────────────────────────────

    @action(detail=False, methods=['get'], url_path='price',
            authentication_classes=[], permission_classes=[AllowAny])
    def price(self, request):
        """Current live share price."""
        price, active_subs, config = _compute_current_price()
        return Response({
            'current_price': float(price),
            'base_price': float(config.base_price),
            'subscription_multiplier': float(config.subscription_multiplier),
            'active_subscriptions': active_subs,
            'minimum_shares': 10,
        })

    # ── GET /api/shares/price-history/ ─────────────────────────────────────

    @action(detail=False, methods=['get'], url_path='price-history',
            authentication_classes=[], permission_classes=[AllowAny])
    def price_history(self, request):
        """
        Returns historical price points from approved transactions for charting.
        Falls back to the last 5 days at the current price when no transaction
        history exists yet, so the frontend chart always has data to render.
        """
        from datetime import timedelta

        price, _, _ = _compute_current_price()

        rows = (
            ShareTransaction.objects
            .filter(status=ShareTransaction.STATUS_APPROVED)
            .order_by('created_at')
            .values('created_at', 'price_per_share_at_time')
        )

        seen = set()
        history = []
        for row in rows:
            point = {
                'date': row['created_at'].date().isoformat(),
                'price': float(row['price_per_share_at_time']),
            }
            key = (point['date'], point['price'])
            if key not in seen:
                history.append(point)
                seen.add(key)

        # If no real data yet, generate last-5-days mock so the chart renders
        if not history:
            today = timezone.now().date()
            history = [
                {
                    'date': (today - timedelta(days=4 - i)).isoformat(),
                    'price': float(price),
                }
                for i in range(5)
            ]

        # Ensure the current live price is always the rightmost point
        today_point = {'date': timezone.now().date().isoformat(), 'price': float(price)}
        if history[-1] != today_point:
            history.append(today_point)

        return Response({'price_history': history})

    # ── GET /api/shares/my-transactions/ ───────────────────────────────────

    @action(detail=False, methods=['get'], url_path='my-transactions',
            permission_classes=[IsAuthenticated])
    def my_transactions(self, request):
        """All share purchase requests made by the authenticated user."""
        qs = (
            ShareTransaction.objects
            .filter(user=request.user)
            .order_by('-created_at')
        )
        serializer = ShareTransactionSerializer(qs, many=True)
        return Response(serializer.data)


# ─────────────────────────────────────────────────────────────────────────────
# Admin ViewSet — /api/admin/shares/
# ─────────────────────────────────────────────────────────────────────────────

class AdminShareViewSet(viewsets.ReadOnlyModelViewSet):
    """
    Admin-only viewset for share transactions.

    List:     GET  /api/admin/shares/
    Detail:   GET  /api/admin/shares/<pk>/
    Metrics:  GET  /api/admin/shares/metrics/
    Approve:  POST /api/admin/shares/<pk>/approve/
    Reject:   POST /api/admin/shares/<pk>/reject/   body: {"reason": "..."}

    Filtering:
      ?status=PENDING|APPROVED|REJECTED
      ?user_id=<pk>
    """
    serializer_class = ShareTransactionSerializer
    permission_classes = [IsAdminUser]

    def get_queryset(self):
        qs = ShareTransaction.objects.select_related(
            'user', 'approved_by'
        ).order_by('-created_at')

        status_param = self.request.query_params.get('status')
        if status_param:
            qs = qs.filter(status=status_param.upper())

        user_id = self.request.query_params.get('user_id')
        if user_id:
            qs = qs.filter(user_id=user_id)

        return qs

    @action(detail=False, methods=['get'], url_path='metrics')
    def metrics(self, request):
        """GET /api/admin/shares/metrics/"""
        approved = ShareTransaction.objects.filter(status=ShareTransaction.STATUS_APPROVED)

        total_shares = approved.aggregate(
            total=Sum('shares_amount')
        )['total'] or 0

        capital_raised = approved.aggregate(
            total=Sum('total_cost')
        )['total'] or 0

        _, active_subs, config = _compute_current_price()

        pending_count = ShareTransaction.objects.filter(
            status=ShareTransaction.STATUS_PENDING
        ).count()

        return Response({
            'total_shares_issued': total_shares,
            'capital_raised': float(capital_raised),
            'active_subscriptions': active_subs,
            'current_price': float(
                config.base_price + (active_subs * config.subscription_multiplier)
            ),
            'pending_transactions': pending_count,
        })

    @action(detail=False, methods=['get'], url_path='active-portfolios')
    def active_portfolios(self, request):
        """
        GET /api/admin/shares/active-portfolios/
        Returns all shareholders with at least one share, ordered by holding size.
        Includes current_price so the frontend can compute live equity value.
        """
        portfolios = (
            SharePortfolio.objects
            .filter(total_shares__gt=0)
            .select_related('user')
            .order_by('-total_shares')
        )
        price, _, _ = _compute_current_price()
        return Response({
            'current_price': float(price),
            'portfolios': AdminSharePortfolioSerializer(portfolios, many=True).data,
        })

    @action(detail=True, methods=['post'], url_path='approve')
    def approve(self, request, pk=None):
        """
        POST /api/admin/shares/<pk>/approve/
        Atomically marks the transaction APPROVED and credits shares to the portfolio.
        Returns 409 if the transaction is not PENDING.
        """
        tx = self.get_object()

        if tx.status != ShareTransaction.STATUS_PENDING:
            return Response(
                {'detail': f'Transaction is already {tx.status}.'},
                status=http_status.HTTP_409_CONFLICT,
            )

        with transaction.atomic():
            tx.status = ShareTransaction.STATUS_APPROVED
            tx.approved_by = request.user
            tx.approved_at = timezone.now()
            tx.save(update_fields=['status', 'approved_by', 'approved_at', 'updated_at'])

            portfolio, _ = SharePortfolio.objects.get_or_create(user=tx.user)
            portfolio.total_shares += tx.shares_amount
            portfolio.total_invested += tx.total_cost
            portfolio.save(update_fields=['total_shares', 'total_invested', 'updated_at'])

        return Response(ShareTransactionSerializer(tx).data)

    @action(detail=True, methods=['post'], url_path='reject')
    def reject(self, request, pk=None):
        """
        POST /api/admin/shares/<pk>/reject/
        Body: { "reason": "optional explanation" }
        Returns 409 if the transaction is not PENDING.
        """
        tx = self.get_object()

        if tx.status != ShareTransaction.STATUS_PENDING:
            return Response(
                {'detail': f'Transaction is already {tx.status}.'},
                status=http_status.HTTP_409_CONFLICT,
            )

        reason = request.data.get('reason', '')
        tx.status = ShareTransaction.STATUS_REJECTED
        tx.notes = reason
        tx.save(update_fields=['status', 'notes', 'updated_at'])

        return Response(ShareTransactionSerializer(tx).data)
