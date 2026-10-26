import random
from django.core.cache import cache
from django.utils.decorators import method_decorator
from django.views.decorators.cache import cache_page
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import viewsets, permissions, filters, status, generics
from rest_framework.permissions import AllowAny, IsAuthenticated
from users.permissions import IsOwnerOrReadOnly, IsAdminOrCatalogManager
from users.throttles import ProductFeedAnonThrottle
from users.handles import shop_url as build_shop_url
from rest_framework.throttling import AnonRateThrottle, UserRateThrottle
from rest_framework.decorators import action
from rest_framework.response import Response
from .models import (
    Product, ProductImage, Category, ProductComment, Review, VendorReview,
    ProductSpec, ProductHighlight, ProductLanguage, ProductVariant,
    ServicePackage, ServicePackageFeature,
    ServiceFaq, ServicePortfolioItem,
)
from .serializers import (
    CategoryLightSerializer,
    ProductSerializer, ProductListSerializer, CategorySerializer,
    ShopCategorySerializer, AdminCategorySerializer,
    ProductCommentSerializer, ReviewSerializer, VendorReviewSerializer,
)
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
from django.db import models, transaction, OperationalError
from django.db.models import F, Q, Count, Sum, Case, When, IntegerField, Subquery, OuterRef
from django.db.models.functions import Coalesce
from django.utils import timezone as dj_timezone
from datetime import timedelta
from django.shortcuts import get_object_or_404
from django.contrib.auth import get_user_model
from users.models import VendorProfile, TargetedPremiumBrand
from users.serializers import (
    VendorProfileSerializer, ShopCardSerializer, TargetedPremiumBrandSerializer,
)
from rest_framework.exceptions import PermissionDenied

import logging as _stdlib_logging
_counter_logger = _stdlib_logging.getLogger(__name__)


import threading as _threading
from django.db import connection as _db_connection


def _safe_counter_bump(model, field, **filter_kwargs):
    """
    TRULY fire-and-forget `field += 1` for non-critical counters
    (view_count, like_count, whatsapp_order_count, …).

    Production lesson: under MySQL pressure (tight disk, lock waits,
    connection pool exhaustion) the UPDATE doesn't always raise — it
    just *hangs* on the socket read until gunicorn kills the worker
    on its 30 s timeout. The previous try/except OperationalError
    didn't help because no exception was ever raised.

    Now: the UPDATE runs on a daemon thread with its own connection.
    The view returns immediately whether or not the bump succeeds.
    Always returns False so callers don't trigger expensive
    `refresh_from_db` lookups for an increment that may never land.
    """
    def _worker():
        try:
            model.objects.filter(**filter_kwargs).update(**{field: F(field) + 1})
        except OperationalError as exc:
            _counter_logger.warning(
                'Counter bump skipped (%s.%s where %s): %s',
                model.__name__, field, filter_kwargs, exc,
            )
        except Exception as exc:                       # pragma: no cover
            _counter_logger.warning(
                'Counter bump errored (%s.%s where %s): %s',
                model.__name__, field, filter_kwargs, exc,
            )
        finally:
            # Each thread opens its own connection; close it so we don't
            # leak file descriptors into the pool.
            try:
                _db_connection.close()
            except Exception:
                pass

    try:
        _threading.Thread(target=_worker, daemon=True).start()
    except Exception:
        # Even spawning a thread can fail under extreme load — swallow.
        pass
    return False
from .filters import ProductFilter
from .pagination import FlexiblePageNumberPagination, AdminPagination, StandardResultsSetPagination, InfiniteScrollPagination


# Nested detail collections serialized by ProductSerializer. Without an
# explicit prefetch every one of them costs a query PER PRODUCT — 7 queries
# per card, 168 on a 24-product page.
_PRODUCT_NESTED_RELATIONS = (
    'images', 'specs', 'highlights', 'languages', 'variants',
    'packages', 'packages__features', 'faqs', 'portfolio',
)


def _optimize_product_read_qs(queryset):
    """select_related + prefetch_related + defer for any read path.

    `Product.embedding` is a 768-float JSON column (~9 KB per row) used only by
    the AI assistant's hybrid search. Django's default SELECT * pulls it into
    every product listing and then throws it away — 221 KB of pure waste per
    24-product page, fetched over the network from MySQL. Defer it; the
    assistant's own queryset asks for it explicitly.
    """
    return (
        queryset
        .select_related('vendor', 'vendor__vendor_profile', 'category')
        .prefetch_related(*_PRODUCT_NESTED_RELATIONS)
        .defer('embedding')
    )


def _annotate_product_card_aggregates(queryset):
    """Fold the three per-row aggregate fields into the main query.

    `rating`, `review_count` and `sold_count` are SerializerMethodFields that
    each run their own query per product. Annotating them here computes all
    three in the single list query instead of 3 x page_size extra round trips.

    Subqueries (not JOIN + GROUP BY) so the multi-valued `reviews` and
    `order_items` relations can't fan the product rows out against each other.
    """
    from orders.models import OrderItem

    reviews = Review.objects.filter(product=OuterRef('pk')).order_by().values('product')
    sold = (
        OrderItem.objects
        .filter(product=OuterRef('pk'))
        .order_by()
        .values('product')
        .annotate(n=Count('order_id', distinct=True))
        .values('n')
    )
    return queryset.annotate(
        _rating_avg=Subquery(
            reviews.annotate(a=models.Avg('rating')).values('a')[:1],
            output_field=models.FloatField(),
        ),
        _review_count=Coalesce(
            Subquery(
                reviews.annotate(c=Count('id')).values('c')[:1],
                output_field=IntegerField(),
            ),
            0,
        ),
        _sold_count=Coalesce(Subquery(sold[:1], output_field=IntegerField()), 0),
    )


def _public_shop_q():
    """
    Single source-of-truth Q filter for publicly visible VendorProfiles.

    Updated June 2026 — expired shops are NO LONGER hidden. Customers can
    still find them in listings, browse their catalogue, and contact them
    via WhatsApp / phone. What expired shops can't do is accept new system
    orders (the storefront's checkout buttons are hidden client-side) and
    they can't see new orders' customer details until they re-subscribe
    (OrderSerializer redacts customer info for expired vendors).

    A shop is therefore public when:
      1. Approved (paying or lapsed):
            is_approved=True
         The frontend reads `subscription_status` to decide which CTAs
         to show — Active shops get full cart/checkout, Expired shops
         get a WhatsApp-only contact card.
      2. Free 24-hour trial (genuinely new shop, never approved):
            is_approved=False AND created_at >= now - 24h.
    """
    grace_cutoff = dj_timezone.now() - timedelta(hours=24)
    return (
        Q(is_approved=True)
        | Q(is_approved=False, created_at__gte=grace_cutoff)
    )


def _approved_only_shop_q():
    """
    Stricter sibling of `_public_shop_q()` — admin-APPROVED vendors only.

    Same as `_public_shop_q()` but WITHOUT the 24-hour free-trial window that
    surfaces brand-new, not-yet-approved shops. Clients that must never show
    unapproved vendors' shops or products (e.g. the mobile app) opt in with
    `?approved_only=true`; see `_visible_shop_q()`.
    """
    return Q(is_approved=True)


def _wants_approved_only(request):
    """True when the caller passed ?approved_only=true|1|yes."""
    if request is None:
        return False
    try:
        val = (request.query_params.get('approved_only') or '').strip().lower()
    except Exception:
        return False
    return val in ('1', 'true', 'yes')


def _visible_shop_q(request):
    """
    Public shop-visibility filter for a given request.

    Defaults to `_public_shop_q()` (approved shops + 24h-trial shops). When the
    request opts in with `?approved_only=true`, the trial window is dropped so
    only admin-approved vendors — and their products — are returned.
    """
    if _wants_approved_only(request):
        return _approved_only_shop_q()
    return _public_shop_q()


# Build the per-shop "total views" annotation as a correlated subquery
# instead of a plain Sum() over the user__products join. A direct Sum on
# the outer queryset's join is inflated by every other join the same
# query makes — especially the multi-product OR clauses inside
# _apply_shop_search(), which adds one product join per OR branch and
# multiplies each product's view_count by the branch count.
# Concrete repro from prod: Munyakazi store with 156 products
#   GET /shops/?handle=munyakazi   → total_views = 3,813   (correct)
#   GET /shops/?search=Munyakazi   → total_views = 571,423 (3,813 × 150)
# The subquery is evaluated independently of the outer joins so the
# value matches across every query path.
def _shop_total_views_expr():
    """Return F('view_count') + Σ products.view_count as a subquery-based annotation."""
    # Imported here to avoid a circular import when products/views.py loads.
    from .models import Product
    product_views_subq = (
        Product.objects
        .filter(vendor_id=OuterRef('user_id'))
        .order_by()                       # strip default ordering, not needed for an aggregate
        .values('vendor_id')              # GROUP BY vendor
        .annotate(total=Sum('view_count'))
        .values('total')                  # return one scalar per outer row
    )
    return F('view_count') + Coalesce(Subquery(product_views_subq, output_field=IntegerField()), 0)


def _apply_shop_search(queryset, raw_query):
    """
    Tokenized multi-field search for shops.

    Each whitespace-separated term must match at least one of:
      - shop_name / handle / business_type
      - address (physical address / building) / descriptions
      - related location names (province, district, sector)
      - shop category (name_en/name_rw/slug)
      - the shop's active products (name, tagline, description, service_type)

    Tokens are AND-ed, fields are OR-ed, so "phones kigali" returns shops in
    Kigali that sell phones. Empty / whitespace-only queries are ignored.

    Product-field matches use a `user_id IN (subquery)` clause rather than
    joining `user__products` directly. A direct join through products
    multiplies outer rows once per token (each .filter() call adds a fresh
    JOIN), turning a 4-token search over 156 products into a Cartesian
    intermediate that times out MySQL on the paginator's COUNT(*).
    Concrete repro from prod:
      GET /api/shops/?search=Igita+o+cya+eno&limit=3
        → "Lost connection to MySQL server during query (timed out)"
      after the worker timeout kicked in.
    The subquery is evaluated once per token but does NOT multiply outer
    rows, so the COUNT stays cheap.
    """
    if not raw_query:
        return queryset
    tokens = [t for t in raw_query.strip().split() if t]
    if not tokens:
        return queryset

    # Imported here to avoid a circular import when products/views.py loads.
    from .models import Product

    def product_owners_matching(term):
        return (
            Product.objects
            .filter(is_active=True)
            .filter(
                Q(name_en__icontains=term)
                | Q(name_rw__icontains=term)
                | Q(tagline_en__icontains=term)
                | Q(tagline_rw__icontains=term)
                | Q(description_en__icontains=term)
                | Q(description_rw__icontains=term)
                | Q(service_type_en__icontains=term)
                | Q(service_type_rw__icontains=term)
            )
            .values('vendor_id')
        )

    for term in tokens:
        queryset = queryset.filter(
            Q(shop_name__icontains=term)
            | Q(handle__icontains=term)
            | Q(business_type__icontains=term)
            | Q(address__icontains=term)
            | Q(description_en__icontains=term)
            | Q(description_rw__icontains=term)
            | Q(province__name_en__icontains=term)
            | Q(district__name_en__icontains=term)
            | Q(sector__name_en__icontains=term)
            | Q(category__name_en__icontains=term)
            | Q(category__name_rw__icontains=term)
            | Q(category__slug__icontains=term)
            | Q(user_id__in=product_owners_matching(term))
        )
    return queryset.distinct()


class IsVendorOrReadOnly(permissions.BasePermission):
    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return True
        return request.user.is_authenticated and request.user.role in ['VENDOR', 'ADMIN']

    def has_object_permission(self, request, view, obj):
        if request.method in permissions.SAFE_METHODS:
            return True
        return obj.vendor == request.user or request.user.role == 'ADMIN'

# Max number of closed / locked shops appended after the open ones when a
# client opts in with ?include_closed=1. Keeps the shops page open-first and
# stops closed stores from flooding the grid.
_MAX_CLOSED_SHOPS = 12


class ShopViewSet(viewsets.ModelViewSet):
    """
    List and retrieve shops (vendor profiles).
    Allows filtering by location (province, district, sector).
    Vendors can update their own shop.
    """
    # Keep all vendor profiles here; visibility for public lists is handled in `get_queryset`
    queryset = VendorProfile.objects.all().select_related(
        'user', 'province', 'district', 'sector', 'category'
    ).prefetch_related('subscriptions').annotate(
        product_count=Count(
            'user__products',
            filter=Q(user__products__is_active=True),
            distinct=True,
        ),
        total_views=_shop_total_views_expr(),
    )
    serializer_class = VendorProfileSerializer

    def get_serializer_class(self):
        """Lean card serializer for the shop directory listing.

        The homepage requests 60 shops at once; the full profile costs ~12
        queries per row. `retrieve` and the write paths keep the full
        serializer so the storefront still gets top_products, social_links,
        vendor_rating and the visit breakdown.
        """
        if getattr(self, 'action', None) == 'list':
            return ShopCardSerializer
        return VendorProfileSerializer

    # Search is handled manually in `get_queryset` so we can span products,
    # location (province/district/sector), category and physical address —
    # not just the shop_name. See `_apply_shop_search()` below.
    filter_backends = []
    permission_classes = [AllowAny]
    pagination_class = StandardResultsSetPagination
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get_authenticators(self):
        if self.request.method == 'GET':
            return []
        if getattr(self, 'action', None) == 'track_whatsapp_click':
            return []
        return super().get_authenticators()

    def get_permissions(self):
        if self.request.method == 'GET':
            return [AllowAny()]
        if getattr(self, 'action', None) == 'track_whatsapp_click':
            return [AllowAny()]
        if self.action in ('update', 'partial_update', 'destroy'):
            return [IsAuthenticated(), IsOwnerOrReadOnly()]
        return [IsAuthenticated()]

    def get_queryset(self):
        # ── BOLA guard ────────────────────────────────────────────────
        # For mutating actions, narrow to the requesting vendor's own
        # profile so get_object() returns 404 for any foreign shop ID.
        if self.action in ('update', 'partial_update', 'destroy'):
            user = getattr(self.request, 'user', None)
            if not (user and user.is_authenticated):
                return VendorProfile.objects.none()
            _write_qs = VendorProfile.objects.select_related(
                'user', 'province', 'district', 'sector', 'category'
            ).prefetch_related('subscriptions').annotate(
                product_count=Count(
                    'user__products',
                    filter=Q(user__products__is_active=True),
                    distinct=True,
                ),
                total_views=_shop_total_views_expr(),
            )
            if user.is_superuser or getattr(user, 'role', '') in {'ADMIN', 'CATALOG_MANAGER'}:
                return _write_qs
            return _write_qs.filter(user=user)

        queryset = VendorProfile.objects.select_related(
            'user', 'province', 'district', 'sector', 'category'
        ).prefetch_related('subscriptions').annotate(
            product_count=Count(
                'user__products',
                filter=Q(user__products__is_active=True),
                distinct=True,
            ),
            total_views=_shop_total_views_expr(),
        )
        user = getattr(self.request, 'user', None)

        # Opt-in: the shops page passes ?include_closed=1 so non-approved /
        # expired stores can be rendered locked as "Closed". Honoured for the
        # `list` action so a closed store's detail (and its products/storefront)
        # stay gated. Below, open stores are ranked ahead of closed ones and the
        # closed tail is capped (see _MAX_CLOSED_SHOPS) so the listing stays
        # open-first and uncluttered.
        include_closed = (
            str(self.request.query_params.get('include_closed', '')).lower()
            in ('1', 'true', 'yes')
            and getattr(self, 'action', None) == 'list'
        )

        user_role = getattr(user, 'role', '') if user and user.is_authenticated else ''
        if user and (user.is_superuser or user_role in {'ADMIN', 'CATALOG_MANAGER'}):
            # Admins and catalog managers see every shop unfiltered.
            pass
        elif include_closed:
            # Client opted in to closed stores: skip the visibility filter and
            # let the location/category/search filters below still apply.
            pass
        elif user and user.is_authenticated and user_role == 'VENDOR':
            # Authenticated vendors see publicly-visible shops PLUS their own shop
            # (so they can access their dashboard even with an expired subscription).
            queryset = queryset.filter(
                _visible_shop_q(self.request) | Q(user=user)
            ).distinct()
        else:
            # Public / unauthenticated: strict visibility only.
            # ?approved_only=true (mobile app) hides unapproved 24h-trial shops.
            queryset = queryset.filter(_visible_shop_q(self.request)).distinct()

        try:
            province_val = self.request.query_params.get('province')
            if province_val:
                queryset = queryset.filter(province_id=int(province_val))

            district_val = self.request.query_params.get('district')
            if district_val:
                queryset = queryset.filter(district_id=int(district_val))

            sector_val = self.request.query_params.get('sector')
            if sector_val:
                queryset = queryset.filter(sector_id=int(sector_val))

            category_val = self.request.query_params.get('category')
            if category_val:
                # Accept both a numeric PK ("3") and a slug ("furniture-home-decor").
                if category_val.isdigit():
                    queryset = queryset.filter(category_id=int(category_val))
                else:
                    queryset = queryset.filter(category__slug=category_val)

            user_val = self.request.query_params.get('user')
            if user_val:
                queryset = queryset.filter(user_id=int(user_val))

            # Retail vs wholesale shop listing.
            #   ?shop_type=WHOLESALE | RETAIL   (case-insensitive)
            #   ?is_wholesale=true | false      (convenience boolean)
            shop_type_val = self.request.query_params.get('shop_type')
            if shop_type_val:
                queryset = queryset.filter(shop_type=shop_type_val.upper())
            is_wholesale_val = self.request.query_params.get('is_wholesale')
            if is_wholesale_val is not None:
                wants = str(is_wholesale_val).lower() in ('1', 'true', 'yes')
                queryset = queryset.filter(
                    shop_type='WHOLESALE' if wants else 'RETAIL'
                )

        except (ValueError, TypeError) as exc:
            from rest_framework.exceptions import ValidationError
            raise ValidationError({'detail': f'Invalid filter parameter: {exc}'})

        # Multi-field search: shop name, address, description, location
        # (province/district/sector), category, business type, handle, and
        # the names/taglines/descriptions of the shop's active products.
        search_val = self.request.query_params.get('search')
        if search_val:
            queryset = _apply_shop_search(queryset, search_val)

        # When closed stores are included, rank open (publicly-visible) stores
        # ahead of the closed ones and cap how many closed ones are returned, so
        # pagination lists every open store first and then at most
        # _MAX_CLOSED_SHOPS locked stores as a tail.
        if include_closed:
            from django.db.models import Case, When, Value, IntegerField

            visible_ids = list(
                queryset.filter(_visible_shop_q(self.request))
                .values_list('id', flat=True).distinct()
            )
            closed_ids = list(
                queryset.exclude(id__in=visible_ids)
                .order_by('?')
                .values_list('id', flat=True)[:_MAX_CLOSED_SHOPS]
            )
            queryset = queryset.filter(id__in=visible_ids + closed_ids).annotate(
                _closed_rank=Case(
                    When(id__in=visible_ids, then=Value(0)),
                    default=Value(1),
                    output_field=IntegerField(),
                )
            )
            secondary = '-id' if search_val else '?'
            return queryset.order_by('_closed_rank', secondary)

        if search_val:
            # Preserve insertion order so the most relevant shop_name matches
            # surface first; fall back to id desc for stable pagination.
            return queryset.order_by('-id')
        return queryset.order_by('?')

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

    def retrieve(self, request, *args, **kwargs):
        """
        GET /api/shops/<id>/
        • Owners and admins can always fetch their own shop (expired or not).
        • Everyone else gets 404 with a friendly message if the subscription
          is inactive, so the shop detail page never loads for expired vendors.
        """
        # Look up without the visibility filter so we can give a meaningful error.
        shop = get_object_or_404(
            VendorProfile.objects.select_related(
                'user', 'province', 'district', 'sector', 'category'
            ).prefetch_related('subscriptions').annotate(
                product_count=Count(
                    'user__products',
                    filter=Q(user__products__is_active=True),
                    distinct=True,
                ),
                total_views=_shop_total_views_expr(),
            ),
            pk=kwargs.get(self.lookup_field, kwargs.get('pk'))
        )
        user = request.user
        is_owner = user and user.is_authenticated and shop.user_id == user.pk
        is_admin = user and user.is_authenticated and (
            user.is_superuser or getattr(user, 'role', None) in {'ADMIN', 'CATALOG_MANAGER'}
        )

        if not (is_owner or is_admin) and not shop.can_shop_be_visible():
            return Response(
                {'error': 'This shop is currently unavailable.'},
                status=status.HTTP_404_NOT_FOUND
            )

        if _safe_counter_bump(VendorProfile, 'view_count', pk=shop.pk):
            shop.refresh_from_db(fields=['view_count'])
        serializer = self.get_serializer(shop)
        return Response(serializer.data)

    @action(detail=False, methods=['get'], permission_classes=[IsAuthenticated],
            url_path='mine', url_name='mine')
    def mine(self, request):
        """Return the authenticated vendor's own shop profile."""
        try:
            shop = VendorProfile.objects.select_related(
                'user', 'province', 'district', 'sector', 'category'
            ).prefetch_related('subscriptions').annotate(
                product_count=Count(
                    'user__products',
                    filter=Q(user__products__is_active=True),
                    distinct=True,
                ),
                total_views=_shop_total_views_expr(),
            ).get(user=request.user)
        except VendorProfile.DoesNotExist:
            return Response({'detail': 'No shop found for this account.'}, status=status.HTTP_404_NOT_FOUND)
        serializer = self.get_serializer(shop)
        return Response(serializer.data)

    @action(detail=False, methods=['get'], permission_classes=[AllowAny],
            url_path='handle/(?P<handle>[a-zA-Z0-9_-]+)', url_name='by-handle')
    def by_handle(self, request, handle=None):
        """
        GET /api/shops/handle/<handle>/
        Same visibility rules as retrieve(): owners/admins bypass the check,
        everyone else gets 404 if the subscription is expired.
        """
        handle = (handle or '').lstrip('@')
        shop = get_object_or_404(
            VendorProfile.objects.select_related(
                'user', 'province', 'district', 'sector', 'category'
            ).prefetch_related('subscriptions').annotate(
                product_count=Count(
                    'user__products',
                    filter=Q(user__products__is_active=True),
                    distinct=True,
                ),
                total_views=_shop_total_views_expr(),
            ),
            handle__iexact=handle
        )
        user = request.user
        is_owner = user and user.is_authenticated and shop.user_id == user.pk
        is_admin = user and user.is_authenticated and (
            user.is_superuser or getattr(user, 'role', None) in {'ADMIN', 'CATALOG_MANAGER'}
        )

        if not (is_owner or is_admin) and not shop.can_shop_be_visible():
            return Response(
                {'error': 'This shop is currently unavailable.'},
                status=status.HTTP_404_NOT_FOUND
            )

        if _safe_counter_bump(VendorProfile, 'view_count', pk=shop.pk):
            shop.refresh_from_db(fields=['view_count'])
        serializer = self.get_serializer(shop)
        return Response(serializer.data)

    @action(detail=False, methods=['get'], permission_classes=[AllowAny],
            url_path='username/(?P<username>[^/]+)', url_name='by-username')
    def by_username(self, request, username=None):
        """
        GET /api/shops/username/<username>/
        Case-insensitive lookup by the vendor's User.username.
        Applies the same visibility rules as by_handle().
        """
        username = (username or '').lstrip('@')
        shop = get_object_or_404(
            VendorProfile.objects.select_related(
                'user', 'province', 'district', 'sector', 'category'
            ).prefetch_related('subscriptions').annotate(
                product_count=Count(
                    'user__products',
                    filter=Q(user__products__is_active=True),
                    distinct=True,
                ),
                total_views=_shop_total_views_expr(),
            ),
            user__username__iexact=username,
        )
        user = request.user
        is_owner = user and user.is_authenticated and shop.user_id == user.pk
        is_admin = user and user.is_authenticated and (
            user.is_superuser or getattr(user, 'role', None) in {'ADMIN', 'CATALOG_MANAGER'}
        )

        if not (is_owner or is_admin) and not shop.can_shop_be_visible():
            return Response(
                {'error': 'This shop is currently unavailable.'},
                status=status.HTTP_404_NOT_FOUND
            )

        if _safe_counter_bump(VendorProfile, 'view_count', pk=shop.pk):
            shop.refresh_from_db(fields=['view_count'])
        serializer = self.get_serializer(shop)
        return Response(serializer.data)

    @action(detail=False, methods=['get'], permission_classes=[AllowAny],
            url_path='premium-brands', url_name='premium-brands')
    def premium_brands(self, request):
        """
        GET /api/shops/premium-brands/   (also aliased at /api/vendors/premium-brands/)

        Returns:
          active_vendors   — VendorProfile where vendor_tier=PREMIUM AND active subscription
          coming_soon_brands — TargetedPremiumBrand where is_active=True

        Cached for 60 s so newly-tracked brand visits surface on the
        carousel pill within ~1 minute. Shuffled in Python — ORDER BY RAND()
        was causing full-table-scan timeouts.
        """
        _CACHE_KEY = 'premium_brands_v1'
        # 60s window — short enough that a freshly-tracked brand visit
        # shows up on the homepage carousel within ~1 minute, but long
        # enough to absorb the typical 100–500 homepage requests per
        # minute without hammering the aggregation queries in
        # `VendorProfileSerializer._compute_visit_breakdown`.
        _CACHE_TTL = 60

        cached = cache.get(_CACHE_KEY)
        if cached is not None:
            return Response(cached)

        today = dj_timezone.now().date()

        active_shops = list(
            VendorProfile.objects
            .select_related('user', 'province', 'district', 'sector', 'category')
            .prefetch_related('subscriptions', 'user__products__images')
            .annotate(
                product_count=Count(
                    'user__products',
                    filter=Q(user__products__is_active=True),
                    distinct=True,
                ),
                total_views=_shop_total_views_expr(),
            )
            .filter(
                vendor_tier='PREMIUM',
                is_approved=True,
                subscription_expiry__isnull=False,
                subscription_expiry__gte=today,
            )
            .order_by('id')
        )
        random.shuffle(active_shops)

        coming_soon = list(
            TargetedPremiumBrand.objects.filter(is_active=True).order_by('id')
        )
        random.shuffle(coming_soon)

        active_data = VendorProfileSerializer(
            active_shops, many=True, context={'request': request}
        ).data
        coming_soon_data = TargetedPremiumBrandSerializer(
            coming_soon, many=True, context={'request': request}
        ).data

        for item in active_data:
            item['type'] = 'active'
        for item in coming_soon_data:
            item['type'] = 'coming_soon'

        payload = {'premium_vendors': list(active_data) + list(coming_soon_data)}
        try:
            cache.set(_CACHE_KEY, payload, _CACHE_TTL)
        except Exception:
            pass

        return Response(payload)

    def perform_create(self, serializer):
        # Ensure only vendors or admins can create shops and associate the shop with the current user
        user = self.request.user
        if not user.is_authenticated or user.role not in ['VENDOR', 'ADMIN']:
            raise PermissionDenied('Only vendor accounts can create a shop')
        serializer.save(user=user)

    @action(detail=False, methods=['get'], permission_classes=[AllowAny],
            authentication_classes=[], url_path='explore', url_name='explore')
    def explore(self, request):
        """
        GET /api/shops/explore/
        Lightweight list of active shops for the "Shops to Explore" row.
        Returns up to 20 randomly ordered visible shops with minimal fields.
        Supports optional ?limit=N (max 40) to override the default 20.
        """
        try:
            limit = min(int(request.query_params.get('limit', 20)), 40)
        except (ValueError, TypeError):
            limit = 20

        shops = (
            VendorProfile.objects
            .filter(_public_shop_q())
            .select_related('user')
            .only('id', 'shop_name', 'profile_image', 'handle', 'user_id')
            .order_by('?')[:limit]
        )
        data = [
            {
                'id': s.id,
                'shop_name': s.shop_name,
                'handle': s.handle,
                'shop_url': build_shop_url(s.handle),
                'username': s.user.username,
                'profile_image': (
                    request.build_absolute_uri(s.profile_image.url)
                    if s.profile_image else None
                ),
            }
            for s in shops
        ]
        return Response(data)

    @action(detail=False, methods=['get'], permission_classes=[AllowAny],
            authentication_classes=[], url_path='total-count', url_name='total-count')
    def total_count(self, request):
        """
        GET /api/shops/total-count/

        Grand total of EVERY shop we have — approved, expired and unapproved
        alike. This is deliberately unfiltered by `_public_shop_q()`: the
        public shop list still hides expired / unapproved shops, but the
        shops-page header stat should reflect the whole marketplace, not just
        the currently-visible page count.

        Returns `{ "total_shops": N }`.
        """
        return Response({'total_shops': VendorProfile.objects.count()})

    @action(detail=False, methods=['get'], permission_classes=[AllowAny],
            url_path='by-shop', url_name='by-shop')
    def get_by_shop_paginated(self, request):
        """
        GET /api/shops/by-shop/?shop_id=<id>
        Returns paginated products for the given shop.
        Returns 400 when shop_id is missing, empty, or non-numeric.
        Returns 404 when no shop with that ID exists.
        """
        shop_id = request.query_params.get('shop_id', '').strip()
        if not shop_id:
            return Response(
                {'error': 'shop_id query parameter is required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not shop_id.isdigit():
            return Response(
                {'error': 'shop_id must be a valid integer.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        shop = get_object_or_404(VendorProfile, pk=int(shop_id))
        products = (
            Product.objects
            .filter(vendor=shop.user, is_active=True)
            .select_related('vendor', 'vendor__vendor_profile', 'category')
            .prefetch_related('images')
            .order_by('-created_at')
        )
        paginator = FlexiblePageNumberPagination()
        page = paginator.paginate_queryset(products, request)
        if page is not None:
            serializer = ProductSerializer(page, many=True, context={'request': request})
            return paginator.get_paginated_response(serializer.data)
        serializer = ProductSerializer(products, many=True, context={'request': request})
        return Response(serializer.data)

    @action(detail=True, methods=['post'], permission_classes=[AllowAny],
            authentication_classes=[], url_path='track-whatsapp-click')
    def track_whatsapp_click(self, request, pk=None):
        """POST /api/shops/<pk>/track-whatsapp-click/ — atomic vendor WhatsApp click counter.

        pk is treated as User.id (vendor.id from ProductSerializer) so the
        frontend can call this directly from the product page without needing
        a separate VendorProfile pk lookup.
        """
        _safe_counter_bump(VendorProfile, 'whatsapp_order_count', user_id=pk)
        return Response({'status': 'success', 'message': '+1 WhatsApp order counted'})

    @action(detail=True, methods=['get'], permission_classes=[AllowAny],
            authentication_classes=[], url_path='payment-details')
    def payment_details(self, request, pk=None):
        """GET /api/shops/<pk>/payment-details/ — where to send payment.

        `pk` is the vendor's User.id, the same convention as the two counters
        below, so a cart line can ask with the `vendor_id` it already holds.

        This exists so the vendor's mobile-money name and number stop riding
        along on every product row in every listing. Checkout needs them for
        the one or two vendors actually being paid; a catalogue page does not
        need them for two hundred vendors it is merely displaying. Fetching
        them here, at the point of payment, keeps them off the public
        catalogue endpoints entirely.

        Public because guests check out without an account.
        """
        shop = (
            VendorProfile.objects
            .filter(user_id=pk)
            .only('id', 'shop_name', 'payment_phone', 'payment_name')
            .first()
        )
        if shop is None:
            return Response({'detail': 'Vendor not found.'},
                            status=status.HTTP_404_NOT_FOUND)
        return Response({
            'vendor_id': int(pk),
            'shop_name': shop.shop_name or '',
            'payment_phone': shop.payment_phone or '',
            'payment_name': shop.payment_name or '',
        })

    @action(detail=True, methods=['post'], permission_classes=[AllowAny],
            authentication_classes=[], url_path='track-brand-visit')
    def track_brand_visit(self, request, pk=None):
        """POST /api/shops/<pk>/track-brand-visit/  → +1 to VendorProfile.total_visits.

        This is the single atomic counter for everything a homepage premium-brand
        card or shop-detail external-links row can fire:

          - Product / service card click   (source=PRODUCT or SERVICE)
          - Website button click           (source=WEBSITE)
          - Booking button click           (source=BOOKING)
          - Social-media icon click        (source=SOCIAL)
          - Generic "Visit Shop" CTA       (source=CATALOGUE)

        `pk` is the vendor's User.id (same convention as track-whatsapp-click,
        so the frontend can use `product.vendor_id` / `shop.user_id` directly).

        Body is optional. `source` is logged for analytics but does NOT affect
        the counter — every successful call increments by 1. We accept it so a
        future per-source breakdown can be added without changing the API shape.

        Fire-and-forget: the UPDATE runs on a daemon thread, the response is
        immediate. Returning a 200 even when the bump silently fails matches
        the resilience guarantee from the WhatsApp counter and means a
        flaky DB never blocks visitor navigation.
        """
        source = (request.data.get('source') if hasattr(request, 'data') else None) or ''
        source = str(source).upper().strip()[:20]
        _safe_counter_bump(VendorProfile, 'total_visits', user_id=pk)
        return Response({'status': 'success', 'message': '+1 brand visit counted', 'source': source})


# Category rows are read on nearly every page and change a few times a month.
_CATEGORY_CACHE_PREFIX = 'categories_v1'
_CATEGORY_CACHE_TTL = 600
# Public, unauthenticated data — safe for shared caches to hold briefly.
_CATEGORY_CACHE_HEADERS = {'Cache-Control': 'public, max-age=120, stale-while-revalidate=600'}


def invalidate_category_cache():
    """Drop every cached variant. Called whenever a category row changes."""
    for shape in ('shops', 'light', 'full'):
        cache.delete(f'{_CATEGORY_CACHE_PREFIX}_{shape}')


class CategoryViewSet(viewsets.ReadOnlyModelViewSet):
    """
    Public, unpaginated category list — used by every page that needs a
    category dropdown: the storefront, the signup form, the vendor "Add
    Product" page, and the admin / catalog-manager tools.

    Each row is annotated with `product_count` — the number of active
    products belonging to publicly visible shops in that category — and
    rows are sorted by that count descending so the busiest categories
    surface first in the storefront sidebar.
    """
    serializer_class = CategorySerializer
    permission_classes = [AllowAny]
    authentication_classes = []
    pagination_class = None

    @staticmethod
    def _wants_shops_only(request):
        """True when the caller asked for shop-bearing categories only.

        `GET /api/categories/?has_shops=true` — used by the shop directory,
        whose filter chips must reflect categories that actually contain
        SHOPS. Without it the chips are built from `product_count`, so a
        category with products but no shop of its own still renders a chip
        that filters the shop grid down to nothing.
        """
        flag = (request.query_params.get('has_shops') or '').strip().lower()
        return flag in ('1', 'true', 'yes')

    @staticmethod
    def _wants_light(request):
        """`?light=1` — drop `homepage_products` from the rows.

        That field runs one ORDER BY RAND() query per category. Everything
        except the home page's category grid throws it away.
        """
        flag = (request.query_params.get('light') or '').strip().lower()
        return flag in ('1', 'true', 'yes')

    def get_serializer_class(self):
        # The shop directory never reads homepage_products, and that field
        # costs one random-ordered product query per category.
        if self._wants_shops_only(self.request):
            return ShopCategorySerializer
        if self._wants_light(self.request):
            return CategoryLightSerializer
        return CategorySerializer

    def get_queryset(self):
        # The previous implementation joined Category → Product → User →
        # VendorProfile twice (once per branch of the visibility Q) and
        # ran a distinct Count over the result. Under MySQL pressure
        # that query took >30 s and gunicorn killed the worker, surfacing
        # as a 500 on /api/categories/ — which then broke every page
        # that needed the category dropdown (admin Products Management
        # included). Push the visibility check into a single subquery
        # against VendorProfile so the Count only touches Category and
        # Product.
        visible_vendor_ids = VendorProfile.objects.filter(
            _public_shop_q()
        ).values('user_id')

        # shop_count counts publicly visible VendorProfiles whose OWN category
        # is this row (VendorProfile.category, related_name='vendor_shops') —
        # a different question from product_count.
        #
        # Deliberately a Subquery, not a second Count(). Two Count()s over
        # different multi-valued relations on one queryset join both tables and
        # multiply the rows against each other, so each count comes back
        # inflated by the other's cardinality. distinct=True masks that but
        # makes the query far heavier; a subquery avoids the fan-out entirely.
        shop_count_sq = (
            VendorProfile.objects
            .filter(_public_shop_q(), category=OuterRef('pk'))
            .order_by()
            .values('category')
            .annotate(n=Count('id'))
            .values('n')[:1]
        )

        qs = (
            Category.objects
            .annotate(
                product_count=Count(
                    'products',
                    filter=Q(
                        products__is_active=True,
                        products__vendor_id__in=visible_vendor_ids,
                    ),
                    distinct=True,
                ),
                shop_count=Coalesce(
                    Subquery(shop_count_sq, output_field=IntegerField()), 0
                ),
            )
        )

        if self._wants_shops_only(self.request):
            # Busiest shop categories first — the chip row is horizontally
            # scrollable, so the most useful filters should need no scrolling.
            return qs.filter(shop_count__gt=0).order_by('-shop_count', 'name_en')

        return qs.order_by('-product_count', 'name_en')

    def list(self, request, *args, **kwargs):
        # Categories change a few times a month, but this endpoint is hit on
        # the home page, the product list and the shop directory — every
        # visitor, every visit. Serve the rendered rows from cache and let the
        # browser and CDN hold them briefly too.
        shops_only = self._wants_shops_only(request)
        # ShopCategorySerializer already omits homepage_products, so `light`
        # cannot change that variant — folding it into the key would just
        # create a second, identical cache entry.
        shape = 'shops' if shops_only else ('light' if self._wants_light(request) else 'full')
        cache_key = f'{_CATEGORY_CACHE_PREFIX}_{shape}'
        cached = cache.get(cache_key)
        if cached is not None:
            return Response(cached, headers=_CATEGORY_CACHE_HEADERS)

        # Defense in depth: if the annotated query fails (lock wait,
        # connection drop, …) return a plain alphabetical list instead
        # of 500-ing. A category dropdown without counts is far better
        # than a dashboard with no products at all.
        try:
            response = super().list(request, *args, **kwargs)
            cache.set(cache_key, response.data, _CATEGORY_CACHE_TTL)
            for header, value in _CATEGORY_CACHE_HEADERS.items():
                response[header] = value
            return response
        except Exception:
            import traceback
            _counter_logger.warning(
                'CategoryViewSet.list annotated path failed; '
                'falling back to plain list: %s',
                traceback.format_exc(),
            )
            qs = Category.objects.all().order_by('name_en')
            serializer = self.get_serializer(qs, many=True)
            return Response(serializer.data)


class PublicCategoryViewSet(viewsets.ReadOnlyModelViewSet):
    """
    Public, unauthenticated category list for the storefront.
    Only shows categories that have at least one active product.
    """
    serializer_class = CategorySerializer
    permission_classes = [AllowAny]
    authentication_classes = []

    def get_queryset(self):
        return (
            Category.objects
            .annotate(
                product_count=Count(
                    'products',
                    filter=Q(products__is_active=True),
                    distinct=True,
                ),
            )
            .filter(product_count__gte=1)
            .order_by('?')
        )


class AdminCategoryViewSet(viewsets.ModelViewSet):
    """
    Admin / catalog-manager category management — full CRUD.

    Separate from the public `CategoryViewSet` (which disables auth for
    performance) so writes are always authenticated: only ADMIN-role staff,
    superusers, and CATALOG_MANAGERs may create, edit, or delete categories.
    Mounted at `/api/admin/categories/`.
    """
    serializer_class = AdminCategorySerializer
    permission_classes = [IsAuthenticated, IsAdminOrCatalogManager]
    parser_classes = (MultiPartParser, FormParser, JSONParser)
    pagination_class = None

    def get_queryset(self):
        return (
            Category.objects
            .annotate(product_count=Count('products', distinct=True))
            .order_by('name_en')
        )

    def perform_destroy(self, instance):
        # Products point at the category via SET_NULL, so deleting a category
        # simply un-categorises its products rather than cascading — safe, but
        # block it when products are still attached so an admin doesn't wipe a
        # category out from under a live catalogue by accident.
        if instance.products.exists():
            from rest_framework.exceptions import ValidationError
            raise ValidationError(
                {'detail': 'This category still has products. Move or delete '
                           'them first, then delete the category.'}
            )
        instance.delete()


class ProductViewSet(viewsets.ModelViewSet):
    """
    Vendors can manage their own products.
    Public can list/retrieve active products.
    Filter by category, vendor/shop, etc.
    """
    queryset = Product.objects.filter(is_active=True).select_related(
        'vendor', 'vendor__vendor_profile', 'category'
    ).prefetch_related('images')
    serializer_class = ProductSerializer
    permission_classes = [AllowAny]
    parser_classes = (MultiPartParser, FormParser, JSONParser)

    def get_serializer_class(self):
        """Lean, annotation-backed serializer for every card grid.

        `home_categories` and `popular` render the same product card as the
        list/feed grids, but were left on the full serializer when those two
        were converted. That is what made the home page slow: the nested
        VendorProfileSerializer runs ~9 queries per product and ships a 4.4 KB
        profile with each card, so 168 cards cost ~1,500 queries and a 1.08 MB
        payload — 13.9 s on a cold cache, measured against production.

        Detail and write paths keep the full ProductSerializer — the product
        page still renders vendor_rating, completed_orders and top_products.
        """
        if self.action in ('list', 'feed', 'home_categories', 'popular'):
            return ProductListSerializer
        return ProductSerializer
    filter_backends = [DjangoFilterBackend, filters.SearchFilter]
    filterset_class = ProductFilter
    search_fields = ['name_en', 'name_rw', 'description_en', 'description_rw']

    def get_authenticators(self):
        """
        Always run JWT authentication so that authenticated vendors can see
        their own products. AllowAny permission means unauthenticated users
        still get through; we just need request.user to be populated when
        a token IS present (e.g. vendor visiting their own product page).
        """
        return super().get_authenticators()

    def get_permissions(self):
        """Allow public access to list/retrieve, require auth + ownership for writes."""
        if self.action in ('record_view', 'increment_view'):
            return [AllowAny()]
        if self.request.method == 'GET':
            return [AllowAny()]
        return [IsAuthenticated(), IsOwnerOrReadOnly()]

    @property
    def pagination_class(self):
        user = getattr(self.request, 'user', None)
        if user and user.is_authenticated and (
            user.is_superuser or getattr(user, 'role', '') in {'ADMIN', 'CATALOG_MANAGER'}
        ):
            return AdminPagination
        return FlexiblePageNumberPagination

    def get_queryset(self):
        try:
            # ── BOLA guard ────────────────────────────────────────────────
            # For mutating actions, narrow the queryset to the requesting
            # user's own products so that get_object() returns 404 for any
            # product they don't own — guessing a foreign product ID never
            # resolves to a writable object.
            if self.action in ('update', 'partial_update', 'destroy'):
                user = getattr(self.request, 'user', None)
                if not (user and user.is_authenticated):
                    return Product.objects.none()
                _write_qs = Product.objects.select_related(
                    'vendor', 'vendor__vendor_profile', 'category'
                ).prefetch_related('images')
                if user.is_superuser or getattr(user, 'role', '') in {'ADMIN', 'CATALOG_MANAGER'}:
                    return _write_qs
                return _write_qs.filter(vendor=user)

            queryset = _optimize_product_read_qs(Product.objects.all())
            if self.action == 'list':
                queryset = _annotate_product_card_aggregates(queryset)
            user = getattr(self.request, 'user', None)

            # ADMIN and CATALOG_MANAGER see ALL products regardless of shop visibility
            if user and user.is_authenticated and (
                user.is_superuser or getattr(user, 'role', '') in {'ADMIN', 'CATALOG_MANAGER'}
            ):
                return self._apply_random_ordering(queryset)

            # Vendors see all their own products + active products from visible shops.
            # The public portion still enforces shop visibility so expired-shop
            # products don't bleed through to authenticated vendor sessions.
            #
            # NOTE: we deliberately do NOT join `images__isnull=False` here even
            # for the public-other-vendors clause. The image hiding is now an
            # EXPLICIT opt-in via `?require_images=true` (see below) so a
            # cookie-auth glitch can never accidentally hide a vendor's own
            # imageless products from their dashboard.
            if user and user.is_authenticated and user.role == 'VENDOR':
                visible_vendor_ids = VendorProfile.objects.filter(_visible_shop_q(self.request)).values('user_id')
                queryset = queryset.filter(
                    models.Q(vendor=user)
                    | models.Q(is_active=True, vendor_id__in=visible_vendor_ids)
                ).distinct()
                queryset = self._maybe_filter_imageless(queryset)
                return self._apply_random_ordering(queryset)

            # Everyone else sees only active products from vendors with visible shops
            queryset = queryset.filter(is_active=True)

            # Filter products to only show those from vendors with a publicly visible shop.
            # Uses a SQL subquery (not a Python list) to avoid a second round-trip.
            # ?approved_only=true (mobile app) drops the 24h-trial vendors, leaving
            # only admin-approved vendors' products.
            visible_vendor_ids = VendorProfile.objects.filter(_visible_shop_q(self.request)).values('user_id')
            queryset = queryset.filter(vendor_id__in=visible_vendor_ids)

            queryset = self._maybe_filter_imageless(queryset)

            return self._apply_random_ordering(queryset)
        except Exception:
            # Log traceback for debugging and return empty queryset to avoid 500
            import traceback
            tb = traceback.format_exc()
            try:
                with open('backend_error_tracebacks.log', 'a', encoding='utf-8') as f:
                    f.write('\n--- ProductViewSet.get_queryset exception ---\n')
                    f.write(tb)
            except Exception:
                pass
            return Product.objects.none()
    
    # Filter query-param names that, when absent, mean "no specific filter applied".
    _FILTER_PARAMS = frozenset({
        'category', 'vendor', 'search', 'min_price', 'max_price',
        'province', 'district', 'sector',
    })

    def _maybe_filter_imageless(self, queryset):
        """
        Drop products without any images IF AND ONLY IF the caller passed
        `?require_images=true`.

        Why explicit instead of role-inferred:
            The previous version filtered imageless products for any caller
            the backend couldn't identify as ADMIN / CATALOG_MANAGER /
            VENDOR. That meant a vendor whose cookie-auth happened to fail
            (cleared cookies, SameSite drift, mismatched session) saw their
            own imageless products vanish from the dashboard — and the
            admin dashboard would have done the same if its Authorization
            header had been stripped for any reason.

            With an explicit opt-in, the customer-facing storefront pages
            (/products, /shop/<id>, /@<handle>) pass require_images=true and
            get the clean view. Every dashboard fetch — vendor, admin,
            catalog-manager — simply omits the param and sees every product
            regardless of authentication state.

        Only applied to the list action so direct deep links to a product
        (`/products/<id>`) keep working while a vendor is mid-upload.
        """
        if self.action != 'list':
            return queryset
        flag = (self.request.query_params.get('require_images') or '').strip().lower()
        if flag in ('1', 'true', 'yes'):
            return queryset.filter(images__isnull=False).distinct()
        return queryset

    def _apply_random_ordering(self, queryset):
        """
        Apply ordering from ?ordering= param.

        When no explicit ordering AND no search/filter params are present,
        PREMIUM-tier vendors with an active subscription are boosted to the
        top of the default list via a Case/When annotation.
        """
        from django.db.models import Value as V

        ordering = self.request.query_params.get('ordering', None)
        if ordering == 'random':
            return queryset.order_by('?')
        _ALLOWED = {'price', '-price', 'created_at', '-created_at'}
        if ordering in _ALLOWED:
            return queryset.order_by(ordering)

        # Default path — apply PREMIUM boost when no filters are active
        has_filters = bool(self._FILTER_PARAMS & set(self.request.query_params.keys()))
        if not has_filters:
            today = dj_timezone.now().date()
            premium_vendor_ids = VendorProfile.objects.filter(
                vendor_tier='PREMIUM',
                is_approved=True,
                subscription_expiry__isnull=False,
                subscription_expiry__gte=today,
            ).values('user_id')
            queryset = queryset.annotate(
                _boost=Case(
                    When(vendor_id__in=premium_vendor_ids, then=V(1)),
                    default=V(0),
                    output_field=IntegerField(),
                )
            ).order_by('-_boost', '-created_at')
            return queryset

        return queryset.order_by('-created_at')

    def perform_create(self, serializer):
        vendor_id = self.request.data.get('vendor')
        user = self.request.user
        can_assign = user.is_superuser or getattr(user, 'role', '') in {'ADMIN', 'CATALOG_MANAGER'}
        if vendor_id and can_assign:
            User = get_user_model()
            vendor_user = get_object_or_404(User, id=int(vendor_id))
            serializer.save(vendor=vendor_user)
        else:
            serializer.save()

    def retrieve(self, request, *args, **kwargs):
        """GET /api/products/<id>/ — return the product, NEVER touch the DB
        write path.

        view_count used to be bumped here, but `_safe_counter_bump` only
        catches OperationalError — under MySQL pressure the UPDATE just
        *hangs* (no exception raised) until gunicorn kills the worker
        on its 30-second timeout. That cascaded into 500s and CORS-
        masked errors in production. The bump now lives ONLY in the
        dedicated POST /api/products/<id>/increment-view/ endpoint,
        which the frontend already calls separately fire-and-forget.
        """
        return super().retrieve(request, *args, **kwargs)

    def perform_update(self, serializer):
        # Don't pass vendor here; the serializer.update() method handles it
        serializer.save()

    def _do_increment_view(self, pk):
        # Best-effort — a lock timeout returns 200 with a "skipped" hint
        # rather than 500ing the call. Use the existence check on the row
        # only when the bump actually ran.
        ok = _safe_counter_bump(Product, 'view_count', pk=pk, is_active=True)
        if ok:
            # If the row didn't exist, the counter bump returned True with
            # zero rows updated — distinguish via a quick existence probe.
            if not Product.objects.filter(pk=pk, is_active=True).exists():
                return Response({'detail': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)
            return Response({'detail': 'View recorded.'}, status=status.HTTP_200_OK)
        return Response({'detail': 'View recorded (counter skipped).'}, status=status.HTTP_200_OK)

    @action(
        detail=False,
        methods=['post'],
        permission_classes=[IsAuthenticated, IsAdminOrCatalogManager],
        url_path='bulk-action',
    )
    def bulk_action(self, request):
        """
        POST /api/products/bulk-action/  (ADMIN / CATALOG_MANAGER only)

        Batch operations over a set of product ids. Body:
            {
              "action": "delete|activate|deactivate|move|copy|
                         set_wholesale|set_retail|set_min_order|set_category",
              "ids": [1, 2, 3],
              "target_vendor_id": <User.id>,    # move / copy
              "minimum_order_quantity": <int>,  # set_min_order / set_wholesale
              "category": <slug|id>             # set_category
            }

        Returns { "action", "affected": <int>, "detail": <str> }.
        """
        action_name = (request.data.get('action') or '').strip().lower()
        ids = request.data.get('ids') or []
        if not isinstance(ids, list) or not ids:
            return Response({'detail': 'No product ids provided.'},
                            status=status.HTTP_400_BAD_REQUEST)
        try:
            ids = [int(i) for i in ids]
        except (TypeError, ValueError):
            return Response({'detail': 'ids must be integers.'},
                            status=status.HTTP_400_BAD_REQUEST)

        qs = Product.objects.filter(id__in=ids)
        found = qs.count()
        if not found:
            return Response({'detail': 'No matching products found.'},
                            status=status.HTTP_404_NOT_FOUND)

        User = get_user_model()

        def _resolve_target_vendor():
            """Returns (vendor_user, error_response). Only one is non-None."""
            tid = request.data.get('target_vendor_id')
            if not tid:
                return None, Response({'detail': 'target_vendor_id is required.'},
                                      status=status.HTTP_400_BAD_REQUEST)
            try:
                vendor_user = User.objects.get(id=int(tid))
            except (User.DoesNotExist, TypeError, ValueError):
                return None, Response({'detail': 'Target store not found.'},
                                      status=status.HTTP_404_NOT_FOUND)
            if not VendorProfile.objects.filter(user_id=vendor_user.id).exists():
                return None, Response({'detail': 'Target user has no shop.'},
                                      status=status.HTTP_400_BAD_REQUEST)
            return vendor_user, None

        try:
            with transaction.atomic():
                if action_name == 'delete':
                    qs.delete()
                    affected, detail = found, f'{found} product(s) deleted.'

                elif action_name == 'activate':
                    affected = qs.update(is_active=True)
                    detail = f'{affected} product(s) activated.'

                elif action_name == 'deactivate':
                    affected = qs.update(is_active=False)
                    detail = f'{affected} product(s) deactivated.'

                elif action_name == 'set_retail':
                    affected = qs.update(minimum_order_quantity=1)
                    detail = f'{affected} product(s) set to retail.'

                elif action_name in ('set_wholesale', 'set_min_order'):
                    raw = request.data.get('minimum_order_quantity')
                    default = 2 if action_name == 'set_wholesale' else 1
                    try:
                        moq = int(raw) if raw not in (None, '') else default
                    except (TypeError, ValueError):
                        return Response({'detail': 'minimum_order_quantity must be an integer.'},
                                        status=status.HTTP_400_BAD_REQUEST)
                    if moq < 1:
                        return Response({'detail': 'minimum_order_quantity must be >= 1.'},
                                        status=status.HTTP_400_BAD_REQUEST)
                    if action_name == 'set_wholesale':
                        moq = max(2, moq)  # wholesale must be a bulk quantity
                    affected = qs.update(minimum_order_quantity=moq)
                    detail = f'{affected} product(s) updated (min order = {moq}).'

                elif action_name == 'set_category':
                    cat_val = request.data.get('category')
                    category = None
                    if cat_val not in (None, '', 'ALL'):
                        if str(cat_val).isdigit():
                            category = Category.objects.filter(id=int(cat_val)).first()
                        else:
                            category = Category.objects.filter(slug=cat_val).first()
                    if category is None:
                        return Response({'detail': 'Category not found.'},
                                        status=status.HTTP_404_NOT_FOUND)
                    affected = qs.update(category=category)
                    detail = f'{affected} product(s) moved to {category.name_en}.'

                elif action_name == 'move':
                    vendor_user, err = _resolve_target_vendor()
                    if err:
                        return err
                    affected = qs.update(vendor=vendor_user)
                    detail = f'{affected} product(s) moved to another store.'

                elif action_name == 'copy':
                    vendor_user, err = _resolve_target_vendor()
                    if err:
                        return err
                    copied = 0
                    for orig in qs.prefetch_related('images'):
                        images = list(orig.images.all())
                        orig.pk = None
                        orig.id = None
                        orig._state.adding = True
                        orig.vendor = vendor_user
                        orig.view_count = 0
                        orig.like_count = 0
                        orig.embedding = None
                        orig.embedding_updated_at = None
                        orig.save()
                        # Re-point the same stored files at the new rows — no
                        # re-upload; both products reference the same media key.
                        ProductImage.objects.bulk_create([
                            ProductImage(product=orig, image=img.image, is_main=img.is_main)
                            for img in images
                        ])
                        copied += 1
                    affected = copied
                    detail = f'{copied} product(s) copied to another store.'

                else:
                    return Response({'detail': f'Unknown action: {action_name}'},
                                    status=status.HTTP_400_BAD_REQUEST)
        except Exception as exc:
            return Response({'detail': f'Bulk action failed: {exc}'},
                            status=status.HTTP_400_BAD_REQUEST)

        return Response({'action': action_name, 'affected': affected, 'detail': detail})

    @action(
        detail=True,
        methods=['post'],
        permission_classes=[AllowAny],
        authentication_classes=[],
        url_path='increment-view',
    )
    def increment_view(self, request, pk=None):
        """POST /api/products/<pk>/increment-view/"""
        return self._do_increment_view(pk)

    @action(
        detail=True,
        methods=['post'],
        permission_classes=[AllowAny],
        authentication_classes=[],
        url_path='view',
    )
    def record_view(self, request, pk=None):
        """POST /api/products/<pk>/view/ — legacy alias for increment-view."""
        return self._do_increment_view(pk)

    @action(detail=False, methods=['get'], permission_classes=[AllowAny],
            authentication_classes=[], url_path='popular')
    def popular(self, request):
        """GET /api/products/popular/ — top 10 most-viewed active products.

        Same lesson as CategoryViewSet: joining Product → User →
        VendorProfile with a duplicated visibility Q produced a 30 s+
        query that gunicorn killed, surfacing as a 500. Switch to a
        VendorProfile subquery so the SQL touches Product alone, cache
        the result for 5 minutes, and fall back to an empty list on
        any unexpected exception so the homepage never breaks.
        """
        approved_only = _wants_approved_only(request)
        _CACHE_KEY = 'products_popular_v2' + ('_approved' if approved_only else '')
        _CACHE_TTL = 300  # 5 minutes

        cached = cache.get(_CACHE_KEY)
        if cached is not None:
            return Response(cached)

        try:
            visible_vendor_ids = VendorProfile.objects.filter(
                _approved_only_shop_q() if approved_only else _public_shop_q()
            ).values('user_id')
            top_ids = list(
                Product.objects
                .filter(is_active=True, vendor_id__in=visible_vendor_ids, images__isnull=False)
                .distinct()
                .order_by('-view_count')
                .values_list('id', flat=True)[:50]
            )
            products = _annotate_product_card_aggregates(
                _optimize_product_read_qs(Product.objects.filter(id__in=top_ids))
            )
            # Sort the 50 candidates in Python — no ORDER BY RAND() filesort.
            products = list(products)
            random.shuffle(products)
            products = products[:10]
            serializer = self.get_serializer(products, many=True)
            payload = serializer.data
            try:
                cache.set(_CACHE_KEY, payload, _CACHE_TTL)
            except Exception:
                pass
            return Response(payload)
        except Exception:
            import traceback
            _counter_logger.warning(
                'ProductViewSet.popular failed; returning empty list: %s',
                traceback.format_exc(),
            )
            return Response([])

    @action(detail=False, methods=['get'], permission_classes=[AllowAny],
            authentication_classes=[], url_path='home-categories')
    def home_categories(self, request):
        """GET /api/products/home-categories/

        Returns per-category product rows for the home page.
        Only products from currently active (non-expired) shops are included.
        Each category row contains up to 8 randomly selected products.
        Every category with at least 5 eligible products is returned, ordered
        by pool size (largest first). Cached for 5 minutes.

        Implementation mirrors the `popular` action's proven two-step pattern
        (lightweight ID/aggregate queries first, then a single bounded
        select_related fetch) to avoid the heavy DISTINCT + multi-join +
        ORDER BY query that times out under gunicorn on the production DB.
        """
        approved_only = _wants_approved_only(request)
        _CACHE_KEY = 'products_home_categories_v5' + ('_approved' if approved_only else '')
        _CACHE_TTL = 300
        _MIN_PRODUCTS = 5   # a category needs at least this many items to appear
        _ROW_SIZE = 8       # products shown per category row

        cached = cache.get(_CACHE_KEY)
        if cached is not None:
            return Response(cached)

        try:
            from django.db.models import Count

            # VendorProfile subquery (not a Python list) so the heavy work
            # touches Product alone — same lesson as the `popular` action.
            # ?approved_only=true (mobile app) excludes 24h-trial vendors.
            visible_vendor_ids = VendorProfile.objects.filter(
                _approved_only_shop_q() if approved_only else _public_shop_q()
            ).values('user_id')

            # ── Step 1: find eligible categories (lightweight GROUP BY) ──────
            # COUNT(distinct id) defuses the images-join fan-out. No
            # select_related joins here, so this stays a single fast query.
            eligible = (
                Product.objects
                .filter(
                    is_active=True,
                    vendor_id__in=visible_vendor_ids,
                    images__isnull=False,
                    category__isnull=False,
                )
                .values('category')
                .annotate(n=Count('id', distinct=True))
                .filter(n__gte=_MIN_PRODUCTS)
                .order_by('-n')
            )
            cat_counts = [(row['category'], row['n']) for row in eligible]

            if not cat_counts:
                cache.set(_CACHE_KEY, [], _CACHE_TTL)
                return Response([])

            eligible_cat_ids = [cid for cid, _ in cat_counts]

            # ── Step 2: lightweight (id, category_id) rows, view-sorted ──────
            # .values() keeps this off the multi-table join path; DISTINCT
            # collapses the per-image duplicates. view_count is selected so
            # MySQL accepts the ORDER BY under DISTINCT.
            id_rows = list(
                Product.objects
                .filter(
                    is_active=True,
                    vendor_id__in=visible_vendor_ids,
                    images__isnull=False,
                    category_id__in=eligible_cat_ids,
                )
                .order_by('-view_count')
                .values('id', 'category_id', 'view_count')
                .distinct()
            )

            # Group product IDs per category, then randomly sample a row's worth.
            from collections import defaultdict
            ids_by_cat = defaultdict(list)
            for row in id_rows:
                ids_by_cat[row['category_id']].append(row['id'])

            sampled_ids = []
            sample_by_cat = {}
            for cid in eligible_cat_ids:
                pool = ids_by_cat.get(cid, [])
                if len(pool) < _MIN_PRODUCTS:
                    continue
                picks = random.sample(pool, min(_ROW_SIZE, len(pool)))
                sample_by_cat[cid] = picks
                sampled_ids.extend(picks)

            if not sampled_ids:
                cache.set(_CACHE_KEY, [], _CACHE_TTL)
                return Response([])

            # ── Step 3: load the bounded set of full objects (like `popular`) ─
            # Same read path as the list grid: _optimize_product_read_qs adds
            # the eight nested collections ProductSerializer walks (specs,
            # highlights, variants, packages, faqs, portfolio, …) and defers
            # the 9 KB `embedding` column, while the aggregate annotations keep
            # rating / review_count / sold_count out of per-row queries.
            # Hand-rolling `prefetch_related('images')` here is what left this
            # endpoint at ~7 queries per card.
            products = _annotate_product_card_aggregates(
                _optimize_product_read_qs(Product.objects.filter(id__in=sampled_ids))
            )
            id_to_product = {p.id: p for p in products}

            count_by_cat = dict(cat_counts)
            cat_objs = {c.id: c for c in Category.objects.filter(id__in=eligible_cat_ids)}

            result = []
            for cid in eligible_cat_ids:
                picks = sample_by_cat.get(cid)
                cat = cat_objs.get(cid)
                if not picks or cat is None:
                    continue
                sample = [id_to_product[i] for i in picks if i in id_to_product]
                if not sample:
                    continue
                result.append({
                    'category_id': cat.id,
                    'category_name_en': cat.name_en or '',
                    'category_name_rw': cat.name_rw or '',
                    'category_slug': cat.slug or '',
                    'product_count': count_by_cat.get(cid, len(sample)),
                    'products': self.get_serializer(sample, many=True).data,
                })

            try:
                cache.set(_CACHE_KEY, result, _CACHE_TTL)
            except Exception:
                pass
            return Response(result)
        except Exception:
            import traceback
            _counter_logger.warning(
                'ProductViewSet.home_categories failed: %s',
                traceback.format_exc(),
            )
            return Response([])

    @action(
        detail=False,
        methods=['get'],
        permission_classes=[AllowAny],
        authentication_classes=[],
        throttle_classes=[ProductFeedAnonThrottle],
        url_path='feed',
    )
    def feed(self, request):
        """
        GET /api/products/feed/?page=N&page_size=N

        Stable randomized product feed for infinite scroll. Product order is
        determined once per day via a seeded shuffle and cached, so the same
        item is never shown twice across consecutive page calls on the same day.

        New products added during the day do not appear until the cache
        refreshes at midnight (next cache miss). This is an intentional
        trade-off to avoid per-request ORDER BY RAND() file-sorts.
        """
        today = dj_timezone.now().date()
        cache_key = f'products:feed:ids:{today.isoformat()}'

        ids = cache.get(cache_key)
        if ids is None:
            visible_vendor_ids = VendorProfile.objects.filter(
                _public_shop_q()
            ).values('user_id')
            ids = list(
                Product.objects
                .filter(is_active=True, vendor_id__in=visible_vendor_ids, images__isnull=False)
                .distinct()
                .values_list('id', flat=True)
            )
            random.Random(int(today.strftime('%Y%m%d'))).shuffle(ids)
            cache.set(cache_key, ids, 60 * 60 * 24)

        paginator = InfiniteScrollPagination()
        page_ids = paginator.paginate_queryset(ids, request, view=self)

        preserved_order = Case(
            *[When(pk=pk, then=pos) for pos, pk in enumerate(page_ids)],
            output_field=IntegerField(),
        )
        # Re-enforce shop visibility at materialization time. The ID list is
        # cached for 24h, so a shop that expires mid-day would otherwise keep
        # bleeding its products into the feed until the cache rolls over at
        # midnight. This guard guarantees expired-shop products never render.
        live_visible_vendor_ids = VendorProfile.objects.filter(
            _public_shop_q()
        ).values('user_id')
        products = _annotate_product_card_aggregates(
            _optimize_product_read_qs(
                Product.objects.filter(
                    id__in=page_ids,
                    is_active=True,
                    vendor_id__in=live_visible_vendor_ids,
                )
            )
        ).order_by(preserved_order)

        serializer = self.get_serializer(products, many=True)
        return paginator.get_paginated_response(serializer.data)


class ProductCommentsView(generics.GenericAPIView):
    serializer_class = ProductCommentSerializer
    permission_classes = [AllowAny]
    throttle_classes = [AnonRateThrottle, UserRateThrottle]

    def get_product(self, product_id):
        return get_object_or_404(Product, pk=product_id, is_active=True)

    def get(self, request, product_id):
        product = self.get_product(product_id)
        comments = (
            ProductComment.objects
            .filter(product=product, parent__isnull=True)
            .prefetch_related('replies')
        )
        serializer = ProductCommentSerializer(comments, many=True)
        return Response(serializer.data)

    def post(self, request, product_id):
        product = self.get_product(product_id)
        content = (request.data.get('content') or '').strip()
        parent_id = request.data.get('parent_id')

        if not content:
            return Response({'content': 'This field is required.'}, status=status.HTTP_400_BAD_REQUEST)

        parent = None
        if parent_id:
            try:
                parent = ProductComment.objects.get(pk=parent_id, product=product)
            except ProductComment.DoesNotExist:
                return Response({'parent_id': 'Invalid parent comment.'}, status=status.HTTP_400_BAD_REQUEST)

        if request.user.is_authenticated:
            user = request.user
            author_name = request.user.get_full_name() or request.user.username
        else:
            user = None
            author_name = 'Anonymous'

        comment = ProductComment.objects.create(
            product=product,
            user=user,
            author_name=author_name,
            content=content,
            parent=parent,
        )
        serializer = ProductCommentSerializer(comment)
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class ReviewListCreateView(generics.ListCreateAPIView):
    serializer_class = ReviewSerializer

    def get_permissions(self):
        if self.request.method == 'GET':
            return [AllowAny()]
        return [IsAuthenticated()]

    def get_queryset(self):
        product_id = self.kwargs['product_id']
        return Review.objects.filter(product_id=product_id).select_related('user').order_by('-created_at')

    def list(self, request, *args, **kwargs):
        from django.db.models import Avg, Count
        qs = self.get_queryset()

        # Aggregate in one query: average + per-star counts
        agg = qs.aggregate(
            average=Avg('rating'),
            total=Count('id'),
            star5=Count('id', filter=Q(rating=5)),
            star4=Count('id', filter=Q(rating=4)),
            star3=Count('id', filter=Q(rating=3)),
            star2=Count('id', filter=Q(rating=2)),
            star1=Count('id', filter=Q(rating=1)),
        )
        total = agg['total'] or 0

        def pct(n):
            return round(n / total * 100) if total else 0

        summary = {
            'average_rating': round(agg['average'], 1) if agg['average'] else 0,
            'total_reviews': total,
            'distribution': {
                5: {'count': agg['star5'], 'percentage': pct(agg['star5'])},
                4: {'count': agg['star4'], 'percentage': pct(agg['star4'])},
                3: {'count': agg['star3'], 'percentage': pct(agg['star3'])},
                2: {'count': agg['star2'], 'percentage': pct(agg['star2'])},
                1: {'count': agg['star1'], 'percentage': pct(agg['star1'])},
            },
        }

        serializer = self.get_serializer(qs, many=True)
        return Response({'summary': summary, 'reviews': serializer.data})

    def perform_create(self, serializer):
        product = get_object_or_404(Product, pk=self.kwargs['product_id'], is_active=True)
        if Review.objects.filter(product=product, user=self.request.user).exists():
            from rest_framework.exceptions import ValidationError
            raise ValidationError({'detail': 'You have already reviewed this product.'})
        serializer.save(product=product, user=self.request.user)


class VendorReviewListCreateView(generics.ListCreateAPIView):
    """GET/POST /api/shops/<pk>/reviews/ — reviews of a *shop* (VendorProfile).

    `pk` is the VendorProfile id (the same shop id used by /api/shops/<pk>/ and
    the reports endpoint) — NOT the vendor's User id. GET is public and returns
    a rating summary + the review list; POST requires auth and allows one review
    per user per shop. A vendor cannot review their own shop.
    """
    serializer_class = VendorReviewSerializer

    def get_permissions(self):
        if self.request.method == 'GET':
            return [AllowAny()]
        return [IsAuthenticated()]

    def get_queryset(self):
        return (VendorReview.objects
                .filter(vendor_id=self.kwargs['pk'])
                .select_related('user')
                .order_by('-created_at'))

    def list(self, request, *args, **kwargs):
        from django.db.models import Avg, Count
        qs = self.get_queryset()

        agg = qs.aggregate(
            average=Avg('rating'),
            total=Count('id'),
            star5=Count('id', filter=Q(rating=5)),
            star4=Count('id', filter=Q(rating=4)),
            star3=Count('id', filter=Q(rating=3)),
            star2=Count('id', filter=Q(rating=2)),
            star1=Count('id', filter=Q(rating=1)),
        )
        total = agg['total'] or 0

        def pct(n):
            return round(n / total * 100) if total else 0

        summary = {
            'average_rating': round(agg['average'], 1) if agg['average'] else 0,
            'total_reviews': total,
            'distribution': {
                5: {'count': agg['star5'], 'percentage': pct(agg['star5'])},
                4: {'count': agg['star4'], 'percentage': pct(agg['star4'])},
                3: {'count': agg['star3'], 'percentage': pct(agg['star3'])},
                2: {'count': agg['star2'], 'percentage': pct(agg['star2'])},
                1: {'count': agg['star1'], 'percentage': pct(agg['star1'])},
            },
        }

        serializer = self.get_serializer(qs, many=True)
        return Response({'summary': summary, 'reviews': serializer.data})

    def perform_create(self, serializer):
        from rest_framework.exceptions import ValidationError
        vendor = get_object_or_404(VendorProfile, pk=self.kwargs['pk'])
        if vendor.user_id == self.request.user.id:
            raise ValidationError({'detail': 'You cannot review your own shop.'})
        if VendorReview.objects.filter(vendor=vendor, user=self.request.user).exists():
            raise ValidationError({'detail': 'You have already reviewed this shop.'})
        serializer.save(vendor=vendor, user=self.request.user)


from rest_framework.decorators import api_view, authentication_classes, permission_classes as drf_permission_classes

@api_view(['GET'])
@authentication_classes([])
@drf_permission_classes([AllowAny])
def sitemap_data(request):
    """
    GET /api/seo/sitemap-data/

    Public, unauthenticated endpoint for the Next.js sitemap generator.
    Returns the minimal set of identifiers and dates that Google needs to
    build <url> entries — no descriptions, images, or pricing.

    Shops:  id, handle, last_modified (= VendorProfile.created_at)
    Products: id, slug, last_modified (= Product.updated_at)

    Only publicly visible shops / active products are included so Google
    never indexes pages that would return 404 or "unavailable".
    """
    visible_shop_qs = VendorProfile.objects.filter(_public_shop_q())

    shops = list(
        visible_shop_qs.values('id', 'handle', last_modified=models.F('created_at'))
    )

    visible_vendor_ids = visible_shop_qs.values('user_id')
    products = list(
        Product.objects
        .filter(is_active=True, vendor_id__in=visible_vendor_ids)
        .values('id', 'updated_at')
        .order_by()          # strip default ordering so no filesort on large tables
    )
    # Rename updated_at → last_modified for sitemap convention consistency
    for p in products:
        p['last_modified'] = p.pop('updated_at')

    return Response({'shops': shops, 'products': products})


# ─── CSV bulk product upload ─────────────────────────────────────────────── #

import csv
import io
import json as _json

from django.db import transaction as _transaction
from rest_framework.decorators import api_view, permission_classes as _perm_classes
from users.permissions import IsAdminRole


# CSV columns the parser knows about. Anything not in this list is ignored.
# Keep this in sync with the frontend's column-hint UI and the downloadable
# template — both should match exactly so admins never see a column they
# can't actually use.
# Only `name_en` and `price` are strictly required to import a row. The
# other "required-looking" columns (`name_rw`, `category_id`) are accepted
# in either of their canonical or convenience forms — see the per-row
# validation below for the actual policy.
_REQUIRED_HEADERS = {'name_en', 'price'}

_SCALAR_TEXT_FIELDS = (
    'name_en', 'name_rw',
    'description_en', 'description_rw',
    'tagline_en', 'tagline_rw',
    'service_type_en', 'service_type_rw',
    'about_en', 'about_rw',
    'service_location', 'video_url',
)

_PIPE_LIST_FIELDS = ('highlights', 'languages')
_JSON_LIST_FIELDS = ('specs', 'variants', 'packages', 'faqs', 'portfolio')


def _parse_bool(val, default=True):
    """Permissive bool parser — accepts truthy/falsy strings, falls back to default."""
    if val is None:
        return default
    s = str(val).strip().lower()
    if s == '':
        return default
    if s in ('true', '1', 'yes', 'y', 't'):
        return True
    if s in ('false', '0', 'no', 'n', 'f'):
        return False
    return default


def _clean_numeric_str(val):
    """Normalise a CSV numeric cell so Excel exports don't break parsing.

    Strips thousands separators (`,` or non-breaking space), currency
    markers (`RWF`, `RWF.`, leading/trailing spaces), and the BOM-y
    quoted-string artefacts you get from copy-paste. Returns the cleaned
    string for the caller's normal int/float parse. Empty / None → ''.
    """
    if val is None:
        return ''
    s = str(val).strip().strip('"').strip("'")
    if not s:
        return ''
    # Drop thousands separators and stray whitespace inside the number.
    # "15,000" / "15 000" / "15 000" all collapse to "15000".
    s = s.replace(',', '').replace(' ', '').replace(' ', '')
    # Some sellers paste "15000 RWF" / "RWF 15000" — strip the unit
    # so the rest of the parse succeeds. Case-insensitive.
    for unit in ('RWF', 'rwf', 'FRW', 'frw'):
        if s.endswith(unit):
            s = s[: -len(unit)].strip()
        if s.startswith(unit):
            s = s[len(unit):].strip()
    return s


def _parse_int_or_none(val):
    """Return int(val) if it parses to a non-negative int, else None.
    Tolerates thousands-separator commas and currency-unit suffixes that
    Excel/Google-Sheets exports commonly inject."""
    s = _clean_numeric_str(val)
    if s == '':
        return None
    try:
        # int() can't parse "15000.0" — fall back through float when the
        # value looks like a clean decimal whose fractional part is 0.
        if '.' in s:
            f = float(s)
            if f != int(f):
                return None
            n = int(f)
        else:
            n = int(s)
        return n if n >= 0 else None
    except ValueError:
        return None


def _parse_decimal_or_none(val):
    """Return float(val) if it parses to a non-negative number, else None.
    Same comma/whitespace/currency-unit tolerance as the int parser."""
    s = _clean_numeric_str(val)
    if s == '':
        return None
    try:
        f = float(s)
        return f if f >= 0 else None
    except ValueError:
        return None


def _parse_pipe_list(val):
    """Pipe-separated string → list of trimmed strings.
       'a | b | c' → ['a', 'b', 'c']  (whitespace tolerated)
    """
    if not val:
        return []
    return [s.strip() for s in str(val).split('|') if s.strip()]


def _parse_json_list(val, field_name):
    """JSON string → list. Empty cell → []. Anything else raises ValueError."""
    if val is None:
        return []
    s = str(val).strip()
    if s == '':
        return []
    try:
        parsed = _json.loads(s)
    except _json.JSONDecodeError as exc:
        raise ValueError(f'{field_name}: invalid JSON ({exc.msg})')
    if not isinstance(parsed, list):
        raise ValueError(f'{field_name}: must be a JSON array, got {type(parsed).__name__}')
    return parsed


def _attach_nested_rows(product, row):
    """Create the related rows (specs, highlights, ..., portfolio) for one
    product based on the CSV row. Raises ValueError on bad shapes so the
    caller can record a per-row error and skip."""
    # Pipe-separated simple-string lists
    highlights = _parse_pipe_list(row.get('highlights'))
    if highlights:
        ProductHighlight.objects.bulk_create([
            ProductHighlight(product=product, text=str(t)[:80], order=i)
            for i, t in enumerate(highlights)
        ])
    languages = _parse_pipe_list(row.get('languages'))
    if languages:
        ProductLanguage.objects.bulk_create([
            ProductLanguage(product=product, name=str(n)[:50], order=i)
            for i, n in enumerate(languages)
        ])

    # JSON-list fields with structured shape
    specs = _parse_json_list(row.get('specs'), 'specs')
    if specs:
        clean = []
        for i, sp in enumerate(specs):
            if not isinstance(sp, dict):
                continue
            label = str(sp.get('label') or '').strip()[:60]
            value = str(sp.get('value') or '').strip()[:120]
            if label and value:
                clean.append(ProductSpec(product=product, label=label, value=value, order=i))
        if clean:
            ProductSpec.objects.bulk_create(clean)

    variants = _parse_json_list(row.get('variants'), 'variants')
    allowed_variant_kinds = {'COLOR', 'STORAGE', 'SIZE'}
    if variants:
        clean = []
        for i, v in enumerate(variants):
            if not isinstance(v, dict):
                continue
            kind = str(v.get('kind') or '').strip().upper()
            label = str(v.get('label') or '').strip()[:40]
            if kind not in allowed_variant_kinds or not label:
                continue
            value = str(v.get('value') or '').strip()[:40]
            clean.append(ProductVariant(
                product=product, kind=kind, label=label, value=value, order=i,
            ))
        if clean:
            ProductVariant.objects.bulk_create(clean)

    packages = _parse_json_list(row.get('packages'), 'packages')
    for i, pkg in enumerate(packages or []):
        if not isinstance(pkg, dict):
            continue
        name = str(pkg.get('name') or '').strip()[:20]
        if not name:
            continue
        try:
            price_int = max(0, int(float(pkg.get('price') or 0)))
        except (TypeError, ValueError):
            price_int = 0
        delivery_days = _parse_int_or_none(pkg.get('delivery_days'))
        revisions = _parse_int_or_none(pkg.get('revisions'))
        sp = ServicePackage.objects.create(
            product=product, name=name, price=price_int,
            delivery_days=delivery_days, revisions=revisions, order=i,
        )
        feats = pkg.get('features') or []
        if isinstance(feats, str):
            feats = _parse_pipe_list(feats)
        if isinstance(feats, list):
            feat_rows = []
            for j, f in enumerate(feats):
                txt = str(f or '').strip()[:80]
                if txt:
                    feat_rows.append(ServicePackageFeature(package=sp, text=txt, order=j))
            if feat_rows:
                ServicePackageFeature.objects.bulk_create(feat_rows)

    faqs = _parse_json_list(row.get('faqs'), 'faqs')
    if faqs:
        clean = []
        for i, f in enumerate(faqs):
            if not isinstance(f, dict):
                continue
            q_en = str(f.get('q_en') or '').strip()[:200]
            a_en = str(f.get('a_en') or '').strip()
            q_rw = str(f.get('q_rw') or '').strip()[:200]
            a_rw = str(f.get('a_rw') or '').strip()
            if q_en or q_rw:
                clean.append(ServiceFaq(
                    product=product, q_en=q_en, a_en=a_en, q_rw=q_rw, a_rw=a_rw, order=i,
                ))
        if clean:
            ServiceFaq.objects.bulk_create(clean)

    portfolio = _parse_json_list(row.get('portfolio'), 'portfolio')
    if portfolio:
        clean = []
        for i, p in enumerate(portfolio):
            if not isinstance(p, dict):
                continue
            image_url = str(p.get('image_url') or p.get('image') or '').strip()[:500]
            if not image_url:
                continue
            clean.append(ServicePortfolioItem(
                product=product,
                image_url=image_url,
                title=str(p.get('title') or '').strip()[:120],
                subtitle=str(p.get('subtitle') or '').strip()[:200],
                order=i,
            ))
        if clean:
            ServicePortfolioItem.objects.bulk_create(clean)


@api_view(['POST'])
@_perm_classes([IsAdminRole])
def bulk_upload_products(request):
    """
    POST /api/products/bulk-upload/

    Multipart form:
        admin_vendor_id   — User.id of the vendor to assign products to
        csv_file          — CSV file (the legacy `file` key is also accepted)

    CSV columns
    -----------
    Required (per-row):
        name_en, name_rw, category_id, price

    Scalar (optional):
        description_en, description_rw
        original_price, stock, is_active
        kind                  PHYSICAL | SERVICE  (default PHYSICAL)
        tagline_en, tagline_rw
        video_url
        service_type_en, service_type_rw
        service_delivery_days, service_revisions, service_location
        about_en, about_rw

    Pipe-separated lists (optional, '|' as delimiter):
        highlights            "100% Original|1 Year Warranty"
        languages             "English|Kinyarwanda"

    JSON arrays (optional, one cell per array):
        specs                 [{"label":"RAM","value":"8GB"}]
        variants              [{"kind":"COLOR","label":"Black","value":"#000000"}]
        packages              [{"name":"Basic","price":15000,"delivery_days":2,
                               "revisions":1,"features":["1 concept","JPG"]}]
        faqs                  [{"q_en":"How long?","a_en":"2 days"}]
        portfolio             [{"image_url":"https://...","title":"Coffee Brand"}]

    Images are NOT uploaded via CSV — add them through the per-product
    edit screen after the row exists.

    Each row is processed inside its own transaction, so one bad row never
    blocks the rest of the batch. Rows with validation errors are skipped
    and reported in the `errors` array of the response.

    Returns:
        { "created": N, "skipped": N, "errors": [{"row": N, "error": "..."}] }
    """
    vendor_id = request.data.get('admin_vendor_id')
    # Accept the canonical `csv_file` key the frontend sends, plus the
    # original `file` key for backward compatibility with any older tooling.
    csv_file = request.FILES.get('csv_file') or request.FILES.get('file')

    if not vendor_id:
        return Response({'error': 'admin_vendor_id is required.'}, status=400)
    if not csv_file:
        return Response({'error': 'csv_file is required.'}, status=400)

    try:
        vendor_user = get_user_model().objects.get(pk=vendor_id)
    except get_user_model().DoesNotExist:
        return Response({'error': f'Vendor user with id {vendor_id} not found.'}, status=404)

    try:
        decoded = csv_file.read().decode('utf-8-sig')
    except UnicodeDecodeError:
        return Response({'error': 'File must be UTF-8 encoded.'}, status=400)

    reader = csv.DictReader(io.StringIO(decoded))
    if reader.fieldnames is None or not _REQUIRED_HEADERS.issubset(set(reader.fieldnames)):
        missing = _REQUIRED_HEADERS - set(reader.fieldnames or [])
        return Response(
            {'error': f'Missing required CSV columns: {", ".join(sorted(missing))}'},
            status=400,
        )

    created = 0
    skipped_blank = 0
    errors = []

    # Default category cache — looked up once when a row supplies a name
    # we haven't resolved yet. Saves a round-trip per row in big CSVs.
    _category_name_cache = {}

    def _resolve_category(row):
        """Resolve a CSV row's category from several possible columns.

        Looks (in order) at: `category_id`, `category`, `category_name`,
        `category_name_en`, `category_name_rw`. Numeric → PK lookup;
        anything else → case-insensitive name lookup against name_en /
        name_rw / name / slug. Returns (Category, None) on hit or
        (None, error_message) on miss / empty.
        """
        raw_id = (row.get('category_id') or '').strip()
        if raw_id:
            try:
                return Category.objects.get(pk=int(raw_id)), None
            except (ValueError, Category.DoesNotExist):
                pass  # fall through to name lookup using the same string

        # Try several "name" column aliases.
        for key in ('category', 'category_name', 'category_name_en', 'category_name_rw'):
            raw = (row.get(key) or '').strip()
            if not raw:
                continue
            cached = _category_name_cache.get(raw.lower())
            if cached:
                return cached, None
            # First the explicit name fields, then the slug, all
            # case-insensitive.  Order keeps the most-specific match first.
            for field in ('name_en__iexact', 'name_rw__iexact', 'name__iexact', 'slug__iexact'):
                cat = Category.objects.filter(**{field: raw}).first()
                if cat:
                    _category_name_cache[raw.lower()] = cat
                    return cat, None

        # If `category_id` was non-empty but didn't resolve, surface that
        # specifically — it's the most common Excel paste mistake.
        if raw_id:
            return None, f"category {raw_id!r} not found (use a numeric id, name_en, name_rw, or slug)"
        return None, "category is required (set category_id, category_name, or category)"

    def _row_is_blank(row):
        """True when every cell in the row is empty/whitespace."""
        if not row:
            return True
        for v in row.values():
            if v is not None and str(v).strip():
                return False
        return True

    for row_num, row in enumerate(reader, start=2):
        # ── Skip fully-empty rows (trailing blank lines from Excel etc.)
        # without counting them as errors so the admin's count matches
        # the rows they actually intended to upload.
        if _row_is_blank(row):
            skipped_blank += 1
            continue

        row_errors = []

        # name_en is required. name_rw falls back to name_en — most vendors
        # type the same name twice, and forcing them to maintain a separate
        # Kinyarwanda column was the #1 reason rows were skipped silently.
        name_en = (row.get('name_en') or '').strip()
        name_rw = (row.get('name_rw') or '').strip()
        if not name_en and not name_rw:
            row_errors.append('name_en (or name_rw) is required')
        if not name_en:
            name_en = name_rw
        if not name_rw:
            name_rw = name_en

        # Category — accept id OR name (en/rw/slug). Tries hardest before
        # rejecting the row.
        category, cat_err = _resolve_category(row)
        if cat_err and not category:
            row_errors.append(cat_err)

        # Price — required, > 0 (parser strips commas / spaces / unit).
        price = _parse_decimal_or_none(row.get('price'))
        if price is None or price <= 0:
            raw = (row.get('price') or '').strip()
            row_errors.append(
                f'price must be a positive number (got {raw!r})' if raw else 'price is required'
            )

        # kind discriminator — default PHYSICAL when missing.
        kind_raw = (row.get('kind') or 'PHYSICAL').strip().upper() or 'PHYSICAL'
        if kind_raw not in (Product.KIND_PHYSICAL, Product.KIND_SERVICE):
            row_errors.append(f'kind must be PHYSICAL or SERVICE, got {kind_raw!r}')

        if row_errors:
            errors.append({'row': row_num, 'error': '; '.join(row_errors)})
            continue

        # Build the Product. Services always get stock=0 — mirrors the
        # serializer's invariant.
        stock_val = _parse_int_or_none(row.get('stock')) or 0
        if kind_raw == Product.KIND_SERVICE:
            stock_val = 0

        product_kwargs = {
            'vendor': vendor_user,
            'category': category,
            'price': price,
            'stock': stock_val,
            'kind': kind_raw,
            'is_active': _parse_bool(row.get('is_active'), default=True),
        }
        # Text fields — empty string is the sane default for blank=True/default=''
        for f in _SCALAR_TEXT_FIELDS:
            product_kwargs[f] = (row.get(f) or '').strip()
        # Override name_* with the synthesised values from the en/rw
        # fallback dance above — important when the CSV only supplied one.
        product_kwargs['name_en'] = name_en
        product_kwargs['name_rw'] = name_rw
        # Service numeric fields — nullable, only populate for services
        if kind_raw == Product.KIND_SERVICE:
            product_kwargs['service_delivery_days'] = _parse_int_or_none(row.get('service_delivery_days'))
            product_kwargs['service_revisions']     = _parse_int_or_none(row.get('service_revisions'))
        # original_price — nullable decimal
        original_price = _parse_decimal_or_none(row.get('original_price'))
        if original_price is not None and original_price > 0:
            product_kwargs['original_price'] = original_price

        try:
            with _transaction.atomic():
                product = Product.objects.create(**product_kwargs)
                _attach_nested_rows(product, row)
            created += 1
        except ValueError as exc:
            # Bad JSON / nested shape — the transaction rolls back, no
            # half-created product survives.
            errors.append({'row': row_num, 'error': str(exc)})
        except Exception as exc:
            errors.append({'row': row_num, 'error': f'unexpected error: {exc}'})

    return Response({
        'created': created,
        # Failed rows — each entry has {row, error} so the UI can surface
        # exactly which spreadsheet line and why.
        'skipped': len(errors),
        # Empty rows the parser skipped silently (trailing blank lines from
        # Excel are normal). Reported separately so the admin can sanity-
        # check the count without seeing 30 "(blank)" error entries.
        'skipped_blank': skipped_blank,
        # Total non-empty data rows seen — equals created + skipped.
        'total_rows': created + len(errors),
        'errors': errors,
        # Hint string the frontend can echo straight into a toast. Built
        # server-side so a single source of truth describes the outcome.
        'summary': (
            f'Imported {created} of {created + len(errors)} rows'
            + (f' ({len(errors)} skipped due to errors)' if errors else '')
            + (f' — {skipped_blank} blank rows ignored' if skipped_blank else '')
        ),
    }, status=201 if created > 0 else (200 if not errors else 400))
