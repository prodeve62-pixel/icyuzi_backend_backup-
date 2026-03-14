from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from django.shortcuts import get_object_or_404
from products.models import Product
from .models import ProductLike


@api_view(['POST', 'DELETE'])
@permission_classes([IsAuthenticated])
def like_product(request, product_id):
    product = get_object_or_404(Product, pk=product_id)

    if request.method == 'POST':
        like, created = ProductLike.objects.get_or_create(user=request.user, product=product)
        return Response(
            {'liked': True, 'like_count': product.likes.count()},
            status=201 if created else 200,
        )

    # DELETE
    ProductLike.objects.filter(user=request.user, product=product).delete()
    return Response({'liked': False, 'like_count': product.likes.count()})
