import django_filters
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
    handle = django_filters.CharFilter(field_name='vendor__vendor_profile__handle')

    # ── Price range ────────────────────────────────────────────────────────
    min_price    = django_filters.NumberFilter(field_name='price', lookup_expr='gte')
    max_price    = django_filters.NumberFilter(field_name='price', lookup_expr='lte')
    # Standard REST convention aliases (?price__gte=N / ?price__lte=N)
    price__gte   = django_filters.NumberFilter(field_name='price', lookup_expr='gte')
    price__lte   = django_filters.NumberFilter(field_name='price', lookup_expr='lte')

    # ── Active status ──────────────────────────────────────────────────────
    # Boolean form:  ?is_active=true | false
    is_active = django_filters.BooleanFilter()

    # String form:   ?status=active | inactive  (friendlier for admin dropdowns)
    status = django_filters.ChoiceFilter(
        choices=[('active', 'Active'), ('inactive', 'Inactive')],
        method='filter_status',
    )

    # ── Listing kind ───────────────────────────────────────────────────────
    # ?kind=PHYSICAL | SERVICE  (case-insensitive). Lives inside the
    # Product.metadata JSON field; uses Django's `__kind` lookup which
    # MySQL evaluates as JSON_EXTRACT under the hood. PHYSICAL matches
    # rows where metadata.kind is 'PHYSICAL' OR NULL/missing — the
    # implicit default — so legacy products keep behaving the same.
    kind = django_filters.CharFilter(method='filter_kind')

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

    def filter_status(self, queryset, name, value):
        if value == 'active':
            return queryset.filter(is_active=True)
        if value == 'inactive':
            return queryset.filter(is_active=False)
        return queryset

    def filter_kind(self, queryset, name, value):
        if not value:
            return queryset
        from django.db.models import Q
        v = value.upper()
        if v == 'SERVICE':
            return queryset.filter(metadata__kind='SERVICE')
        if v == 'PHYSICAL':
            # PHYSICAL = explicit PHYSICAL OR missing/null metadata
            return queryset.filter(
                Q(metadata__kind='PHYSICAL')
                | Q(metadata__isnull=True)
                | ~Q(metadata__has_key='kind')
            )
        return queryset.none()

    class Meta:
        model = Product
        fields = [
            'category',
            'shop', 'vendor', 'handle',
            'min_price', 'max_price', 'price__gte', 'price__lte',
            'is_active', 'status', 'kind',
        ]
