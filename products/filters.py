import django_filters
from .models import Product


class ProductFilter(django_filters.FilterSet):
    category = django_filters.CharFilter(field_name='category__slug')
    shop = django_filters.NumberFilter(field_name='vendor_id')
    handle = django_filters.CharFilter(field_name='vendor__vendor_profile__handle')
    min_price = django_filters.NumberFilter(field_name='price', lookup_expr='gte')
    max_price = django_filters.NumberFilter(field_name='price', lookup_expr='lte')

    class Meta:
        model = Product
        fields = ['category', 'shop', 'handle', 'min_price', 'max_price']
