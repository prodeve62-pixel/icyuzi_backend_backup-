import django_filters
from .models import Product


class ProductFilter(django_filters.FilterSet):
    # ── Category ───────────────────────────────────────────────────────────
    # ?category=<slug>
    category = django_filters.CharFilter(field_name='category__slug')

    # ── Vendor / shop ──────────────────────────────────────────────────────
    # Three params all resolve to vendor_id — use whichever the frontend has.
    # ?vendor=me is handled upstream in ProductViewSet.get_queryset() before
    # these NumberFilters run, so the string "me" never reaches them.
    shop   = django_filters.NumberFilter(field_name='vendor_id')
    vendor = django_filters.NumberFilter(field_name='vendor_id')
    handle = django_filters.CharFilter(field_name='vendor__vendor_profile__handle')

    # ── Price range ────────────────────────────────────────────────────────
    min_price = django_filters.NumberFilter(field_name='price', lookup_expr='gte')
    max_price = django_filters.NumberFilter(field_name='price', lookup_expr='lte')

    # ── Active status ──────────────────────────────────────────────────────
    # Boolean form:  ?is_active=true | false
    is_active = django_filters.BooleanFilter()

    # String form:   ?status=active | inactive  (friendlier for admin dropdowns)
    status = django_filters.ChoiceFilter(
        choices=[('active', 'Active'), ('inactive', 'Inactive')],
        method='filter_status',
    )

    def filter_status(self, queryset, name, value):
        if value == 'active':
            return queryset.filter(is_active=True)
        if value == 'inactive':
            return queryset.filter(is_active=False)
        return queryset

    class Meta:
        model = Product
        fields = [
            'category',
            'shop', 'vendor', 'handle',
            'min_price', 'max_price',
            'is_active', 'status',
        ]
