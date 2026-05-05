"""
Tool definitions and executor functions for the Icyuzi Assistant.

Each executor returns a dict with two keys:
  'text'  – a concise summary string sent back to Claude as the tool result
  'data'  – the raw structured objects forwarded to the frontend for rendering cards
"""
import json
from django.utils import timezone
from config.image_utils import safe_image_url


# ─────────────────────────────────────────────────────────────────────────────
# Tool schema definitions (Anthropic function-calling format)
# ─────────────────────────────────────────────────────────────────────────────

TOOL_DEFINITIONS = [
    {
        "name": "search_products",
        "description": (
            "Search for products listed on Icyuzi Market by keyword, price range, or category. "
            "Use this when the user is looking for a specific item, type of product, or asking "
            "what is available. Do NOT use for shop discovery — use find_shops for that."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search keywords, e.g. 'leather shoes', 'Samsung phone', 'umugati'",
                },
                "min_price": {
                    "type": "number",
                    "description": "Minimum price in RWF (optional)",
                },
                "max_price": {
                    "type": "number",
                    "description": "Maximum price in RWF (optional)",
                },
                "category": {
                    "type": "string",
                    "description": "Category name to filter by, e.g. 'Electronics', 'Fashion' (optional)",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "find_shops",
        "description": (
            "Find vendor shops on Icyuzi Market. Use this when the user wants to discover shops, "
            "find a specific store, or browse vendors in a particular area or category."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Shop name or type, e.g. 'electronics', 'Kigali Fashion House'",
                },
                "location": {
                    "type": "string",
                    "description": "District or area in Rwanda, e.g. 'Kicukiro', 'Gasabo' (optional)",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "compare_items",
        "description": (
            "Compare two specific products side by side. Use this when the user wants to compare "
            "two items — pass the integer product IDs (from a prior search_products result)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "item_a": {
                    "type": "integer",
                    "description": "ID of the first product to compare",
                },
                "item_b": {
                    "type": "integer",
                    "description": "ID of the second product to compare",
                },
            },
            "required": ["item_a", "item_b"],
        },
    },
    {
        "name": "get_platform_info",
        "description": (
            "Get information about how Icyuzi Market works: delivery, payment methods (MTN MoMo, "
            "Airtel Money), return policy, seller registration, and subscription plans. "
            "Use this when the user asks general 'how does this work' questions."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "question": {
                    "type": "string",
                    "description": "The user's specific question, e.g. 'How do I pay?', 'Do you deliver?'",
                }
            },
            "required": ["question"],
        },
    },
]


# ─────────────────────────────────────────────────────────────────────────────
# Executor helpers
# ─────────────────────────────────────────────────────────────────────────────

def _product_to_dict(product, request=None):
    """Serialise a Product instance to a JSON-safe dict for the frontend."""
    main_image = product.images.filter(is_main=True).first() or product.images.first()
    image_url = None
    if main_image and main_image.image:
        image_url = safe_image_url(main_image.image, request, created_at=product.created_at)

    shop_name = None
    try:
        shop_name = product.vendor.vendor_profile.shop_name
    except Exception:
        pass

    return {
        "id": product.id,
        "name": product.name_en,
        "name_rw": product.name_rw,
        "price": float(product.price),
        "price_formatted": f"{int(product.price):,} RWF",
        "description": product.description_en[:200] if product.description_en else None,
        "stock": product.stock,
        "image": image_url,
        "category": product.category.name_en if product.category else None,
        "shop_name": shop_name,
        "view_count": product.view_count,
        "like_count": product.like_count,
    }


def _vendor_to_dict(profile, request=None):
    """Serialise a VendorProfile instance to a JSON-safe dict for the frontend."""
    image_url = None
    if profile.profile_image:
        image_url = safe_image_url(profile.profile_image, request, created_at=profile.created_at)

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
        "url": f"https://icyuzi.rw/@{profile.handle}" if profile.handle else None,
    }


# ─────────────────────────────────────────────────────────────────────────────
# Tool executors
# ─────────────────────────────────────────────────────────────────────────────

def search_products(query, min_price=None, max_price=None, category=None,
                    sort_by='relevance', request=None):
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

    products = list(qs[:8])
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
    Search publicly-visible vendor shops by name, category, or location.
    When `location` is given, shops in that district/province are surfaced
    first (text-based proximity — VendorProfile has no lat/lng yet).
    Returns up to 6 matching shops.
    """
    from django.db.models import Case, IntegerField, Q, Value, When
    from users.models import VendorProfile
    from products.views import _public_shop_q

    qs = (
        VendorProfile.objects.filter(_public_shop_q())
        .select_related('category', 'district', 'province')
    )

    qs = qs.filter(
        Q(shop_name__icontains=query)
        | Q(description_en__icontains=query)
        | Q(category__name_en__icontains=query)
        | Q(address__icontains=query)
    )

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


def compare_items(item_a_id, item_b_id, request=None):
    """
    Fetch two products by ID and return their specs for Claude to compare.
    """
    from products.models import Product

    results = {}
    missing = []
    for label, pid in [("item_a", item_a_id), ("item_b", item_b_id)]:
        try:
            p = (
                Product.objects.select_related('vendor__vendor_profile', 'category')
                .prefetch_related('images')
                .get(pk=pid, is_active=True)
            )
            results[label] = _product_to_dict(p, request)
        except Product.DoesNotExist:
            missing.append(str(pid))

    if missing:
        text = f"Could not find product(s) with ID(s): {', '.join(missing)}. Please check the IDs."
        return {"text": text, "data": results}

    a, b = results["item_a"], results["item_b"]
    text = (
        f"Comparison: '{a['name']}' ({a['price_formatted']}) from {a['shop_name']} "
        f"vs '{b['name']}' ({b['price_formatted']}) from {b['shop_name']}. "
        f"Stock: {a['stock']} vs {b['stock']} units."
    )
    return {"text": text, "data": results}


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
                "VIP Basic": "3,000 RWF/month — list products, basic visibility",
                "VIP Standard": "5,000 RWF/month — enhanced listing, more products",
                "VIP Premium": "10,000 RWF/month — top placement, unlimited products",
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


# ─────────────────────────────────────────────────────────────────────────────
# Dispatcher
# ─────────────────────────────────────────────────────────────────────────────

def execute_tool(tool_name: str, tool_input: dict, request=None) -> dict:
    """
    Dispatch a Claude tool call to the correct executor.
    Returns {"text": str, "data": any} — text goes back to Claude, data to frontend.
    """
    try:
        if tool_name == "search_products":
            return search_products(
                query=tool_input["query"],
                min_price=tool_input.get("min_price"),
                max_price=tool_input.get("max_price"),
                category=tool_input.get("category"),
                sort_by=tool_input.get("sort_by", "relevance"),
                request=request,
            )
        elif tool_name == "find_shops":
            return find_shops(
                query=tool_input["query"],
                location=tool_input.get("location"),
                request=request,
            )
        elif tool_name == "get_product_details":
            return get_product_details(
                product_id=tool_input["product_id"],
                request=request,
            )
        elif tool_name == "compare_items":
            return compare_items(
                item_a_id=tool_input["item_a"],
                item_b_id=tool_input["item_b"],
                request=request,
            )
        elif tool_name == "get_platform_info":
            return get_platform_info(question=tool_input["question"])
        else:
            return {"text": f"Unknown tool: {tool_name}", "data": None}
    except Exception as exc:
        return {
            "text": f"Tool '{tool_name}' encountered an error: {exc}",
            "data": None,
        }
