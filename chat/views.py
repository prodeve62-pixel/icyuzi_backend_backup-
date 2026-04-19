"""
POST /api/chat/

Icyuzi Assistant — Gemini agent with native function calling.

Architecture:
  - Gemini decides when to call search_inventory (no heuristic intent detection).
  - The system instruction restricts tool calls to explicit product queries.
  - The agentic loop handles multi-step tool use and returns the final reply.

Request body:
  { "message": "...", "history": [{"role": "user"|"model", "parts": ["..."]}, ...] }

Backward-compatible alias (frontend can also send the old messages[] format):
  { "messages": [{"role": "user"|"assistant", "content": "..."}, ...] }

Response:
  { "reply": "Gemini text", "products": [{id, name, price, ...}, ...] }
  products is [] for conversational turns.
"""
import os
import google.generativeai as genai
from django.db.models import Q
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework import status as http_status


# ─────────────────────────────────────────────────────────────────────────────
# System instruction
# ─────────────────────────────────────────────────────────────────────────────

SYSTEM_INSTRUCTION = """You are the friendly AI assistant for Icyuzi Market, Rwanda's \
online marketplace. You are conversational and remember previous messages in the chat.

Rules:
- Have natural conversations. If the user says "hello", "you are kidding", or anything \
social, reply naturally WITHOUT calling any tool.
- Call search_inventory ONLY when the user explicitly wants to find, buy, browse, or \
get the price of a specific product. Phrases like "do you have X", "I need X", \
"show me X", or "how much is X" are product queries.
- After a tool call, tell the user exactly how many products were found and describe them \
naturally. Never invent product names, prices, or shop names beyond what the tool returned.
- If the tool returns an empty list, apologise and suggest the user try the search bar on \
the Icyuzi website.
- Respond in the same language the user writes in (English or Kinyarwanda).
- Payment: MTN MoMo Pay and Airtel Money (MoMo number: 641647).
- Delivery: nationwide, 1–3 business days in Kigali, 2–5 days upcountry. Prices in RWF."""


# ─────────────────────────────────────────────────────────────────────────────
# Tool schema (explicit proto definition — more reliable than docstring parsing)
# ─────────────────────────────────────────────────────────────────────────────

_SEARCH_TOOL = genai.protos.Tool(
    function_declarations=[
        genai.protos.FunctionDeclaration(
            name='search_inventory',
            description=(
                'Search the Icyuzi Market product database. '
                'Call this ONLY when the user explicitly wants to find, buy, or browse products. '
                'Do NOT call for greetings, thanks, or general conversation.'
            ),
            parameters=genai.protos.Schema(
                type=genai.protos.Type.OBJECT,
                properties={
                    'query': genai.protos.Schema(
                        type=genai.protos.Type.STRING,
                        description=(
                            'The core product noun(s) to search for. '
                            'Strip filler — pass "Samsung phone" not "do you have Samsung phones".'
                        ),
                    ),
                    'category': genai.protos.Schema(
                        type=genai.protos.Type.STRING,
                        description='Optional category filter, e.g. "phones", "laptops", "fashion".',
                    ),
                },
                required=['query'],
            ),
        )
    ]
)


# ─────────────────────────────────────────────────────────────────────────────
# Search implementation
# ─────────────────────────────────────────────────────────────────────────────

# Words that mark a product as an accessory
_ACCESSORY_WORDS = frozenset({
    'case', 'charger', 'cable', 'cover', 'strap', 'holder',
    'adapter', 'screen protector', 'pouch', 'sleeve', 'dock',
})


def _search_inventory_db(query: str, category: str = None) -> tuple:
    """
    Execute the DB search and return (orm_products, tool_result_list).

    Relevance is scored in Python after a broad DB fetch so the SQL stays simple:
      10 — name directly contains the query and is NOT an accessory
       6 — name matches and IS an accessory (user explicitly asked for it)
       4 — description match, not an accessory
       1 — description match but is an accessory (lowest priority)

    This prevents "phone charger" from outranking "Samsung Galaxy" when the
    user searches for "phone".
    """
    from products.models import Product
    from users.models import VendorProfile
    from products.views import _public_shop_q

    visible_vendors = VendorProfile.objects.filter(_public_shop_q()).values('user_id')

    # Wide initial filter (name + description + optional category)
    search_q = (
        Q(name_en__icontains=query)
        | Q(name_rw__icontains=query)
        | Q(description_en__icontains=query)
    )
    if category:
        search_q |= Q(category__name_en__icontains=category)

    candidates = list(
        Product.objects
        .filter(is_active=True, vendor_id__in=visible_vendors)
        .filter(search_q)
        .select_related('vendor__vendor_profile', 'category')
        .prefetch_related('images')
        .order_by('-view_count', '-like_count')
        [:20]  # over-fetch; Python ranking narrows to 5
    )

    # Determine whether the query itself is asking for an accessory
    query_lower = query.lower()
    query_wants_accessory = any(w in query_lower for w in _ACCESSORY_WORDS)

    def _score(product) -> int:
        name = (product.name_en + ' ' + product.name_rw).lower()
        name_matches = query_lower in name
        is_accessory = any(w in name for w in _ACCESSORY_WORDS)

        if name_matches and (not is_accessory or query_wants_accessory):
            return 10
        if name_matches and is_accessory:
            return 6
        if not is_accessory:
            return 4
        return 1  # description-only match on an accessory

    candidates.sort(key=_score, reverse=True)
    top = candidates[:5]

    # Build the JSON-serialisable tool result Gemini will read
    tool_result = []
    for p in top:
        try:
            shop = p.vendor.vendor_profile.shop_name
        except Exception:
            shop = 'Unknown Shop'
        tool_result.append({
            'id': p.id,
            'name': p.name_en,
            'price': f"{int(p.price):,} RWF",
            'shop': shop,
            'category': p.category.name_en if p.category else None,
            'in_stock': p.stock > 0,
        })

    return top, tool_result


# ─────────────────────────────────────────────────────────────────────────────
# Product serialisation for frontend cards
# ─────────────────────────────────────────────────────────────────────────────

def _serialize_products(products: list, request) -> list:
    result = []
    for p in products:
        images = list(p.images.all())
        main_image = next((img for img in images if img.is_main), images[0] if images else None)
        image_url = None
        if main_image and main_image.image:
            try:
                image_url = request.build_absolute_uri(main_image.image.url)
            except Exception:
                image_url = main_image.image.url

        shop_name = None
        try:
            shop_name = p.vendor.vendor_profile.shop_name
        except Exception:
            pass

        result.append({
            'id': p.id,
            'name': p.name_en,
            'price': float(p.price),
            'price_formatted': f"{int(p.price):,} RWF",
            'shop_name': shop_name,
            'image': image_url,
            'category': p.category.name_en if p.category else None,
            'stock': p.stock,
        })
    return result


# ─────────────────────────────────────────────────────────────────────────────
# History normalisation
# ─────────────────────────────────────────────────────────────────────────────

def _to_gemini_history(history: list) -> list:
    """
    Accept {role/parts} (Gemini native) or {role/content} (legacy) format.
    Maps "assistant" → "model". Skips invalid roles.
    Only includes text-only turns — function call internals stay server-side.
    """
    result = []
    for msg in history:
        role = msg.get('role', 'user')
        if role == 'assistant':
            role = 'model'
        if role not in ('user', 'model'):
            continue
        parts = msg.get('parts') or msg.get('content', '')
        if isinstance(parts, str):
            parts = [parts]
        # Keep only string parts (skip any stale function_call parts from old sessions)
        text_parts = [p for p in parts if isinstance(p, str) and p.strip()]
        if text_parts:
            result.append({'role': role, 'parts': text_parts})
    return result


# ─────────────────────────────────────────────────────────────────────────────
# View
# ─────────────────────────────────────────────────────────────────────────────

_MAX_TOOL_LOOPS = 4  # safety cap against infinite function-call loops


@api_view(['POST'])
@permission_classes([AllowAny])
def chat_endpoint(request):
    """POST /api/chat/"""
    # ── Parse payload ──────────────────────────────────────────────────────
    message = request.data.get('message', '')
    history = request.data.get('history', [])

    # Backward compat: old {"messages": [...]} format
    if not message:
        messages = request.data.get('messages', [])
        if messages:
            last = messages[-1]
            if last.get('role') == 'user':
                message = last.get('content', '')
                history = messages[:-1]

    if not message:
        return Response(
            {'error': 'message field is required.'},
            status=http_status.HTTP_400_BAD_REQUEST,
        )

    # ── API key ────────────────────────────────────────────────────────────
    api_key = os.environ.get('GEMINI_API_KEY')
    if not api_key:
        return Response(
            {'error': 'AI service is not configured.'},
            status=http_status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    # ── Gemini agent loop ──────────────────────────────────────────────────
    try:
        genai.configure(api_key=api_key)
        model = genai.GenerativeModel(
            model_name='gemini-1.5-flash',
            tools=[_SEARCH_TOOL],
            system_instruction=SYSTEM_INSTRUCTION,
        )
        chat = model.start_chat(history=_to_gemini_history(history))
        response = chat.send_message(message)

        found_products = []  # ORM objects from the last tool call

        for _ in range(_MAX_TOOL_LOOPS):
            # Collect any function calls from this response
            fn_calls = [
                part.function_call
                for part in response.parts
                if hasattr(part, 'function_call') and part.function_call.name
            ]

            if not fn_calls:
                break  # Pure text response — we're done

            # Execute every requested tool call and collect responses
            fn_response_parts = []
            for fn_call in fn_calls:
                fn_args = dict(fn_call.args)

                if fn_call.name == 'search_inventory':
                    orm_products, tool_result = _search_inventory_db(
                        query=fn_args.get('query', ''),
                        category=fn_args.get('category'),
                    )
                    found_products = orm_products  # last call wins
                else:
                    tool_result = []  # unknown tool — return empty

                fn_response_parts.append(
                    genai.protos.Part(
                        function_response=genai.protos.FunctionResponse(
                            name=fn_call.name,
                            response={'result': tool_result},
                        )
                    )
                )

            # Feed all tool results back and continue the loop
            response = chat.send_message(fn_response_parts)

        return Response({
            'reply': response.text,
            'products': _serialize_products(found_products, request),
        })

    except Exception as exc:
        cls = type(exc).__name__
        if 'ResourceExhausted' in cls:
            return Response(
                {'error': 'AI service is busy. Please try again in a moment.'},
                status=http_status.HTTP_429_TOO_MANY_REQUESTS,
            )
        if 'PermissionDenied' in cls or 'Unauthenticated' in cls or 'InvalidArgument' in cls:
            return Response(
                {'error': 'AI service authentication failed.'},
                status=http_status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return Response(
            {'error': f'AI service error: {exc}'},
            status=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
