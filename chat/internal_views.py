"""
Internal marketplace API for the MCP server.

Why this exists: the MCP server is a separate service that reaches Icyuzi over
HTTP, and the assistant's best search path — `chat/search.py::hybrid_search`
(MySQL FULLTEXT recall → embedding rerank → personalisation → location boost) —
has no public REST endpoint. Pointing MCP at the public `/api/products/?search=`
would silently downgrade the assistant to `icontains` matching. These routes
expose the existing functions as-is so tool calls keep full search quality.

Everything here is a thin wrapper. No new query logic lives in this file: the
serialised shapes come from `chat/tools.py::_product_to_dict` / `_vendor_to_dict`,
so tool results stay byte-identical to what `FloatingChatbot.jsx` already renders
as cards.

Auth
----
Service-to-service shared secret in `X-Internal-Token`, compared against
`settings.INTERNAL_API_TOKEN` in constant time. Not JWT — there is no user
context here, and no user-owned data is reachable: every route returns only
publicly-visible catalogue data, the same rows an anonymous visitor can already
see through the storefront. **Fails closed**: with no token configured, every
request is rejected.
"""
from __future__ import annotations

import logging

from django.conf import settings
from django.utils.crypto import constant_time_compare
from rest_framework import status as http_status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from . import search as hybrid
from . import tools

logger = logging.getLogger('assistant.internal')

# Caps so a malformed or hostile tool call can't ask for the whole catalogue.
#
# The default is deliberately well above what the model reads: the frontend
# renders these as a swipeable carousel with a "load more" step, so a shopper
# browsing "phones" should get a real shelf to look through, not eight items.
# The model's own context is trimmed separately (chat/agent.py::_summarise) so
# a bigger card payload doesn't inflate token cost.
MAX_LIMIT = 40
DEFAULT_LIMIT = 20
# Vendor lookups still return a short list — that's a profile, not a shelf.
VENDOR_PRODUCT_LIMIT = 8


class InternalTokenDenied(Exception):
    """Raised by _require_token when the shared secret is missing or wrong."""


def _require_token(request) -> None:
    """Authorise a service-to-service call. Raises InternalTokenDenied."""
    expected = (getattr(settings, 'INTERNAL_API_TOKEN', '') or '').strip()
    if not expected:
        logger.error(
            'INTERNAL_API_TOKEN is not configured — refusing internal assistant '
            'request. Set it on both the Django service and the MCP service.'
        )
        raise InternalTokenDenied('Internal API is not configured.')

    presented = (request.headers.get('X-Internal-Token') or '').strip()
    if not presented:
        auth = (request.headers.get('Authorization') or '').strip()
        if auth.lower().startswith('bearer '):
            presented = auth[7:].strip()

    if not constant_time_compare(presented, expected):
        raise InternalTokenDenied('Invalid internal token.')


def internal_endpoint(view_func):
    """Decorator stack shared by every route here.

    Unauthenticated at the DRF layer (AllowAny + no authentication classes, so
    a stray JWT in the header can't 401 a service call), then gated on the
    shared secret inside.
    """
    @api_view(['GET', 'POST'])
    @authentication_classes([])
    @permission_classes([AllowAny])
    def wrapper(request, *args, **kwargs):
        try:
            _require_token(request)
        except InternalTokenDenied as exc:
            return Response({'detail': str(exc)}, status=http_status.HTTP_403_FORBIDDEN)
        return view_func(request, *args, **kwargs)

    wrapper.__name__ = view_func.__name__
    wrapper.__doc__ = view_func.__doc__
    return wrapper


# ─── Parameter coercion ────────────────────────────────────────────────── #

def _payload(request) -> dict:
    """Read args from a JSON body or the query string, whichever was used."""
    if request.method == 'POST' and isinstance(request.data, dict):
        return request.data
    return request.query_params.dict()


def _as_int(value, default=None):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _as_limit(value) -> int:
    limit = _as_int(value, DEFAULT_LIMIT) or DEFAULT_LIMIT
    return max(1, min(limit, MAX_LIMIT))


def _clean_str(value) -> str:
    return (str(value).strip() if value is not None else '')


# Words that carry no product meaning — dropped before token matching so
# "a good philips blender" narrows on "philips" and "blender".
_STOPWORDS = frozenset({
    'a', 'an', 'the', 'and', 'or', 'for', 'with', 'in', 'on', 'at', 'to', 'of',
    'me', 'my', 'i', 'is', 'are', 'some', 'any', 'good', 'best', 'cheap',
    'cheaper', 'cheapest', 'affordable', 'budget', 'expensive', 'premium',
    'better', 'nice', 'other', 'another', 'different', 'alternative', 'similar',
    'option', 'options', 'want', 'need', 'find', 'show', 'get', 'buy',
    'looking', 'under', 'below', 'above', 'around', 'about', 'than', 'less',
    'more', 'rwf', 'francs', 'price', 'new',
})


def _strip_refinement_words(query):
    """Reduce a query to its product nouns.

    "cheap hotel room" → "hotel room". Used as a final retry so a refinement
    word the model failed to convert into a price filter doesn't produce a
    false "we don't stock that".
    """
    import re

    tokens = [
        t for t in re.findall(r'[a-z0-9]+', (query or '').lower())
        if t not in _STOPWORDS and not t.isdigit() and len(t) > 1
    ]
    return ' '.join(tokens)


def _resolve_category(name):
    """Map a requested category name to a real one, or None.

    Models invent plausible-sounding categories ("Hotels" when the catalogue
    calls it "Accommodation"). Passing that straight into the filter matches
    nothing and the shopper is told the marketplace has no hotel rooms, which
    is false. So an unrecognised category is dropped rather than applied —
    the search still works without it.

    Returns (resolved_name, was_recognised).
    """
    requested = _clean_str(name)
    if not requested:
        return None, True

    from products.models import Category

    names = list(Category.objects.values_list('name_en', flat=True))
    lowered = requested.lower()

    for actual in names:
        if (actual or '').lower() == lowered:
            return actual, True
    # Substring either way: "Electronic" → "Electronics", "Hotel Rooms" → no match.
    for actual in names:
        low = (actual or '').lower()
        if low and (low in lowered or lowered in low):
            return actual, True

    logger.info('Dropping unrecognised category filter %r (known: %s)', requested, names)
    return None, False


def _token_search(query, *, min_price=None, max_price=None, category=None, limit=DEFAULT_LIMIT,
                  request=None):
    """Last-resort search that matches individual words rather than the phrase.

    Both `hybrid_search` and `tools.search_products` match the query as one
    substring, so "Philips blender" misses "Philips Kitchen Blender 600W". On
    MySQL, FULLTEXT normally tokenises for us — but it silently falls back to
    substring matching for short words, before the index exists, and on the
    SQLite dev path. Shoppers phrase things this way constantly, so it needs a
    real answer rather than a no-match.

    Ranks by how many query tokens a product matches, so the closest fit leads.
    """
    import re

    from django.db.models import Q
    from products.models import Product
    from products.views import _public_shop_q
    from users.models import VendorProfile

    tokens = [
        t for t in re.findall(r'[a-z0-9]+', (query or '').lower())
        if len(t) > 2 and t not in _STOPWORDS
    ]
    if not tokens:
        return []

    visible_vendor_ids = list(
        VendorProfile.objects.filter(_public_shop_q()).values_list('user_id', flat=True)
    )
    match = Q()
    for token in tokens:
        match |= (
            Q(name_en__icontains=token)
            | Q(name_rw__icontains=token)
            | Q(description_en__icontains=token)
            | Q(category__name_en__icontains=token)
        )

    qs = (
        Product.objects.filter(match, is_active=True, vendor_id__in=visible_vendor_ids)
        .select_related('vendor__vendor_profile', 'category')
        .prefetch_related('images')
        .distinct()
    )
    if min_price is not None:
        qs = qs.filter(price__gte=min_price)
    if max_price is not None:
        qs = qs.filter(price__lte=max_price)
    if category:
        qs = qs.filter(category__name_en__icontains=category)

    def token_hits(product):
        haystack = ' '.join(filter(None, [
            product.name_en or '', product.name_rw or '',
            product.category.name_en if product.category else '',
        ])).lower()
        return sum(1 for t in tokens if t in haystack)

    ranked = sorted(
        qs[:50],
        key=lambda p: (-token_hits(p), -(p.like_count or 0), -(p.view_count or 0)),
    )
    return [tools._product_to_dict(p, request) for p in ranked[:limit]]


# ─── Routes ────────────────────────────────────────────────────────────── #

@internal_endpoint
def search_products(request):
    """Hybrid product search — the assistant's primary retrieval path.

    Body: {query, category?, min_price?, max_price?, location?, language?, limit?}
    """
    body = _payload(request)
    query = _clean_str(body.get('query'))
    if not query:
        return Response({'found': 0, 'products': [],
                         'message': 'A search query is required.'})

    # Drop a category the catalogue doesn't have rather than filtering to zero.
    category, category_ok = _resolve_category(body.get('category'))
    min_price = _as_int(body.get('min_price'))
    max_price = _as_int(body.get('max_price'))
    limit = _as_limit(body.get('limit'))

    results = hybrid.hybrid_search(
        query,
        language='rw' if _clean_str(body.get('language')) == 'rw' else 'en',
        user=None,  # service-to-service call has no end user to personalise for
        location=_clean_str(body.get('location')) or None,
        min_price=min_price,
        max_price=max_price,
        category=category,
        limit=limit,
        request=request,
    )

    # Three stages, narrowing to broadest. hybrid_search returns [] on no
    # recall; the keyword tool catches short queries below MySQL's
    # ft_min_word_len and unembedded catalogues; the token search catches
    # multi-word phrases where no single product contains the whole string
    # ("Philips blender" vs "Philips Kitchen Blender 600W").
    if not results:
        fallback = tools.search_products(
            query, min_price=min_price, max_price=max_price,
            category=category, request=request, limit=limit,
        )
        results = fallback.get('data') or []

    if not results:
        results = _token_search(
            query, min_price=min_price, max_price=max_price,
            category=category, limit=limit, request=request,
        )

    # Last resort: retry on the product nouns alone. Shoppers say "a cheap
    # hotel room" and models pass that through verbatim, but "cheap" is a
    # filter, not a product — searching for it literally finds nothing.
    stripped = _strip_refinement_words(query)
    if not results and stripped and stripped != query.lower():
        results = _token_search(
            stripped, min_price=min_price, max_price=max_price,
            category=category, limit=limit, request=request,
        )

    message = (
        f"Found {len(results)} product(s) matching '{query}'."
        if results else
        f"No products on Icyuzi Market matched '{query}'. "
        "The marketplace may not stock it yet, or it may be listed under another name."
    )
    if not category_ok:
        # Tell the model why its filter vanished, so it stops re-sending it.
        message += (
            f" (Note: '{_clean_str(body.get('category'))}' is not a category on "
            'Icyuzi Market, so that filter was ignored. Call list_categories to '
            'see the real ones.)'
        )

    return Response({'found': len(results), 'products': results, 'message': message})


@internal_endpoint
def product_details(request, product_id):
    """Full details for one product. 404-safe: returns found=false, not an error."""
    result = tools.get_product_details(_as_int(product_id), request=request)
    data = result.get('data')
    if not data:
        return Response({
            'found': False,
            'product': None,
            'message': result.get('text') or f'No active product with id {product_id}.',
        })
    return Response({'found': True, 'product': data, 'message': result.get('text', '')})


@internal_endpoint
def compare_products(request):
    """Side-by-side comparison of 2–3 products with badges.

    Body: {product_ids: [id, id, id?]}

    `chat/tools.py::compare_items` handles exactly two, so a third item is
    badged in the same pass via `assign_comparison_badges` rather than being
    dropped.
    """
    body = _payload(request)
    raw_ids = body.get('product_ids') or []
    if isinstance(raw_ids, str):
        raw_ids = [part for part in raw_ids.replace(',', ' ').split() if part]

    ids = [pid for pid in (_as_int(v) for v in raw_ids) if pid is not None][:3]
    if len(ids) < 2:
        return Response({
            'found': 0,
            'products': [],
            'message': 'Comparing needs at least two product ids.',
        })

    result = tools.compare_items(ids[0], ids[1], request=request)
    data = result.get('data') or {}
    products = [p for p in (data.get('item_a'), data.get('item_b')) if p]

    if len(products) < 2:
        # Steer the caller back to searching. Models sometimes invent plausible
        # ids; saying "search first" is more useful than "not found".
        return Response({
            'found': len(products),
            'products': products,
            'message': (
                f'{result.get("text") or "Could not find both products to compare."} '
                'Search for the products by name first and compare the ids that '
                'search returns.'
            ),
        })

    if len(ids) == 3:
        third = tools.get_product_details(ids[2], request=request).get('data')
        if third:
            products.append(third)
            # Re-badge across all three so the labels describe the real field.
            from products.models import Product
            ordered = Product.objects.filter(
                id__in=[p['id'] for p in products], is_active=True,
            ).select_related('vendor__vendor_profile', 'category').prefetch_related('reviews')
            by_id = {p.id: p for p in ordered}
            pairs = [(d, by_id.get(d['id'])) for d in products]
            pairs = [(d, p) for d, p in pairs if p is not None]
            if len(pairs) == len(products):
                tools.assign_comparison_badges([d for d, _ in pairs], [p for _, p in pairs])

    return Response({
        'found': len(products),
        'products': products,
        'message': result.get('text', ''),
    })


@internal_endpoint
def find_shops(request):
    """Shop/vendor search by what they sell, name, category or location."""
    body = _payload(request)
    result = tools.find_shops(
        query=_clean_str(body.get('query')) or 'shop',
        location=_clean_str(body.get('location')) or None,
        request=request,
    )
    shops = result.get('data') or []
    return Response({'found': len(shops), 'shops': shops, 'message': result.get('text', '')})


@internal_endpoint
def vendor_profile(request, vendor_id):
    """One vendor: profile, trust signals, and the products they currently list.

    `vendor_id` is the VendorProfile PK. Only publicly-visible shops are
    returned — the same `_public_shop_q()` rule the storefront uses, so the
    assistant can never surface a shop a visitor couldn't reach.
    """
    from products.models import Product
    from products.views import _public_shop_q
    from users.models import VendorProfile

    profile = (
        VendorProfile.objects.filter(_public_shop_q(), pk=_as_int(vendor_id))
        .select_related('user', 'category', 'district', 'province')
        .first()
    )
    if profile is None:
        return Response({
            'found': False,
            'vendor': None,
            'message': (
                f'No publicly-visible shop with id {vendor_id}. It may not exist, '
                'or its subscription may have lapsed.'
            ),
        })

    data = tools._vendor_to_dict(profile, request)
    listed = (
        Product.objects.filter(vendor_id=profile.user_id, is_active=True)
        .select_related('vendor__vendor_profile', 'category')
        .prefetch_related('images')
        .order_by('-like_count', '-view_count')[:VENDOR_PRODUCT_LIMIT]
    )
    data['products'] = [tools._product_to_dict(p, request) for p in listed]
    data['product_count'] = Product.objects.filter(
        vendor_id=profile.user_id, is_active=True,
    ).count()

    return Response({
        'found': True,
        'vendor': data,
        'message': (
            f"{data['shop_name']} — {data['category'] or 'general'} shop in "
            f"{data['district'] or 'Rwanda'}, {data['product_count']} active listing(s). "
            f"Verified: {'yes' if data['is_verified'] else 'no'}."
        ),
    })


@internal_endpoint
def list_categories(request):
    """Category names available on the marketplace."""
    names = tools.list_category_names(limit=50)
    return Response({
        'found': len(names),
        'categories': names,
        'message': (
            f'{len(names)} categories on Icyuzi Market.' if names
            else 'No categories are configured yet.'
        ),
    })


@internal_endpoint
def recommendations(request):
    """Category- and budget-driven suggestions.

    Body: {category?, max_price?, min_price?, query?, location?, limit?}

    Recommendation is search with a looser query: when no keyword is given we
    search the category name itself, and fall back to the most popular visible
    products so a bare "what's good under 50,000?" still gets an answer.
    """
    body = _payload(request)
    # Same guard as search: an invented category must not zero the results.
    category, _ = _resolve_category(body.get('category'))
    query = _strip_refinement_words(_clean_str(body.get('query'))) or category or ''
    min_price = _as_int(body.get('min_price'))
    max_price = _as_int(body.get('max_price'))
    limit = _as_limit(body.get('limit'))

    results = []
    if query:
        results = hybrid.hybrid_search(
            query,
            language='en',
            user=None,
            location=_clean_str(body.get('location')) or None,
            min_price=min_price,
            max_price=max_price,
            category=category,
            limit=limit,
            request=request,
        )

    if not results:
        # Popularity fallback, still restricted to publicly-visible shops.
        from products.models import Product
        from products.views import _public_shop_q
        from users.models import VendorProfile

        visible_vendor_ids = list(
            VendorProfile.objects.filter(_public_shop_q()).values_list('user_id', flat=True)
        )
        qs = (
            Product.objects.filter(is_active=True, vendor_id__in=visible_vendor_ids)
            .select_related('vendor__vendor_profile', 'category')
            .prefetch_related('images')
        )
        if category:
            qs = qs.filter(category__name_en__icontains=category)
        if min_price is not None:
            qs = qs.filter(price__gte=min_price)
        if max_price is not None:
            qs = qs.filter(price__lte=max_price)
        results = [
            tools._product_to_dict(p, request)
            for p in qs.order_by('-like_count', '-view_count')[:limit]
        ]

    budget = f' under {max_price:,} RWF' if max_price else ''
    scope = f' in {category}' if category else ''
    return Response({
        'found': len(results),
        'products': results,
        'message': (
            f'{len(results)} recommendation(s){scope}{budget}.' if results
            else f'Nothing available{scope}{budget} right now.'
        ),
    })


@internal_endpoint
def platform_info(request):
    """Payment, delivery, returns and vendor-subscription facts.

    Included so the assistant can answer "how do I pay?" from real platform
    data instead of inventing an answer.
    """
    body = _payload(request)
    result = tools.get_platform_info(_clean_str(body.get('question')) or 'general')
    return Response({'found': True, 'info': result.get('data'), 'message': result.get('text', '')})
