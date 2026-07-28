"""
Icyuzi Market MCP server.

Exposes the marketplace as MCP tools over Streamable HTTP, so the catalogue is
reusable by any MCP client — the Icyuzi chat assistant is the first consumer,
not the only possible one. That reusability is the reason this is a separate
service rather than functions wired into one Django view.

Run locally:
    DJANGO_API_BASE_URL=http://localhost:8000/api \
    DJANGO_API_TOKEN=<INTERNAL_API_TOKEN> \
    python server.py

Environment
-----------
DJANGO_API_BASE_URL   required — Django API root, including /api
DJANGO_API_TOKEN      required — must equal INTERNAL_API_TOKEN on Django
PORT                  optional — listen port (default 8080; Railway sets this)
HOST                  optional — bind address (default 0.0.0.0)

Every tool returns a dict with a `message` field written for a language model
to read aloud, plus structured data for the caller to render as cards. Empty
results and bad IDs are normal return values, never exceptions.
"""
from __future__ import annotations

import json
import logging
import os
from typing import Optional

from fastmcp import FastMCP

from client import safe_call

logging.basicConfig(
    level=logging.INFO,
    format='[%(levelname)s] %(name)s: %(message)s',
)
logger = logging.getLogger('mcp.server')

mcp = FastMCP(
    name='icyuzi-marketplace',
    instructions=(
        'Tools for Icyuzi Market, an online marketplace in Rwanda. Use them to '
        'look up real products, shops, categories and prices before answering a '
        'shopper. All prices are in Rwandan Francs (RWF). Never invent a '
        'product, price, shop or ID that a tool did not return.'
    ),
)


DEFAULT_RESULT_LIMIT = 20
MAX_RESULT_LIMIT = 40


def _clamp_limit(limit: Optional[int]) -> int:
    if not limit:
        return DEFAULT_RESULT_LIMIT
    try:
        return max(1, min(int(limit), MAX_RESULT_LIMIT))
    except (TypeError, ValueError):
        return DEFAULT_RESULT_LIMIT


def _as_id_list(value) -> list[int]:
    """Normalise an id list that a model may have stringified.

    Models often send `"[5, 4]"` or `"5,4"` where the schema asks for an array.
    Rejecting those wastes a whole round trip on the model correcting itself,
    so accept the common shapes and move on.
    """
    if isinstance(value, str):
        text = value.strip()
        try:
            parsed = json.loads(text)
            value = parsed if isinstance(parsed, list) else [parsed]
        except ValueError:
            value = [part for part in text.strip('[]').replace(',', ' ').split() if part]
    if not isinstance(value, (list, tuple)):
        value = [value]

    ids = []
    for item in value:
        try:
            ids.append(int(float(item)))
        except (TypeError, ValueError):
            continue
    return ids


@mcp.tool
def search_products(
    query: str,
    category: Optional[str] = None,
    min_price: Optional[int] = None,
    max_price: Optional[int] = None,
    location: Optional[str] = None,
    limit: int = DEFAULT_RESULT_LIMIT,
) -> dict:
    """Search products for sale on Icyuzi Market.

    Use this whenever a shopper describes something they want to buy. Prices are
    in RWF; pass a budget like "under 200,000 RWF" as max_price=200000.

    Put only the product itself in `query`. Words like cheap, cheapest,
    affordable or best describe a budget, not a product — pass them as
    `max_price` instead. Searching for "cheap hotel room" finds nothing;
    searching "hotel room" with max_price does.

    Args:
        query: What the shopper is looking for, e.g. "phone", "blender", "inkweto".
        category: Restrict to a category name. Only use one that list_categories
            returned — an unknown category is ignored rather than applied.
        min_price: Lowest acceptable price in RWF.
        max_price: Highest acceptable price in RWF (a shopper's budget).
        location: A Rwandan district or province, e.g. "Kigali". Products from
            shops there rank higher; it is a preference, not a hard filter.
        limit: Maximum products to return (1-40, default 20).

    Returns:
        found, products[] (id, name, price, price_formatted, image, shop_name,
        stock, is_verified, vendor_tier), and a message summarising the outcome.
    """
    return safe_call('search-products/', payload={
        'query': query,
        'category': category,
        'min_price': min_price,
        'max_price': max_price,
        'location': location,
        'limit': _clamp_limit(limit),
    }, empty_key='products')


@mcp.tool
def get_product_details(product_id: int) -> dict:
    """Get full details for one product: price, seller, images, description, stock.

    Use after search_products when the shopper asks about a specific item.

    Args:
        product_id: The product's numeric id, from a previous tool result.

    Returns:
        found, product (with description_full and stock), and a message. If the
        product does not exist or is inactive, found is false — say so rather
        than guessing.
    """
    return safe_call(
        f'products/{int(product_id)}/', method='GET', empty_key='product',
    )


@mcp.tool
def compare_products(product_ids: list[int] | str) -> dict:
    """Compare two or three products side by side.

    Each product comes back with a comparison_label badge (BEST_VALUE,
    MOST_POPULAR, PREMIUM_PICK or HIGHEST_RATED) so you can justify a
    recommendation on price, popularity, vendor tier or rating.

    Only pass ids that a previous tool result actually returned. Never guess an
    id — if you don't have real ones, call search_products first.

    Args:
        product_ids: Two or three product ids taken from an earlier tool result.

    Returns:
        found, products[] with comparison_label set, and a message.
    """
    ids = _as_id_list(product_ids)[:3]
    if len(ids) < 2:
        return {
            'found': 0,
            'products': [],
            'message': (
                'Comparing needs at least two product ids. Search for the '
                'products first, then pass the ids the search returned.'
            ),
        }
    return safe_call('compare/', payload={'product_ids': ids}, empty_key='products')


@mcp.tool
def get_vendor_profile(vendor_id: int) -> dict:
    """Get a shop's profile: name, location, verification status, and its listings.

    Use when a shopper asks who is selling something, whether a shop is
    trustworthy, or what else a shop stocks.

    Args:
        vendor_id: The shop's numeric id (the `id` on a shop result).

    Returns:
        found, vendor (shop_name, handle, url, district, is_verified,
        vendor_tier, whatsapp_number, products[], product_count), and a message.
        Shops whose subscription has lapsed are not publicly visible and return
        found=false.
    """
    return safe_call(
        f'vendors/{int(vendor_id)}/', method='GET', empty_key='vendor',
    )


@mcp.tool
def find_shops(query: str, location: Optional[str] = None) -> dict:
    """Find shops by what they sell, their name, category, or location.

    Matches against the products a shop lists as well as its own details, so
    "electronics shops" finds phone sellers even if the shop isn't named
    "electronics".

    Args:
        query: What the shop should sell, or its name.
        location: A Rwandan district or province, e.g. "Kigali". Shops there
            are listed first.

    Returns:
        found, shops[], and a message.
    """
    return safe_call('find-shops/', payload={
        'query': query,
        'location': location,
    }, empty_key='shops')


@mcp.tool
def list_categories() -> dict:
    """List the product categories available on Icyuzi Market.

    Use when a search comes up empty and you want to steer the shopper toward
    something the marketplace actually stocks.

    Returns:
        found, categories[] (names), and a message.
    """
    return safe_call('categories/', method='GET', empty_key='categories')


@mcp.tool
def get_recommendations(
    category: Optional[str] = None,
    max_price: Optional[int] = None,
    min_price: Optional[int] = None,
    query: Optional[str] = None,
    location: Optional[str] = None,
    limit: int = DEFAULT_RESULT_LIMIT,
) -> dict:
    """Recommend products by category and budget.

    Use for open-ended asks like "what's good under 50,000 RWF?" or "show me
    something in beauty". Falls back to the most popular visible products when
    the filters are broad.

    Args:
        category: Category to recommend within, e.g. "Fashion".
        max_price: Budget ceiling in RWF.
        min_price: Budget floor in RWF.
        query: Optional keyword to bias the recommendations.
        location: A Rwandan district or province to prefer, e.g. "Kigali".
        limit: Maximum products to return (1-40, default 20).

    Returns:
        found, products[], and a message.
    """
    return safe_call('recommendations/', payload={
        'category': category,
        'max_price': max_price,
        'min_price': min_price,
        'query': query,
        'location': location,
        'limit': _clamp_limit(limit),
    }, empty_key='products')


@mcp.tool
def get_platform_info(question: str) -> dict:
    """Answer questions about how Icyuzi Market works.

    Covers payment (MTN MoMo / Airtel Money), delivery, returns, and vendor
    subscription plans. Use this instead of guessing at policy.

    Args:
        question: The shopper's question, e.g. "how do I pay?".

    Returns:
        found, info (the relevant policy data), and a message.
    """
    return safe_call('platform-info/', payload={'question': question}, empty_key='info')


def main() -> None:
    host = os.environ.get('HOST', '0.0.0.0')
    port = int(os.environ.get('PORT', '8080'))

    if not os.environ.get('DJANGO_API_BASE_URL'):
        logger.warning(
            'DJANGO_API_BASE_URL is not set — every tool will return an '
            '"unreachable" message until it is.'
        )
    if not os.environ.get('DJANGO_API_TOKEN'):
        logger.warning(
            'DJANGO_API_TOKEN is not set — Django will reject every call. It '
            'must match INTERNAL_API_TOKEN on the Django service.'
        )

    logger.info('Icyuzi MCP server starting on %s:%s (Streamable HTTP)', host, port)
    mcp.run(transport='http', host=host, port=port)


if __name__ == '__main__':
    main()
