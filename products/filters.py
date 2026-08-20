import django_filters
from django.db.models import Q
from .models import Product


class ProductFilter(django_filters.FilterSet):
    # ── Category ───────────────────────────────────────────────────────────
    # ?category=<slug-or-id>
    category = django_filters.CharFilter(method='filter_by_category')

    # ── Vendor / shop ──────────────────────────────────────────────────────
    # CharFilter (not NumberFilter) so the string "me" doesn't cause a
    # validation error before the method can inspect it.
    vendor = django_filters.CharFilter(method='filter_by_vendor')
    shop   = django_filters.CharFilter(method='filter_by_vendor')
    handle = django_filters.CharFilter(
        field_name='vendor__vendor_profile__handle', lookup_expr='iexact')
    # VendorProfile PK, as opposed to `vendor`/`shop` which take the vendor's
    # User id. The /shop/<id> route knows only the profile id, and being able
    # to filter on it lets that page request its product grid at the same time
    # as the storefront payload instead of waiting for it to come back first.
    profile = django_filters.NumberFilter(field_name='vendor__vendor_profile__id')

    # ── Price range ────────────────────────────────────────────────────────
    min_price    = django_filters.NumberFilter(field_name='price', lookup_expr='gte')
    max_price    = django_filters.NumberFilter(field_name='price', lookup_expr='lte')
    # Standard REST convention aliases (?price__gte=N / ?price__lte=N)
    price__gte   = django_filters.NumberFilter(field_name='price', lookup_expr='gte')
    price__lte   = django_filters.NumberFilter(field_name='price', lookup_expr='lte')

    # ── Shop type (retail vs wholesale) ────────────────────────────────────
    # Filter products by the owning shop's type.
    #   ?shop_type=WHOLESALE | RETAIL | BOTH
    #   ?is_wholesale=true | false   (per-product convenience boolean)
    shop_type = django_filters.ChoiceFilter(
        field_name='vendor__vendor_profile__shop_type',
        choices=[('RETAIL', 'Retail'), ('WHOLESALE', 'Wholesale'), ('BOTH', 'Retail & Wholesale')],
    )
    is_wholesale = django_filters.BooleanFilter(method='filter_is_wholesale')

    # ── Active status ──────────────────────────────────────────────────────
    # Boolean form:  ?is_active=true | false
    is_active = django_filters.BooleanFilter()

    # String form:   ?status=active | inactive  (friendlier for admin dropdowns)
    status = django_filters.ChoiceFilter(
        choices=[('active', 'Active'), ('inactive', 'Inactive')],
        method='filter_status',
    )

    def filter_by_category(self, queryset, name, value):
        if not value:
            return queryset
        if value.isdigit():
            return queryset.filter(category_id=int(value))
        return queryset.filter(category__slug=value)

    def filter_by_vendor(self, queryset, name, value):
        if not value:
            return queryset
        if value == 'me':
            request = getattr(self, 'request', None)
            if request and request.user and request.user.is_authenticated:
                return queryset.filter(vendor=request.user)
            return queryset.none()
        if value.isdigit():
            return queryset.filter(vendor_id=int(value))
        # Unrecognised value — return nothing rather than silently ignoring it
        return queryset.none()

    def filter_is_wholesale(self, queryset, name, value):
        if value is None:
            return queryset
        # A product is wholesale when its own MOQ > 1, OR the owning shop is
        # pure-wholesale (legacy shops whose items may have no explicit MOQ).
        wholesale_q = (
            Q(minimum_order_quantity__gt=1)
            | Q(vendor__vendor_profile__shop_type='WHOLESALE')
        )
        return queryset.filter(wholesale_q) if value else queryset.exclude(wholesale_q)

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
            'shop', 'vendor', 'handle', 'profile',
            'shop_type', 'is_wholesale',
            'min_price', 'max_price', 'price__gte', 'price__lte',
            'is_active', 'status',
        ]
