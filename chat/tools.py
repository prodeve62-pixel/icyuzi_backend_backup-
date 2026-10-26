"""
Tool executors for the Icyuzi Assistant intent-router.

Each executor returns a dict with two keys:
  'text'  – a concise human-readable summary
  'data'  – the structured objects the frontend renders as cards / details

These are called directly from chat/views.py based on the classified intent —
there is no Gemini function-calling layer.
"""
import json
import re

from config.image_utils import safe_image_url
from users.handles import shop_url as build_shop_url


# Words that describe "a shop" rather than what it sells — noise in a shop
# search ("electronics shops" should match on "electronics", not the literal
# phrase). Stripped before matching. Bilingual (EN + Kinyarwanda).
_SHOP_NOISE_WORDS = frozenset({
    # "a shop" words — describe the vendor, not what it sells
    'shop', 'shops', 'store', 'stores', 'shopping', 'boutique',
    'market', 'marketplace', 'vendor', 'vendors', 'seller', 'sellers',
    'merchant', 'merchants', 'dealer', 'dealers', 'supplier', 'suppliers',
    'iduka', 'amaduka', 'duka', 'isoko', 'umucuruzi', 'abacuruzi',
    # connective / intent words that would `icontains`-match almost anything
    'in', 'on', 'at', 'to', 'of', 'for', 'the', 'an', 'and', 'or', 'with',
    'me', 'my', 'near', 'nearby', 'here', 'there', 'that', 'this',
    'get', 'find', 'want', 'need', 'looking', 'show', 'please', 'help',
    'sell', 'sells', 'selling', 'buy', 'best', 'good',
    'who', 'which', 'where', 'what', 'is', 'are', 'do', 'does', 'can', 'you',
})


def _shop_query_tokens(query, location=None):
    """Meaningful search tokens for a shop query.

    Splits on apostrophes (so Kinyarwanda 'y'inkweto' -> 'inkweto'), drops
    shop/store + connective noise words, and (when a location is given
    separately) the location's own words — so 'electronics shops in kigali'
    -> ['electronics'].
    """
    tokens = [t for t in re.findall(r"[a-z0-9]+", (query or '').lower())
              if t not in _SHOP_NOISE_WORDS and len(t) > 1]
    if location:
        loc_tokens = set(re.findall(r"[a-z0-9]+", location.lower()))
        tokens = [t for t in tokens if t not in loc_tokens]
    # De-duplicate, preserve order.
    seen, out = set(), []
    for t in tokens:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out


# ─────────────────────────────────────────────────────────────────────────────
# Executor helpers
# ─────────────────────────────────────────────────────────────────────────────

def _vendor_trust_signals(product):
    """Return vendor trust booleans for a product card.

    Cheap — reads only fields already present on the prefetched
    vendor_profile. The frontend renders icons (verified, premium) when
    these flags are truthy.
    """
    try:
        vendor = product.vendor
    except Exception:
        return {'is_verified': False, 'vendor_tier': None}
    try:
        profile = vendor.vendor_profile
    except Exception:
        profile = None
    return {
        'is_verified': bool(getattr(vendor, 'is_verified', False)),
        'vendor_tier': getattr(profile, 'vendor_tier', None) if profile else None,
    }


# Public site root, used to build absolute product links for consumers that
# aren't the web app (MCP clients, emails, shared links).
SITE_URL = 'https://icyuzi.rw'

# Below this many units we tell the shopper stock is running out, so the card
# can nudge without overstating scarcity.
LOW_STOCK_THRESHOLD = 5

AVAILABILITY_IN_STOCK = 'IN_STOCK'
AVAILABILITY_LOW_STOCK = 'LOW_STOCK'
AVAILABILITY_OUT_OF_STOCK = 'OUT_OF_STOCK'


def _availability(stock):
    """Bucket a raw stock count into a card-renderable state.

    An enum rather than a sentence: the frontend owns the wording so it stays
    bilingual, and clients that aren't the web app can present it their own way.
    """
    try:
        count = int(stock)
    except (TypeError, ValueError):
        return AVAILABILITY_IN_STOCK  # unknown stock is not a reason to look sold out
    if count <= 0:
        return AVAILABILITY_OUT_OF_STOCK
    if count <= LOW_STOCK_THRESHOLD:
        return AVAILABILITY_LOW_STOCK
    return AVAILABILITY_IN_STOCK


def _short_description(product):
    """One-line summary for a product card.

    Prefers the English description, falls back to Kinyarwanda so a
    Kinyarwanda-only listing still gets a line of copy instead of a blank.
    Trimmed to a sentence-ish length and cut on a word boundary.
    """
    text = (product.description_en or product.description_rw or '').strip()
    if not text:
        return None
    text = ' '.join(text.split())  # collapse newlines/runs of spaces
    if len(text) <= 120:
        return text
    return text[:120].rsplit(' ', 1)[0].rstrip('.,;:') + '…'


def _product_to_dict(product, request=None):
    """Serialise a Product instance to a JSON-safe dict for the frontend.

    This is the single product-card contract. The chat response, every MCP
    tool result and the rule-based path all go through here, so a field added
    for the card is available to every consumer at once.
    """
    main_image = product.images.filter(is_main=True).first() or product.images.first()
    image_url = None
    if main_image and main_image.image:
        img_ts = getattr(main_image, 'created_at', None) or product.created_at
        image_url = safe_image_url(main_image.image, request, created_at=img_ts)

    shop_name = None
    vendor_id = None
    vendor_handle = None
    shop_type = None
    try:
        vendor = product.vendor
        vendor_id = vendor.id
        profile = vendor.vendor_profile
        shop_name = profile.shop_name
        vendor_handle = profile.handle
        shop_type = getattr(profile, 'shop_type', None)
    except Exception:
        pass

    trust = _vendor_trust_signals(product)

    return {
        "id": product.id,
        "name": product.name_en,
        "name_rw": product.name_rw,
        "price": float(product.price),
        "price_formatted": f"{int(product.price):,} RWF",
        "description": product.description_en[:200] if product.description_en else None,
        # Card-sized copy — `description` above is kept for existing consumers.
        "short_description": _short_description(product),
        "stock": product.stock,
        "in_stock": (product.stock or 0) > 0,
        "availability": _availability(product.stock),
        "image": image_url,
        # Canonical link to the product page. `url` is relative so the web app
        # can client-side route to it; `absolute_url` is for anything off-site
        # (MCP clients, shared links).
        "url": f"/products/{product.id}",
        "absolute_url": f"{SITE_URL}/products/{product.id}",
        "category": product.category.name_en if product.category else None,
        "shop_name": shop_name,
        "vendor_id": vendor_id,
        "vendor_handle": vendor_handle,
        # Wholesale gating. The cart refuses to add below a product's minimum
        # order quantity, and wholesale-only shops enforce a floor of 2 even
        # when the product's own MOQ is 1. Adding to the cart straight from
        # chat has to respect the same rule the storefront does, so these
        # travel with the card rather than being looked up again.
        "minimum_order_quantity": product.minimum_order_quantity or 1,
        "is_wholesale": shop_type == 'WHOLESALE',
        "shop_type": shop_type,
        "view_count": product.view_count,
        "like_count": product.like_count,
        # Vendor trust signals — frontend renders matching icons
        "is_verified": trust['is_verified'],
        "vendor_tier": trust['vendor_tier'],
        # Phase 2: filled in by `assign_comparison_badges` when the user
        # asks for a comparison. None for normal product searches.
        "comparison_label": None,
    }


def _vendor_to_dict(profile, request=None):
    """Serialise a VendorProfile instance to a JSON-safe dict for the frontend."""
    image_url = None
    if profile.profile_image:
        image_url = safe_image_url(profile.profile_image, request, created_at=profile.created_at)

    is_verified = False
    try:
        is_verified = bool(getattr(profile.user, 'is_verified', False))
    except Exception:
        pass

    return {
        "id": profile.id,
        "shop_name": profile.shop_name,
        "handle": profile.handle,
        "description": profile.description_en[:200] if profile.description_en else None,
        "address": profile.address,
        "phone_number": profile.phone_number,
        "whatsapp_number": profile.whatsapp_number,
        "profile_image": image_url,
        "category": profile.category.name_en if profile.category else None,
        "district": profile.district.name_en if profile.district else None,
        "url": build_shop_url(profile.handle),
        # Vendor trust signals — frontend renders matching icons
        "is_verified": is_verified,
        "vendor_tier": getattr(profile, 'vendor_tier', None),
    }


# ─────────────────────────────────────────────────────────────────────────────
# Tool executors
# ─────────────────────────────────────────────────────────────────────────────

def search_products(query, min_price=None, max_price=None, category=None,
                    sort_by='relevance', request=None, limit=8):
    """
    Search publicly-visible products matching the query.
    Returns up to 8 results, filtered to active shops only.

    sort_by:
        'relevance' (default) — most-liked / most-viewed first
        'price_asc'           — cheapest first (used for "best deals")
        'price_desc'          — most expensive first
    """
    from django.db.models import Q
    from products.models import Product
    from users.models import VendorProfile
    from products.views import _public_shop_q

    # Only show products from shops that are currently visible
    visible_vendor_ids = list(
        VendorProfile.objects.filter(_public_shop_q())
        .values_list('user_id', flat=True)
    )

    qs = (
        Product.objects.filter(
            is_active=True,
            vendor_id__in=visible_vendor_ids,
        )
        .select_related('vendor__vendor_profile', 'category')
        .prefetch_related('images')
    )

    # Keyword filter across name and description
    qs = qs.filter(
        Q(name_en__icontains=query)
        | Q(name_rw__icontains=query)
        | Q(description_en__icontains=query)
    )

    if min_price is not None:
        qs = qs.filter(price__gte=min_price)
    if max_price is not None:
        qs = qs.filter(price__lte=max_price)
    if category:
        qs = qs.filter(category__name_en__icontains=category)

    if sort_by == 'price_asc':
        qs = qs.order_by('price', '-like_count')
    elif sort_by == 'price_desc':
        qs = qs.order_by('-price', '-like_count')
    else:
        qs = qs.order_by('-like_count', '-view_count')

    products = list(qs[:max(1, int(limit or 8))])
    data = [_product_to_dict(p, request) for p in products]

    if not data:
        text = f"No products found matching '{query}'"
        if min_price or max_price:
            text += f" in the price range {min_price or 0:,}–{max_price or '∞'} RWF"
        text += ". The market may not have this item yet, or it might be listed under a different name."
    else:
        text = (
            f"Found {len(data)} product(s) matching '{query}': "
            + ", ".join(f"{p['name']} ({p['price_formatted']}, from {p['shop_name'] or 'unknown shop'})" for p in data)
        )

    return {"text": text, "data": data}


def find_shops(query, location=None, request=None):
    """
    Search publicly-visible vendor shops by what they sell, name, category, or
    location. Matches on individual keywords (not the raw phrase) across the
    shop's own fields AND the products it lists — so "electronics shops"
    surfaces shops whose products or category are electronics, even if the shop
    name isn't literally "electronics". When `location` is given, shops in that
    district/province are surfaced first (text-based proximity — VendorProfile
    has no lat/lng yet). Returns up to 6 matching shops.
    """
    from django.db.models import Case, IntegerField, Q, Value, When
    from users.models import VendorProfile
    from products.views import _public_shop_q

    qs = (
        VendorProfile.objects.filter(_public_shop_q())
        .select_related('category', 'district', 'province')
    )

    # Match on meaningful tokens (noise words like "shops" stripped). Each token
    # can hit the shop's own fields OR a product the shop actively sells, so a
    # phone vendor is found for "electronics" even without an Electronics
    # profile category. Empty tokens => browse all visible shops.
    tokens = _shop_query_tokens(query, location=location)
    if tokens:
        match_q = Q()
        for t in tokens:
            match_q |= (
                Q(shop_name__icontains=t)
                | Q(description_en__icontains=t)
                | Q(category__name_en__icontains=t)
                | Q(address__icontains=t)
                | Q(user__products__is_active=True, user__products__name_en__icontains=t)
                | Q(user__products__is_active=True, user__products__name_rw__icontains=t)
                | Q(user__products__is_active=True, user__products__category__name_en__icontains=t)
            )
        qs = qs.filter(match_q).distinct()

    if location:
        # Annotate a 0/1 "is_local" flag and order locals first instead of
        # hard-filtering — that way a "phones in Kigali" query still returns
        # results when no Kigali shop matches.
        loc_match = (
            Q(district__name_en__icontains=location)
            | Q(province__name_en__icontains=location)
            | Q(address__icontains=location)
        )
        qs = qs.annotate(
            is_local=Case(
                When(loc_match, then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            ),
        ).order_by('is_local', 'shop_name')
    else:
        qs = qs.order_by('shop_name')

    shops = list(qs[:6])
    data = [_vendor_to_dict(s, request) for s in shops]

    if not data:
        text = f"No shops found matching '{query}'"
        if location:
            text += f" in '{location}'"
        text += ". Try a broader search term."
    else:
        text = (
            f"Found {len(data)} shop(s): "
            + ", ".join(
                f"{s['shop_name']} ({s['category'] or 'general'}, {s['district'] or s['address'] or 'Rwanda'})"
                for s in data
            )
        )

    return {"text": text, "data": data}


def get_product_details(product_id, request=None):
    """
    Fetch full details for a single product by ID.
    Returns the product dict plus a longer-form description so the AI can
    answer follow-up questions like "tell me more about #142".
    """
    from products.models import Product

    try:
        p = (
            Product.objects
            .select_related('vendor__vendor_profile', 'category')
            .prefetch_related('images')
            .get(pk=product_id, is_active=True)
        )
    except Product.DoesNotExist:
        return {
            'text': f'No active product with id {product_id} was found.',
            'data': None,
        }

    base = _product_to_dict(p, request)
    base['description_full'] = p.description_en or ''
    base['description_rw'] = p.description_rw or ''
    text = (
        f"{base['name']} — {base['price_formatted']}, sold by "
        f"{base['shop_name'] or 'unknown shop'}. Stock: {base['stock']}. "
        f"Category: {base['category'] or 'uncategorised'}."
    )
    return {'text': text, 'data': base}


def _avg_rating(product):
    """Best-effort average review rating, 0.0 if none."""
    try:
        from django.db.models import Avg
        result = product.reviews.aggregate(avg=Avg('rating'))
        return float(result.get('avg') or 0.0)
    except Exception:
        return 0.0


# Badge keys are deliberately stable strings — the frontend i18n layer
# maps them to localised labels (assistant.badge.best_value, etc.).
BADGE_BEST_VALUE   = 'BEST_VALUE'
BADGE_MOST_POPULAR = 'MOST_POPULAR'
BADGE_PREMIUM_PICK = 'PREMIUM_PICK'
BADGE_HIGHEST_RATED = 'HIGHEST_RATED'


def assign_comparison_badges(product_dicts, products):
    """Mutate `product_dicts` in place to add `comparison_label` per item.

    Each item in the comparison set gets exactly ONE badge so the user
    sees a clear takeaway. Priority order:
        HIGHEST_RATED   — rating ≥ 4.5 wins ties
        PREMIUM_PICK    — vendor on the PREMIUM tier
        MOST_POPULAR    — top engagement (views + likes)
        BEST_VALUE      — cheapest with rating ≥ 3.5

    Items without a clear claim receive no badge (None).
    """
    if not product_dicts:
        return product_dicts

    # Pre-compute axis values lined up with `products` order
    axes = []
    for pd, p in zip(product_dicts, products):
        axes.append({
            'price': float(pd.get('price') or 0.0),
            'engagement': int(pd.get('view_count') or 0) + int(pd.get('like_count') or 0),
            'tier': pd.get('vendor_tier'),
            'rating': _avg_rating(p),
        })

    used = set()  # indices that already got a badge

    # 1. HIGHEST_RATED — best rating ≥ 4.5
    candidates = [(i, a['rating']) for i, a in enumerate(axes) if a['rating'] >= 4.5]
    if candidates:
        i = max(candidates, key=lambda t: t[1])[0]
        product_dicts[i]['comparison_label'] = BADGE_HIGHEST_RATED
        used.add(i)

    # 2. PREMIUM_PICK — first remaining product on PREMIUM tier
    for i, a in enumerate(axes):
        if i in used:
            continue
        if a['tier'] == 'PREMIUM':
            product_dicts[i]['comparison_label'] = BADGE_PREMIUM_PICK
            used.add(i)
            break

    # 3. MOST_POPULAR — top engagement among the rest
    remaining = [(i, a['engagement']) for i, a in enumerate(axes) if i not in used]
    if remaining:
        i, top = max(remaining, key=lambda t: t[1])
        if top > 0:
            product_dicts[i]['comparison_label'] = BADGE_MOST_POPULAR
            used.add(i)

    # 4. BEST_VALUE — cheapest among the rest with rating ≥ 3.5 (or any
    #    remaining if nothing meets the rating bar).
    remaining = [(i, axes[i]) for i in range(len(axes)) if i not in used]
    if remaining:
        eligible = [(i, a) for i, a in remaining if a['rating'] >= 3.5]
        pool = eligible or remaining
        i, _ = min(pool, key=lambda t: t[1]['price'])
        product_dicts[i]['comparison_label'] = BADGE_BEST_VALUE

    return product_dicts


def compare_items(item_a_id, item_b_id, request=None):
    """
    Fetch two products by ID and return their specs with comparison
    badges (BEST_VALUE / MOST_POPULAR / PREMIUM_PICK / HIGHEST_RATED).
    """
    from products.models import Product

    products = []
    results = {}
    missing = []
    for label, pid in [("item_a", item_a_id), ("item_b", item_b_id)]:
        try:
            p = (
                Product.objects.select_related('vendor__vendor_profile', 'category')
                .prefetch_related('images', 'reviews')
                .get(pk=pid, is_active=True)
            )
            results[label] = _product_to_dict(p, request)
            products.append(p)
        except Product.DoesNotExist:
            missing.append(str(pid))

    if missing:
        text = f"Could not find product(s) with ID(s): {', '.join(missing)}. Please check the IDs."
        return {"text": text, "data": results}

    # Apply badges. The dict order matches the iteration above.
    dicts_in_order = [results['item_a'], results['item_b']]
    assign_comparison_badges(dicts_in_order, products)

    a, b = results['item_a'], results['item_b']
    text = (
        f"Comparison: '{a['name']}' ({a['price_formatted']}) from {a['shop_name']} "
        f"vs '{b['name']}' ({b['price_formatted']}) from {b['shop_name']}. "
        f"Stock: {a['stock']} vs {b['stock']} units."
    )
    return {"text": text, "data": results}


def list_category_names(limit=25):
    """Return active category names (English) for grounding the assistant.

    Used to tell DeepSeek which real categories exist so it can steer a
    customer toward browsing when a direct search comes up empty. Best-effort:
    returns an empty list if the query fails.
    """
    try:
        from products.models import Category
        return list(
            Category.objects.all()
            .order_by('name_en')
            .values_list('name_en', flat=True)[:limit]
        )
    except Exception:
        return []


def get_platform_info(question):
    """
    Return static platform information about Icyuzi Market.
    """
    info = {
        "payment": {
            "methods": ["MTN MoMo Pay", "Airtel Money"],
            "momo_number": "641647",
            "instructions": (
                "To pay, dial *182*1*1# (MTN) or use the MoMo Pay option. "
                "Send payment to account 641647 (Icyuzi Market). "
                "Include your order number in the payment reference. "
                "You can also pay directly to the vendor's shop MoMo number shown in checkout."
            ),
        },
        "delivery": {
            "coverage": "Nationwide across Rwanda",
            "partners": "Delivery is handled by each individual vendor or their delivery partners.",
            "timeframe": "Delivery times vary by vendor — typically 1–3 business days within Kigali, 2–5 days upcountry.",
            "fees": "Delivery fees are set by the vendor and shown at checkout.",
        },
        "returns": {
            "policy": (
                "Returns are handled directly with the vendor you purchased from. "
                "Contact the vendor via WhatsApp or phone (found on their shop page) "
                "within 48 hours of receiving your order. "
                "Icyuzi Market does not currently have a platform-wide return guarantee."
            ),
        },
        "selling": {
            "registration": "Visit icyuzi.rw and click 'Become a Vendor' to register your shop.",
            "subscription_plans": {
                "Basic":      "5,000 RWF/month — list products, basic visibility",
                "VIP":        "10,000 RWF/month — top placement, unlimited products, delivery integration",
                "Enterprise": "40,000 RWF/month — everything VIP plus priority support and featured-brand placement for big businesses",
            },
            "activation": "After registering, submit a subscription payment via MoMo and our team will approve your shop.",
        },
        "general": {
            "about": "Icyuzi Market is Rwanda's online marketplace connecting buyers with local vendors across the country.",
            "website": "https://icyuzi.rw",
            "support": "For help, contact us via the website or reach out to a vendor directly via their shop page.",
        },
    }

    q_lower = question.lower()
    if any(w in q_lower for w in ["pay", "momo", "airtel", "money", "payer", "kwishyura"]):
        relevant = {"payment": info["payment"]}
    elif any(w in q_lower for w in ["deliver", "ship", "receive", "kugeza", "transport"]):
        relevant = {"delivery": info["delivery"]}
    elif any(w in q_lower for w in ["return", "refund", "wrong", "broken", "subst"]):
        relevant = {"returns": info["returns"]}
    elif any(w in q_lower for w in ["sell", "vendor", "shop", "register", "subscription", "plan"]):
        relevant = {"selling": info["selling"]}
    else:
        relevant = info

    text = json.dumps(relevant, ensure_ascii=False)
    return {"text": text, "data": relevant}


