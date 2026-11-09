"""Storefront API — everything the premium shop-details page renders.

The public shop page (`/@handle`, `/store/<handle>`) is a headless storefront:
the frontend assumes nothing exists and renders a section only when this
endpoint returns data for it. That contract lives here.

Endpoints
─────────
``GET  /api/shops/<pk>/storefront/``           full page payload (public)
``GET  /api/shops/handle/<handle>/storefront/`` same, resolved by vanity handle
``POST /api/shops/<pk>/follow/``               toggle follow (auth)
``POST /api/shops/<pk>/newsletter/``           subscribe an email (public)
``GET/POST /api/shops/<pk>/gallery/``          list / upload gallery images
``DELETE /api/shops/<pk>/gallery/<image_pk>/`` remove one gallery image
``GET/PUT /api/shops/<pk>/storefront/content/`` owner-only bulk section editor

Section presence is reported in ``sections`` so the frontend can build its
sticky nav tabs without re-deriving emptiness rules from every collection.
"""

from datetime import time as dt_time, timedelta, timezone as dt_timezone

from django.core.cache import cache
from django.db.models import Avg, Count, F, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone

from rest_framework import status
from rest_framework.decorators import api_view, parser_classes, permission_classes
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from users.models import (
    VendorBusinessHour,
    VendorFaq,
    VendorFollower,
    VendorGalleryImage,
    VendorHighlight,
    VendorNewsletterSubscriber,
    VendorPolicy,
    VendorProfile,
    VendorPromotion,
    VendorSocialLink,
)
from users.handles import shop_url as build_shop_url
from users.serializers import VendorProfileSerializer, VendorSocialLinkSerializer
from users.storefront_serializers import (
    VendorAnnouncementSerializer,
    VendorBusinessHourSerializer,
    VendorFaqSerializer,
    VendorGalleryImageSerializer,
    VendorHighlightSerializer,
    VendorPolicySerializer,
    VendorPromotionSerializer,
    subscription_status_for,
)

from .models import Product, VendorReview
from store_templates.services import effective_template_slug

from .storefront_cache import (
    CACHE_TTL, invalidate_storefront, storefront_cache_key,
)
from .serializers import ProductListSerializer, VendorReviewSerializer

# How many items each storefront section returns in the initial payload. The
# frontend lazy-loads more from the dedicated paginated endpoints
# (/api/shops/by-shop/, /api/shops/<pk>/reviews/) as the visitor scrolls.
FEATURED_LIMIT = 8
LATEST_LIMIT = 12
# Below this many visible products, the Featured / New Arrivals rails would
# just repeat the grid sitting right under them. The grid alone is the
# storefront for a shop this small, so both rails are suppressed.
MIN_PRODUCTS_FOR_RAILS = 4
REVIEW_PREVIEW_LIMIT = 6
RELATED_STORE_LIMIT = 8
NEW_PRODUCT_DAYS = 14
LOW_STOCK_THRESHOLD = 5


# ─────────────────────────────────────────────────────────────────────────
#  Helpers
# ─────────────────────────────────────────────────────────────────────────

def _shop_queryset():
    """Shop queryset with the annotations VendorProfileSerializer expects."""
    from .views import _shop_total_views_expr
    return (
        VendorProfile.objects
        .select_related('user', 'province', 'district', 'sector', 'category')
        .prefetch_related('subscriptions', 'social_links')
        .annotate(
            product_count=Count(
                'user__products',
                filter=Q(user__products__is_active=True),
                distinct=True,
            ),
            total_views=_shop_total_views_expr(),
        )
    )


def _can_view(shop, request):
    """Owners and admins always pass; everyone else needs a visible shop."""
    user = getattr(request, 'user', None)
    if user and user.is_authenticated:
        if shop.user_id == user.pk:
            return True
        if user.is_superuser or getattr(user, 'role', None) in {'ADMIN', 'CATALOG_MANAGER'}:
            return True
    return shop.can_shop_be_visible()


def _require_owner(shop, request):
    """Return None when the caller may edit this shop, else a 403 Response."""
    user = getattr(request, 'user', None)
    if not (user and user.is_authenticated):
        return Response({'detail': 'Authentication required.'}, status=status.HTTP_401_UNAUTHORIZED)
    if shop.user_id == user.pk:
        return None
    if user.is_superuser or getattr(user, 'role', None) == 'ADMIN':
        return None
    return Response({'detail': 'You do not own this shop.'}, status=status.HTTP_403_FORBIDDEN)


def _live_promotions(shop, placement):
    """Promotions of one placement that are currently inside their window."""
    now = timezone.now()
    return [
        p for p in shop.promotions.filter(is_active=True, placement=placement)
        if (p.starts_at is None or p.starts_at <= now)
        and (p.ends_at is None or p.ends_at > now)
    ]


def _product_labels(product, best_seller_ids, trending_ids):
    """Dynamic, backend-driven card labels.

    The frontend renders whatever slugs arrive here and ignores ones it
    doesn't recognise, so new label types never require a frontend deploy.
    """
    labels = []
    if product.original_price and product.original_price > product.price:
        pct = round((1 - (product.price / product.original_price)) * 100)
        if pct > 0:
            labels.append({'kind': 'DISCOUNT', 'value': pct})
    if product.created_at and product.created_at >= timezone.now() - timedelta(days=NEW_PRODUCT_DAYS):
        labels.append({'kind': 'NEW'})
    if product.id in best_seller_ids:
        labels.append({'kind': 'BEST_SELLER'})
    elif product.id in trending_ids:
        labels.append({'kind': 'TRENDING'})
    if product.kind != Product.KIND_SERVICE and 0 < product.stock <= LOW_STOCK_THRESHOLD:
        labels.append({'kind': 'LIMITED', 'value': product.stock})
    return labels


def _serialize_products(products, request, best_seller_ids, trending_ids):
    # ProductListSerializer, not ProductSerializer: the rails render cards, and
    # the detail serializer pulls specs, highlights, languages, variants,
    # service packages and a full vendor profile for every card — six extra
    # queries per product that nothing on this page reads.
    data = ProductListSerializer(products, many=True, context={'request': request}).data
    by_id = {p.id: p for p in products}
    for row in data:
        product = by_id.get(row.get('id'))
        row['labels'] = _product_labels(product, best_seller_ids, trending_ids) if product else []
    return data


def _shop_products_qs(shop):
    """Customer-facing product queryset for this shop.

    Imageless products are excluded, matching what the storefront's paginated
    grid asks for with `?require_images=true`. Without this the Featured and
    New Arrivals rails would surface a product mid-upload as a blank card while
    the grid below correctly hid it.
    """
    from .views import _annotate_product_card_aggregates, _optimize_product_read_qs

    # Annotated and prefetched the same way the product feed is: rating,
    # review_count and sold_count come back with the row instead of costing a
    # query each, and `embedding` (a 9 KB vector column the storefront never
    # reads) stays out of the SELECT.
    return _annotate_product_card_aggregates(
        _optimize_product_read_qs(
            Product.objects
            .filter(vendor_id=shop.user_id, is_active=True, images__isnull=False)
            .distinct()
        )
    )


# Shops are in Rwanda and vendors type Kigali wall-clock hours. The project
# runs on UTC (settings.TIME_ZONE), so "now" must be shifted before it is
# compared with them — otherwise an 08:00–18:00 shop reads as closed until
# 10:00 and open until 20:00. Rwanda is UTC+2 all year (no DST), so a fixed
# offset is exact and needs no tz database on the host.
SHOP_TZ = dt_timezone(timedelta(hours=2), 'CAT')


def _parse_hour(value):
    if not value:
        return None
    if isinstance(value, dt_time):
        return value
    try:
        return dt_time.fromisoformat(str(value))
    except ValueError:
        return None


def _window(row):
    """(opens, closes) for an open day, None for a closed or unset one."""
    if not row or row.get('is_closed'):
        return None
    opens, closes = _parse_hour(row.get('opens_at')), _parse_hour(row.get('closes_at'))
    if opens is None or closes is None:
        return None
    return opens, closes


def compute_open_now(hours, now=None):
    """Is the shop open right now, in Kigali time?

    ``hours`` is the serialised ``business_hours`` list, so this also runs on
    a cached payload — the cache would otherwise freeze the flag. Returns None
    when the vendor set no hours, or none for today (the frontend then shows
    no badge rather than a guessed "Closed").
    """
    if not hours:
        return None
    now = (now or timezone.now()).astimezone(SHOP_TZ)
    by_day = {row.get('day'): row for row in hours}
    current = now.time().replace(second=0, microsecond=0)
    today = now.weekday()

    # Still inside last night's window that crosses midnight (18:00 → 02:00)?
    yesterday = _window(by_day.get((today - 1) % 7))
    if yesterday and yesterday[1] < yesterday[0] and current < yesterday[1]:
        return True

    if today not in by_day:
        return None
    window = _window(by_day[today])
    if window is None:
        return False
    opens, closes = window
    if opens == closes:
        return True  # open around the clock
    if closes > opens:
        return opens <= current < closes
    return current >= opens  # opens tonight, closes after midnight


def _business_hours_payload(shop):
    """Weekday rows plus a derived open/closed flag for right now."""
    rows = list(shop.business_hours.all())
    if not rows:
        return [], None
    data = VendorBusinessHourSerializer(rows, many=True).data
    return data, compute_open_now(data)


def _store_categories(shop, request):
    """Categories this shop actually carries, with per-shop product counts."""
    from config.image_utils import safe_image_url
    from .models import Category

    # Counted off a clean queryset rather than _shop_products_qs(): that one
    # carries a .distinct() and a join to `images`, and the join fans a product
    # with N images into N rows. Count(distinct=True) collapses them back.
    counts = dict(
        Product.objects
        .filter(vendor_id=shop.user_id, is_active=True, images__isnull=False)
        .exclude(category__isnull=True)
        .values('category_id')
        .annotate(n=Count('id', distinct=True))
        .values_list('category_id', 'n')
    )
    if not counts:
        return []

    categories = {c.pk: c for c in Category.objects.filter(pk__in=counts.keys())}
    out = [
        {
            'id': cat_id,
            'name_en': categories[cat_id].name_en,
            'name_rw': categories[cat_id].name_rw,
            'slug': categories[cat_id].slug,
            'image': (
                safe_image_url(categories[cat_id].image, request)
                if categories[cat_id].image else None
            ),
            'product_count': n,
        }
        for cat_id, n in counts.items() if cat_id in categories
    ]
    out.sort(key=lambda row: -row['product_count'])
    return out


def _review_payload(shop, request):
    qs = VendorReview.objects.filter(vendor_id=shop.pk).select_related('user')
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
    preview = VendorReviewSerializer(
        qs.order_by('-created_at')[:REVIEW_PREVIEW_LIMIT], many=True,
        context={'request': request},
    ).data
    return {'summary': summary, 'results': preview, 'has_more': total > len(preview)}


def _related_stores(shop, request):
    """Sibling stores a visitor is likely to want next.

    Ranked by shared category first, then same district, then popularity —
    all computed from live data, never a hand-curated list.
    """
    from .views import _public_shop_q
    from config.image_utils import safe_image_url

    base = (
        VendorProfile.objects
        .filter(_public_shop_q())
        .exclude(pk=shop.pk)
        .select_related('user', 'district', 'category')
    )
    ranked = []
    seen = set()
    for qs in (
        base.filter(category_id=shop.category_id) if shop.category_id else base.none(),
        base.filter(district_id=shop.district_id) if shop.district_id else base.none(),
        base.order_by('-view_count'),
    ):
        for candidate in qs[:RELATED_STORE_LIMIT * 2]:
            if candidate.pk in seen:
                continue
            seen.add(candidate.pk)
            ranked.append(candidate)
            if len(ranked) >= RELATED_STORE_LIMIT:
                break
        if len(ranked) >= RELATED_STORE_LIMIT:
            break

    return [
        {
            'id': s.pk,
            'shop_name': s.shop_name,
            'handle': s.handle,
            'shop_url': build_shop_url(s.handle),
            'username': s.user.username if s.user_id else None,
            'profile_image': safe_image_url(s.profile_image, request) if s.profile_image else None,
            'cover_image': safe_image_url(s.cover_image, request) if s.cover_image else None,
            'category_name_en': s.category.name_en if s.category_id else None,
            'category_name_rw': s.category.name_rw if s.category_id else None,
            'district_name_en': s.district.name_en if s.district_id else None,
            'is_verified': bool(s.user.is_verified) if s.user_id else False,
            # Openness, so a client's shop card can render the same
            # open/closed treatment it uses in its own shop list. Every row
            # here already passed _public_shop_q(), so these are always an
            # open store today — but a card that defaults to "closed" when
            # the fields are missing would mark the whole rail closed, which
            # is what the mobile app hit. Both read columns already loaded:
            # no extra query.
            'is_approved': bool(s.is_approved),
            'subscription_status': subscription_status_for(s),
        }
        for s in ranked
    ]


def _stats_payload(shop, shop_data, review_summary, follower_count):
    """Statistic cards, emitted only when the underlying number is meaningful.

    Zero-value stats are dropped rather than rendered as "0" — an empty card
    grid reads as a broken page, a shorter one reads as a young shop.
    """
    candidates = [
        ('products', shop_data.get('product_count') or 0, 'BOX'),
        ('orders', shop_data.get('completed_orders') or 0, 'BAG'),
        ('followers', follower_count, 'USERS'),
        ('views', shop_data.get('total_views') or 0, 'EYE'),
        ('reviews', review_summary.get('total_reviews') or 0, 'COMMENT'),
    ]
    stats = [
        {'key': key, 'value': value, 'icon': icon}
        for key, value, icon in candidates if value
    ]

    rating = review_summary.get('average_rating') or shop_data.get('vendor_rating')
    if rating:
        stats.insert(0, {'key': 'rating', 'value': rating, 'icon': 'STAR', 'format': 'DECIMAL'})

    if shop.founded_year:
        years = max(timezone.now().year - shop.founded_year, 0)
        stats.append({
            'key': 'years_in_business', 'value': years, 'icon': 'CALENDAR',
            'since': shop.founded_year,
        })
    if shop.response_time_minutes:
        stats.append({
            'key': 'response_time', 'value': shop.response_time_minutes,
            'icon': 'CLOCK', 'format': 'MINUTES',
        })

    total_reviews = review_summary.get('total_reviews') or 0
    if total_reviews:
        dist = review_summary.get('distribution') or {}
        positive = sum((dist.get(n) or {}).get('count', 0) for n in (4, 5))
        stats.append({
            'key': 'positive_feedback',
            'value': round(positive / total_reviews * 100),
            'icon': 'THUMBS_UP', 'format': 'PERCENT',
        })
    return stats


# The public page describes a shop; it does not need the vendor's payout
# identity or tax paperwork. Checkout reads payment details for the one vendor
# being paid from GET /api/shops/<vendor_user_id>/payment-details/.
_PRIVATE_SHOP_FIELDS = ('email', 'payment_phone', 'payment_name',
                        'tin_number', 'tin_file')


def _build_storefront(shop, request):
    shop_data = VendorProfileSerializer(shop, context={'request': request}).data
    for field in _PRIVATE_SHOP_FIELDS:
        shop_data.pop(field, None)

    products_qs = _shop_products_qs(shop)
    visible_product_count = products_qs.count()
    top_viewed = list(products_qs.order_by('-view_count')[:12])
    best_seller_ids = {p.id for p in top_viewed[:3] if p.view_count}
    trending_ids = {p.id for p in top_viewed[3:8] if p.view_count}

    featured, latest = [], []
    if visible_product_count >= MIN_PRODUCTS_FOR_RAILS:
        # On a small catalogue, cap Featured at half the shop so it stays a
        # selection rather than the whole grid repeated — and so New Arrivals
        # below it still has something left to show.
        featured_limit = min(FEATURED_LIMIT, max(2, visible_product_count // 2))

        # Featured = discounted items first (they convert), topped up with the
        # most-viewed products so the strip is never half-empty.
        featured = list(
            products_qs.filter(original_price__gt=F('price')).order_by('-view_count')[:featured_limit]
        )
        seen = {p.id for p in featured}
        for candidate in top_viewed:
            if len(featured) >= featured_limit:
                break
            if candidate.id not in seen:
                featured.append(candidate)
                seen.add(candidate.id)

        # New Arrivals skips anything already in Featured — two rails stacked
        # on top of each other showing the same products reads as a bug.
        latest = [
            p for p in products_qs.order_by('-created_at')[:LATEST_LIMIT + len(seen)]
            if p.id not in seen
        ][:LATEST_LIMIT]

    reviews = _review_payload(shop, request)
    hours, open_now = _business_hours_payload(shop)
    follower_count = shop.followers.count()

    gallery = VendorGalleryImageSerializer(
        shop.gallery_images.all(), many=True, context={'request': request},
    ).data
    highlights = VendorHighlightSerializer(shop.highlights.all(), many=True).data
    faqs = VendorFaqSerializer(shop.faqs.all(), many=True).data
    policies = VendorPolicySerializer(shop.policies.all(), many=True).data
    announcements = VendorAnnouncementSerializer(
        _live_promotions(shop, VendorPromotion.PLACEMENT_ANNOUNCEMENT), many=True,
        context={'request': request},
    ).data
    banners = VendorPromotionSerializer(
        _live_promotions(shop, VendorPromotion.PLACEMENT_BANNER), many=True,
        context={'request': request},
    ).data
    social_links = VendorSocialLinkSerializer(shop.social_links.all(), many=True).data
    categories = _store_categories(shop, request)

    video = None
    if shop.video_url:
        from config.image_utils import safe_image_url
        video = {
            'url': shop.video_url,
            'title_en': shop.video_title_en,
            'title_rw': shop.video_title_rw,
            'thumbnail': (
                safe_image_url(shop.video_thumbnail, request) if shop.video_thumbnail else None
            ),
        }

    contact = {
        'phone_number': shop.phone_number or '',
        'whatsapp_number': shop.whatsapp_number or '',
        'email': shop.email_public or (shop.user.email if shop.user_id else ''),
        'website_url': shop.website_url or '',
        'booking_url': shop.booking_url or '',
        'address': shop.address or '',
    }
    location = None
    if shop.latitude is not None and shop.longitude is not None:
        location = {
            'latitude': float(shop.latitude),
            'longitude': float(shop.longitude),
            'address': shop.address or '',
        }

    payload = {
        'shop': shop_data,
        'announcements': announcements,
        'promotions': banners,
        'stats': _stats_payload(shop, shop_data, reviews['summary'], follower_count),
        'categories': categories,
        'featured_products': _serialize_products(featured, request, best_seller_ids, trending_ids),
        'latest_products': _serialize_products(latest, request, best_seller_ids, trending_ids),
        'reviews': reviews,
        'gallery': gallery,
        'video': video,
        'highlights': highlights,
        'faqs': faqs,
        'business_hours': hours,
        'open_now': open_now,
        'policies': policies,
        'contact': contact,
        'location': location,
        'social_links': social_links,
        'newsletter_enabled': bool(shop.newsletter_enabled),
        'follower_count': follower_count,
        'is_following': shop_data.get('is_following', False),
        'related_stores': _related_stores(shop, request),
    }

    # Single source of truth for "does this section render?". The frontend
    # builds its sticky nav tabs from this map instead of re-deriving the
    # emptiness rule for every section.
    payload['sections'] = {
        'announcement': bool(announcements),
        'info': bool(
            shop_data.get('description_en') or shop_data.get('description_rw')
            or contact['phone_number'] or contact['email'] or contact['address']
        ),
        'stats': bool(payload['stats']),
        'categories': len(categories) > 1,
        'featured': bool(featured),
        'latest': bool(latest),
        'promotion': bool(banners),
        'products': bool(shop_data.get('product_count')),
        'reviews': bool(reviews['summary']['total_reviews']),
        'gallery': bool(gallery),
        'video': video is not None,
        'highlights': bool(highlights),
        'faqs': bool(faqs),
        'hours': bool(hours),
        'location': bool(location or contact['address']),
        'social': bool(social_links),
        'newsletter': bool(shop.newsletter_enabled),
        'related': bool(payload['related_stores']),
        'policies': bool(policies),
    }
    return payload


# ─────────────────────────────────────────────────────────────────────────
#  Payload cache
# ─────────────────────────────────────────────────────────────────────────

def _is_following(shop, request):
    user = getattr(request, 'user', None)
    if not (user and user.is_authenticated):
        return False
    return VendorFollower.objects.filter(vendor=shop, user=user).exists()


def _storefront_payload(shop, request):
    """The page payload, served from cache when it is warm.

    Building it costs ~50 queries across twenty sections, and the result is
    identical for every visitor except one flag. So the shared part is cached
    and `is_following` — the only per-viewer value in the payload — is layered
    on afterwards. Caching it wholesale would show one signed-in visitor's
    follow state to everybody else.
    """
    key = storefront_cache_key(shop.pk)
    payload = cache.get(key)

    if payload is None:
        payload = _build_storefront(shop, request)
        payload['is_following'] = False
        if isinstance(payload.get('shop'), dict):
            payload['shop']['is_following'] = False
        cache.set(key, payload, CACHE_TTL)

    # Django's cache backends deserialise on read, so this mutates our own
    # copy rather than the cached object.
    # open_now depends on the clock, not on the shop — recompute it on every
    # read so a cached page can't keep saying "Closed" after opening time.
    payload['open_now'] = compute_open_now(payload.get('business_hours'))
    # Which website design to draw — outside the cache like open_now, so an
    # Apply or an admin assignment shows on the very next request.
    payload['template'] = effective_template_slug(shop)
    following = _is_following(shop, request)
    payload['is_following'] = following
    if isinstance(payload.get('shop'), dict):
        payload['shop']['is_following'] = following
    return payload


# ─────────────────────────────────────────────────────────────────────────
#  Public read endpoints
# ─────────────────────────────────────────────────────────────────────────

@api_view(['GET'])
@permission_classes([AllowAny])
def storefront_by_id(request, pk):
    """GET /api/shops/<pk>/storefront/"""
    shop = get_object_or_404(_shop_queryset(), pk=pk)
    if not _can_view(shop, request):
        return Response({'error': 'This shop is currently unavailable.'},
                        status=status.HTTP_404_NOT_FOUND)
    return Response(_storefront_payload(shop, request))


@api_view(['GET'])
@permission_classes([AllowAny])
def storefront_by_handle(request, handle):
    """GET /api/shops/handle/<handle>/storefront/

    Saves the frontend a round trip: the vanity URL can be resolved and the
    whole page fetched in one request.
    """
    shop = get_object_or_404(_shop_queryset(), handle__iexact=(handle or '').lstrip('@'))
    if not _can_view(shop, request):
        return Response({'error': 'This shop is currently unavailable.'},
                        status=status.HTTP_404_NOT_FOUND)
    return Response(_storefront_payload(shop, request))


# ─────────────────────────────────────────────────────────────────────────
#  Follow / newsletter
# ─────────────────────────────────────────────────────────────────────────

@api_view(['POST'])
@permission_classes([IsAuthenticated])
def toggle_follow(request, pk):
    """POST /api/shops/<pk>/follow/ — idempotent toggle.

    Returns the resulting state so the button can update without a refetch.
    A vendor cannot follow their own shop.
    """
    shop = get_object_or_404(VendorProfile, pk=pk)
    if shop.user_id == request.user.pk:
        return Response({'detail': 'You cannot follow your own shop.'},
                        status=status.HTTP_400_BAD_REQUEST)

    existing = VendorFollower.objects.filter(vendor=shop, user=request.user).first()
    if existing:
        existing.delete()
        following = False
    else:
        VendorFollower.objects.create(vendor=shop, user=request.user)
        following = True
    # follower_count is baked into the cached page.
    invalidate_storefront(shop.pk)
    return Response({'following': following, 'follower_count': shop.followers.count()})


@api_view(['POST'])
@permission_classes([AllowAny])
def newsletter_subscribe(request, pk):
    """POST /api/shops/<pk>/newsletter/  body: {"email": "..."}

    Only accepted when the vendor opted in. Re-subscribing with the same
    address is a no-op success so the UI never has to explain a duplicate.
    """
    shop = get_object_or_404(VendorProfile, pk=pk)
    if not shop.newsletter_enabled:
        return Response({'detail': 'This shop is not collecting newsletter signups.'},
                        status=status.HTTP_400_BAD_REQUEST)

    email = (request.data.get('email') or '').strip().lower()
    if not email or '@' not in email or len(email) > 254:
        return Response({'detail': 'A valid email address is required.'},
                        status=status.HTTP_400_BAD_REQUEST)

    VendorNewsletterSubscriber.objects.get_or_create(vendor=shop, email=email)
    return Response({'status': 'subscribed'}, status=status.HTTP_201_CREATED)


# ─────────────────────────────────────────────────────────────────────────
#  Owner-side editing
# ─────────────────────────────────────────────────────────────────────────

@api_view(['GET', 'POST'])
@permission_classes([AllowAny])
@parser_classes([MultiPartParser, FormParser, JSONParser])
def gallery_collection(request, pk):
    """GET (public) / POST (owner, multipart) /api/shops/<pk>/gallery/"""
    shop = get_object_or_404(VendorProfile, pk=pk)

    if request.method == 'GET':
        if not _can_view(shop, request):
            return Response({'error': 'This shop is currently unavailable.'},
                            status=status.HTTP_404_NOT_FOUND)
        return Response(VendorGalleryImageSerializer(
            shop.gallery_images.all(), many=True, context={'request': request},
        ).data)

    denied = _require_owner(shop, request)
    if denied:
        return denied

    image = request.FILES.get('image')
    if not image:
        return Response({'detail': 'An image file is required.'},
                        status=status.HTTP_400_BAD_REQUEST)

    try:
        order = int(request.data.get('order', shop.gallery_images.count()))
    except (TypeError, ValueError):
        order = shop.gallery_images.count()

    row = VendorGalleryImage.objects.create(
        vendor=shop,
        image=image,
        caption_en=(request.data.get('caption_en') or '').strip()[:140],
        caption_rw=(request.data.get('caption_rw') or '').strip()[:140],
        order=max(order, 0),
    )
    return Response(
        VendorGalleryImageSerializer(row, context={'request': request}).data,
        status=status.HTTP_201_CREATED,
    )


@api_view(['PATCH', 'DELETE'])
@permission_classes([IsAuthenticated])
def gallery_item(request, pk, image_pk):
    """PATCH / DELETE /api/shops/<pk>/gallery/<image_pk>/ — owner or admin only.

    PATCH edits the caption and ordering without re-uploading the file.
    """
    shop = get_object_or_404(VendorProfile, pk=pk)
    denied = _require_owner(shop, request)
    if denied:
        return denied
    # Scoped to this shop so an image id from another store 404s rather than
    # letting one vendor touch another's photo.
    row = get_object_or_404(VendorGalleryImage, pk=image_pk, vendor=shop)

    if request.method == 'DELETE':
        row.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    if 'caption_en' in request.data:
        row.caption_en = (request.data.get('caption_en') or '').strip()[:140]
    if 'caption_rw' in request.data:
        row.caption_rw = (request.data.get('caption_rw') or '').strip()[:140]
    if 'order' in request.data:
        try:
            row.order = max(int(request.data.get('order')), 0)
        except (TypeError, ValueError):
            return Response({'order': 'Must be a whole number.'},
                            status=status.HTTP_400_BAD_REQUEST)
    row.save()
    return Response(VendorGalleryImageSerializer(row, context={'request': request}).data)


@api_view(['POST', 'DELETE'])
@permission_classes([IsAuthenticated])
@parser_classes([MultiPartParser, FormParser, JSONParser])
def promotion_image(request, pk, promotion_pk):
    """POST / DELETE /api/shops/<pk>/promotions/<promotion_pk>/image/

    Promotion text is edited through the bulk content editor, which speaks
    JSON. The banner image needs a file upload, so it gets its own endpoint —
    and because the bulk editor syncs rows by id rather than recreating them,
    an image uploaded here survives every subsequent text save.
    """
    shop = get_object_or_404(VendorProfile, pk=pk)
    denied = _require_owner(shop, request)
    if denied:
        return denied
    promotion = get_object_or_404(VendorPromotion, pk=promotion_pk, vendor=shop)

    if request.method == 'DELETE':
        promotion.image.delete(save=True)
        return Response(status=status.HTTP_204_NO_CONTENT)

    image = request.FILES.get('image')
    if not image:
        return Response({'detail': 'An image file is required.'},
                        status=status.HTTP_400_BAD_REQUEST)
    promotion.image = image
    promotion.save(update_fields=['image'])
    return Response(
        VendorPromotionSerializer(promotion, context={'request': request}).data,
    )


# Section name → (model, serializer, allowed field names). Drives the bulk
# editor below so adding a section means adding one row here.
_CONTENT_SECTIONS = {
    'faqs': (
        VendorFaq, VendorFaqSerializer,
        ('question_en', 'answer_en', 'question_rw', 'answer_rw', 'order'),
    ),
    'highlights': (
        VendorHighlight, VendorHighlightSerializer,
        ('icon', 'title_en', 'title_rw', 'subtitle_en', 'subtitle_rw', 'order'),
    ),
    'business_hours': (
        VendorBusinessHour, VendorBusinessHourSerializer,
        ('day', 'opens_at', 'closes_at', 'is_closed'),
    ),
    'policies': (
        VendorPolicy, VendorPolicySerializer,
        ('kind', 'title_en', 'title_rw', 'body_en', 'body_rw', 'order'),
    ),
    'promotions': (
        VendorPromotion, VendorPromotionSerializer,
        ('placement', 'badge_en', 'badge_rw', 'title_en', 'title_rw',
         'subtitle_en', 'subtitle_rw', 'cta_label_en', 'cta_label_rw',
         'cta_url', 'perk_1_icon', 'perk_1_label_en', 'perk_1_label_rw',
         'perk_2_icon', 'perk_2_label_en', 'perk_2_label_rw',
         'starts_at', 'ends_at', 'is_active', 'order'),
    ),
    # The "Connect With Us" icons. Editable here for the same reason as every
    # other section: the storefront renders them, so the vendor has to be able
    # to put them there without an admin.
    'social_links': (
        VendorSocialLink, VendorSocialLinkSerializer,
        ('platform', 'url', 'label', 'order'),
    ),
}


@api_view(['GET', 'PUT'])
@permission_classes([IsAuthenticated])
def storefront_content(request, pk):
    """GET / PUT /api/shops/<pk>/storefront/content/

    Owner-only editor for the text-based storefront sections. PUT accepts any
    subset of the section keys; sections omitted from the body are left
    untouched, so a partial save can't wipe an unrelated section.

    Each section present is synced against what the vendor sent: rows carrying
    a known `id` are updated in place, rows without one are created, and rows
    the editor no longer lists are deleted. This keeps the editor's "the list
    you see is the list you save" feel while preserving primary keys — a
    delete-and-recreate would orphan the banner image uploaded against a
    promotion every time its text was edited.

    Files are NOT editable here: gallery images live at
    /api/shops/<pk>/gallery/ and promotion banners at
    /api/shops/<pk>/promotions/<id>/image/.
    """
    shop = get_object_or_404(VendorProfile, pk=pk)
    denied = _require_owner(shop, request)
    if denied:
        return denied

    def _current():
        return {
            name: serializer(
                getattr(shop, _RELATED_NAME[name]).all(), many=True,
                context={'request': request},
            ).data
            for name, (_model, serializer, _fields) in _CONTENT_SECTIONS.items()
        }

    if request.method == 'GET':
        return Response(_current())

    errors = {}
    for name, (model, serializer_cls, allowed) in _CONTENT_SECTIONS.items():
        if name not in request.data:
            continue
        entries = request.data.get(name)
        if entries is None:
            entries = []
        if not isinstance(entries, list):
            errors[name] = 'Expected a list of objects.'
            continue

        related = getattr(shop, _RELATED_NAME[name])
        existing_ids = set(related.values_list('id', flat=True))

        cleaned = []
        for idx, entry in enumerate(entries):
            if not isinstance(entry, dict):
                errors[name] = f'Entry {idx}: expected an object.'
                break
            payload = {k: v for k, v in entry.items() if k in allowed}
            serializer = serializer_cls(data=payload)
            if not serializer.is_valid():
                errors[name] = {str(idx): serializer.errors}
                break
            # Rows carry their id on the way back in. An id we don't own is
            # ignored rather than honoured, so a crafted payload can't reach
            # another shop's rows.
            try:
                row_id = int(entry.get('id')) if entry.get('id') is not None else None
            except (TypeError, ValueError):
                row_id = None
            cleaned.append((row_id if row_id in existing_ids else None, serializer.validated_data))
        else:
            # VendorBusinessHour is unique on (vendor, day), so a payload with
            # the same weekday twice would blow up mid-write with an
            # IntegrityError. Reject it up front instead.
            if name == 'business_hours':
                days = [values.get('day') for _id, values in cleaned]
                if len(days) != len(set(days)):
                    errors[name] = 'Each weekday may only appear once.'
                    continue

            # Sync by id rather than delete-all-then-recreate. Recreating would
            # mint new primary keys on every save, throwing away any file
            # already uploaded against a row (a promotion's banner image) and
            # breaking anything that references it.
            # Only applied once every row validated, so a bad row never leaves
            # the section half-written.
            #
            # Deletes run BEFORE the inserts: moving an existing weekday onto a
            # new row would otherwise collide with the row it replaces, which
            # is still present until the cleanup at the end.
            kept = {row_id for row_id, _values in cleaned if row_id is not None}
            related.exclude(pk__in=kept).delete()
            for row_id, values in cleaned:
                if row_id is None:
                    model.objects.create(vendor=shop, **values)
                else:
                    model.objects.filter(pk=row_id, vendor=shop).update(**values)

    if errors:
        return Response(errors, status=status.HTTP_400_BAD_REQUEST)
    return Response(_current())


_RELATED_NAME = {
    'faqs': 'faqs',
    'highlights': 'highlights',
    'business_hours': 'business_hours',
    'policies': 'policies',
    'promotions': 'promotions',
    'social_links': 'social_links',
}
