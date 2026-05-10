from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework import status
from django.shortcuts import get_object_or_404
from products.models import Product
from products.views import _safe_counter_bump


@api_view(['POST'])
@permission_classes([AllowAny])
def like_product(request, product_id):
    """
    POST /api/products/<id>/like/
    Anonymous — no token required. Atomically increments like_count by 1.
    Returns: { "like_count": N }

    The increment is best-effort under MySQL row-lock contention: if the
    UPDATE times out we still return the current count and log a warning,
    rather than 500ing the call.
    """
    product = get_object_or_404(Product, pk=product_id)
    if _safe_counter_bump(Product, 'like_count', pk=product_id):
        product.refresh_from_db(fields=['like_count'])
    return Response({'like_count': product.like_count}, status=status.HTTP_200_OK)
