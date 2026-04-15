from django.contrib import admin
from django.utils import timezone
from django.db import transaction

from .models import ShareSystemConfig, ShareTransaction, SharePortfolio


# ─────────────────────────────────────────────────────────────────────────────
# Admin actions
# ─────────────────────────────────────────────────────────────────────────────

@admin.action(description='✓ Approve selected transactions and credit shares to portfolios')
def approve_transactions(modeladmin, request, queryset):
    pending = queryset.filter(status=ShareTransaction.STATUS_PENDING)
    approved_count = 0

    for tx in pending:
        with transaction.atomic():
            # 1. Mark the transaction approved
            tx.status = ShareTransaction.STATUS_APPROVED
            tx.approved_by = request.user
            tx.approved_at = timezone.now()
            tx.save(update_fields=['status', 'approved_by', 'approved_at', 'updated_at'])

            # 2. Credit shares to the user's portfolio (create if first purchase)
            portfolio, _ = SharePortfolio.objects.get_or_create(user=tx.user)
            portfolio.total_shares += tx.shares_amount
            portfolio.total_invested += tx.total_cost
            portfolio.save(update_fields=['total_shares', 'total_invested', 'updated_at'])

            approved_count += 1

    modeladmin.message_user(
        request,
        f'{approved_count} transaction(s) approved — shares credited to portfolios.',
    )


@admin.action(description='✗ Reject selected transactions')
def reject_transactions(modeladmin, request, queryset):
    rejected_count = 0
    for tx in queryset.filter(status=ShareTransaction.STATUS_PENDING):
        tx.status = ShareTransaction.STATUS_REJECTED
        tx.save(update_fields=['status', 'updated_at'])
        rejected_count += 1

    modeladmin.message_user(request, f'{rejected_count} transaction(s) rejected.')


# ─────────────────────────────────────────────────────────────────────────────
# Admin registrations
# ─────────────────────────────────────────────────────────────────────────────

@admin.register(ShareSystemConfig)
class ShareSystemConfigAdmin(admin.ModelAdmin):
    list_display = ['base_price', 'subscription_multiplier', 'updated_at']
    # No delete button — singleton should never be removed
    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ShareTransaction)
class ShareTransactionAdmin(admin.ModelAdmin):
    list_display = [
        'user', 'shares_amount', 'price_per_share_at_time',
        'total_cost', 'payment_reference', 'status', 'created_at',
    ]
    list_filter = ['status', 'created_at']
    search_fields = ['user__username', 'user__email', 'payment_reference']
    readonly_fields = [
        'user', 'shares_amount', 'price_per_share_at_time', 'total_cost',
        'approved_by', 'approved_at', 'created_at', 'updated_at',
    ]
    actions = [approve_transactions, reject_transactions]

    def has_add_permission(self, request):
        # Transactions are created via the API only
        return False


@admin.register(SharePortfolio)
class SharePortfolioAdmin(admin.ModelAdmin):
    list_display = ['user', 'total_shares', 'total_invested', 'updated_at']
    search_fields = ['user__username', 'user__email']
    readonly_fields = ['user', 'total_shares', 'total_invested', 'updated_at']

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
