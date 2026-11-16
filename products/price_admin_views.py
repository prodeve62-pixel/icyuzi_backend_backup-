"""
Admin: preview and send price reminders by hand (the Broadcast page's
"Price reminders" panel). Same rules and sender as the daily job —
products/price_reminders.py.

    GET  /api/admin/price-reminders/        who is due now, and who is waiting out the 14-day gap
    POST /api/admin/price-reminders/send/   {"shop_ids"?: [...]} send now (background), 202

Sending claims each shop before emailing it, so pressing Send twice, or the
button racing the scheduled job, never emails a shop twice.
"""
import logging
import threading
from datetime import timedelta

from django.db import close_old_connections
from django.utils import timezone
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response

from products.price_freshness import aging_days
from products.price_reminders import due_shops, every_days, send_reminder, shops_with_stale_prices, stale_summary
from users.permissions import IsAdminRole

logger = logging.getLogger(__name__)
MAX_PREVIEW = 500


def _row(shop, now, due):
    total, oldest, _listed = stale_summary(shop, now)
    next_at = None
    if not due and shop.price_reminder_sent_at:
        next_at = shop.price_reminder_sent_at + timedelta(days=every_days())
    return {
        'id': shop.pk,
        'shop_name': shop.shop_name,
        'email': shop.user.email,
        'stale_count': total,
        'oldest_days': oldest,
        'last_reminded_at': shop.price_reminder_sent_at,
        'next_reminder_at': next_at,
    }


@api_view(['GET'])
@permission_classes([IsAdminRole])
def price_reminders_preview(request):
    now = timezone.now()
    due = list(due_shops(now)[:MAX_PREVIEW])
    due_ids = {s.pk for s in due}
    waiting = [s for s in shops_with_stale_prices(now)[:MAX_PREVIEW] if s.pk not in due_ids]
    return Response({
        'aging_days': aging_days(),
        'every_days': every_days(),
        'due': [_row(s, now, True) for s in due],
        'waiting': [_row(s, now, False) for s in waiting],
    })


def _send_all(shop_ids):
    close_old_connections()
    try:
        now = timezone.now()
        qs = due_shops(now)
        if shop_ids:
            qs = qs.filter(pk__in=shop_ids)
        counts = {'sent': 0, 'skipped': 0, 'failed': 0}
        for shop in qs.iterator():
            counts[send_reminder(shop, now)] += 1
        logger.info('admin price reminders: %s', counts)
    except Exception:
        logger.exception('admin price reminders failed')
    finally:
        close_old_connections()


@api_view(['POST'])
@permission_classes([IsAdminRole])
def price_reminders_send(request):
    raw = (request.data or {}).get('shop_ids') if isinstance(request.data, dict) else None
    shop_ids = None
    if raw is not None:
        if not isinstance(raw, list):
            return Response({'error': 'shop_ids must be a list.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            shop_ids = [int(x) for x in raw]
        except (TypeError, ValueError):
            return Response({'error': 'shop_ids must be numbers.'}, status=status.HTTP_400_BAD_REQUEST)
        if not shop_ids:
            return Response({'error': 'Pick at least one shop.'}, status=status.HTTP_400_BAD_REQUEST)

    now = timezone.now()
    qs = due_shops(now)
    if shop_ids:
        qs = qs.filter(pk__in=shop_ids)
    queued = qs.count()
    if queued:
        # Like the other broadcasts: reply now, email in the background.
        threading.Thread(target=_send_all, args=(shop_ids,), daemon=True).start()
    return Response({'queued': queued}, status=status.HTTP_202_ACCEPTED)
