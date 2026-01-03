from rest_framework import viewsets, permissions, filters, status
from rest_framework.decorators import action
from rest_framework.response import Response
from .models import Product, Category
from .serializers import ProductSerializer, CategorySerializer
from rest_framework.parsers import MultiPartParser, FormParser
from django.db import models
from users.models import VendorProfile
from users.serializers import VendorProfileSerializer

class IsVendorOrReadOnly(permissions.BasePermission):
    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return True
        return request.user.is_authenticated and request.user.role in ['VENDOR', 'ADMIN']

    def has_object_permission(self, request, view, obj):
        if request.method in permissions.SAFE_METHODS:
            return True
        return obj.vendor == request.user or request.user.role == 'ADMIN'

class ShopViewSet(viewsets.ModelViewSet):
    """
    List and retrieve shops (vendor profiles).
    Allows filtering by location (province, district, sector).
    Vendors can update their own shop.
    """
    queryset = VendorProfile.objects.filter(is_approved=True).select_related('user', 'province', 'district', 'sector')
    serializer_class = VendorProfileSerializer
    filter_backends = [filters.SearchFilter]
    search_fields = ['shop_name']

    def get_permissions(self):
        if self.action in ['list', 'retrieve']:
            permission_classes = [permissions.AllowAny]
        else:
            permission_classes = [permissions.IsAuthenticated]
        return [permission() for permission in permission_classes]

    def get_queryset(self):
        queryset = VendorProfile.objects.select_related('user', 'province', 'district', 'sector', 'category')
        
        # If not admin/vendor, only show approved shops
        if not self.request.user.is_authenticated or self.request.user.role not in ['VENDOR', 'ADMIN']:
            queryset = queryset.filter(is_approved=True)
        
        # Filter by province
        province_id = self.request.query_params.get('province')
        if province_id:
            queryset = queryset.filter(province_id=province_id)
        
        # Filter by district
        district_id = self.request.query_params.get('district')
        if district_id:
            queryset = queryset.filter(district_id=district_id)
        
        # Filter by sector
        sector_id = self.request.query_params.get('sector')
        if sector_id:
            queryset = queryset.filter(sector_id=sector_id)
        
        # Filter by category
        category_id = self.request.query_params.get('category')
        if category_id:
            queryset = queryset.filter(category_id=category_id)
        
        # Filter by user (get shop by vendor user ID)
        user_id = self.request.query_params.get('user')
        if user_id:
            queryset = queryset.filter(user_id=user_id)
        
        return queryset

    def update(self, request, *args, **kwargs):
        shop = self.get_object()
        
        # Check if user is the shop owner or admin
        if shop.user != request.user and request.user.role != 'ADMIN':
            return Response(
                {'detail': 'You can only update your own shop.'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        return super().update(request, *args, **kwargs)

    def partial_update(self, request, *args, **kwargs):
        shop = self.get_object()
        
        # Check if user is the shop owner or admin
        if shop.user != request.user and request.user.role != 'ADMIN':
            return Response(
                {'detail': 'You can only update your own shop.'},
                status=status.HTTP_403_FORBIDDEN
            )
        
        return super().partial_update(request, *args, **kwargs)


class CategoryViewSet(viewsets.ReadOnlyModelViewSet):
    """
    Categories are read-only for public, managed via Admin (not exposed here).
    """
    queryset = Category.objects.all()
    serializer_class = CategorySerializer
    permission_classes = [permissions.AllowAny]

class ProductViewSet(viewsets.ModelViewSet):
    """
    Vendors can manage their own products.
    Public can list/retrieve active products.
    Filter by category, vendor/shop, etc.
    """
    queryset = Product.objects.filter(is_active=True).select_related('vendor', 'category')
    serializer_class = ProductSerializer
    permission_classes = [IsVendorOrReadOnly]
    parser_classes = (MultiPartParser, FormParser)
    filter_backends = [filters.SearchFilter]
    search_fields = ['name_en', 'name_rw', 'description_en', 'description_rw']

    def get_queryset(self):
        queryset = Product.objects.select_related('vendor', 'category')
        user = self.request.user
        
        # Filter by vendor (shop)
        vendor_id = self.request.query_params.get('vendor')
        
        # If vendor param is 'me', return only current user's products (for dashboard)
        if vendor_id == 'me' and user.is_authenticated:
            queryset = queryset.filter(vendor=user)
            # Vendors see their own products (active or inactive)
            return queryset
        
        if vendor_id:
            queryset = queryset.filter(vendor_id=vendor_id)
        
        # Filter by category
        category_slug = self.request.query_params.get('category')
        if category_slug:
            queryset = queryset.filter(category__slug=category_slug)
        
        # Vendors see all their products + all active public products
        if user.is_authenticated and user.role == 'VENDOR':
            queryset = queryset.filter(models.Q(is_active=True) | models.Q(vendor=user))
            return queryset
        
        # Everyone else sees only active products
        return queryset.filter(is_active=True)
    
    def perform_create(self, serializer):
        # Don't pass vendor here; the serializer.create() method handles it
        serializer.save()

    def perform_update(self, serializer):
        # Don't pass vendor here; the serializer.update() method handles it
        serializer.save()
