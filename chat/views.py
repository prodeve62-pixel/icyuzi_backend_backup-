"""
POST /api/chat/

Icyuzi Assistant — conversational Gemini chatbot with smart DB context injection.

Flow:
  1. If the message is a greeting / pure chitchat  →  skip DB, let Gemini chat naturally.
  2. If it looks like a product query              →  extract nouns, search DB.
  3. Relevance filter: keep only products whose *name* (not just description)
     contains a search term — prevents unrelated items polluting the context.
  4. Pass context (if any) to Gemini; omit the context block entirely if empty.

Request body:
  { "message": "...", "history": [{role, parts|content}, ...] }

Backward-compatible alias:
  { "messages": [{role, content}, ...] }

Response:
  { "reply": "Gemini text", "products": [ {id, name, price, ...}, ... ] }
  products is [] for pure-chat turns.
"""
import os
import google.generativeai as genai
from django.db.models import Q
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework import status as http_status


# ─────────────────────────────────────────────────────────────────────────────
# Gemini system instruction
# ─────────────────────────────────────────────────────────────────────────────

SYSTEM_INSTRUCTION = """You are the friendly, human-like AI assistant for Icyuzi Market — \
Rwanda's online marketplace. Have natural, warm conversations.

Behaviour rules:
- If the user says hello or anything social, greet them back warmly and ask how you can help.
- Respond in the same language the user writes in (English or Kinyarwanda).
- ONLY if a "Database Context" block appears in the message should you reference specific \
products. Use it faithfully — never invent names, prices, or shop names.
- If no context block is present and the user asks for a product, tell them we may not have \
it right now and suggest they try the search bar on the site.
- For payments: Icyuzi accepts MTN MoMo Pay and Airtel Money (MoMo number: 641647).
- For delivery: nationwide, typically 1–3 business days in Kigali, 2–5 days upcountry.
- Always quote prices in RWF."""


# ─────────────────────────────────────────────────────────────────────────────
# Intent classification
# ─────────────────────────────────────────────────────────────────────────────

# Exact phrases or prefix-matches that are pure greetings / chitchat
_GREETING_PATTERNS = frozenset({
    'hi', 'hello', 'hey', 'heyy', 'hiya', 'howdy', 'yo', 'sup', 'greetings',
    'good morning', 'good afternoon', 'good evening', 'good night', 'good day',
    # Kinyarwanda
    'muraho', 'bite', 'amakuru', 'mwaramutse', 'mwiriwe', 'uraho',
    # Thanks / pleasantries
    'thanks', 'thank you', 'thank you so much', 'merci', 'asante',
    'ok', 'okay', 'sure', 'great', 'cool', 'nice',
    'how are you', 'how are you doing', "what's up", 'whats up',
    'nice to meet you', 'good to meet you',
})

# Shopping-intent words; at least one must be present for a short (≤3-word) message
# to be treated as a product query.
_SHOPPING_SIGNALS = frozenset({
    'buy', 'purchase', 'order', 'price', 'cost', 'cheap', 'affordable',
    'available', 'stock', 'sell', 'need', 'want', 'find', 'show', 'search',
    'deliver', 'shipping', 'product', 'item',
})

# Words that carry no product-noun information and are stripped before DB search
_FILLER_WORDS = frozenset({
    'i', 'me', 'my', 'we', 'our', 'you', 'your', 'they', 'their', 'it', 'its',
    'the', 'a', 'an', 'is', 'are', 'was', 'were', 'be', 'been', 'being',
    'do', 'does', 'did', 'have', 'has', 'had',
    'need', 'want', 'looking', 'for', 'find', 'show', 'get', 'buy', 'sell',
    'can', 'could', 'would', 'should', 'will', 'may', 'might',
    'what', 'which', 'how', 'why', 'when', 'where', 'who',
    'please', 'some', 'any', 'in', 'on', 'at', 'to', 'from',
    'with', 'about', 'of', 'and', 'or', 'but', 'not', 'no',
    'much', 'many', 'more', 'most', 'very', 'just', 'also', 'too',
    'good', 'bad', 'nice', 'great', 'best', 'new', 'cheap', 'price',
    'search', 'like', 'here', 'there', 'that', 'this', 'these', 'those',
    'available', 'stock', 'order', 'purchase',
})

# Multi-word shopping phrases to strip before noun extraction
_SHOPPING_PHRASES = (
    "i'm looking for", 'i am looking for', 'looking for',
    'do you have', 'do you sell', 'can i buy', 'where can i get',
    'how much is', 'how much are', 'how much does',
    'show me', 'find me', 'i need', 'i want',
)


def _is_conversational(message: str) -> bool:
    """
    Return True when the message is a greeting / chitchat that needs no DB lookup.
    A message is conversational if:
      - it exactly matches (or starts with) a known greeting pattern, OR
      - it is ≤ 2 words and contains no shopping-signal word.
    """
    text = message.strip().lower().rstrip('!.')

    if text in _GREETING_PATTERNS:
        return True
    for pattern in _GREETING_PATTERNS:
        if text.startswith(pattern + ' ') or text.startswith(pattern + ','):
            return True

    words = set(text.split())
    if len(words) <= 2 and not (words & _SHOPPING_SIGNALS):
        return True

    return False


def _extract_search_terms(message: str) -> list:
    """
    Strip shopping-intent phrases and filler words; return probable product nouns.
    E.g. "do you have Samsung phones?" → ["samsung", "phones"]
    """
    text = message.lower()
    for phrase in _SHOPPING_PHRASES:
        text = text.replace(phrase, ' ')

    tokens = [w.strip('?.,!()"\'-') for w in text.split()]
    return [w for w in tokens if len(w) > 2 and w not in _FILLER_WORDS]


# ─────────────────────────────────────────────────────────────────────────────
# DB product lookup + relevance filter
# ─────────────────────────────────────────────────────────────────────────────

def _fetch_relevant_products(search_terms: list) -> tuple:
    """
    Search active products from visible shops and return (products, context_string).

    Two-stage relevance:
      1. Wide DB query: name_en OR name_rw OR description_en contains any term.
      2. Name-level filter: keep only products where at least one term appears in
         name_en or name_rw. This removes description-only matches where a product
         tangentially mentions the keyword (e.g. "good for use in your car") but is
         actually something unrelated like a smartwatch.
    """
    from products.models import Product
    from users.models import VendorProfile
    from products.views import _public_shop_q

    if not search_terms:
        return [], ''

    visible_vendors = VendorProfile.objects.filter(_public_shop_q()).values('user_id')

    q = Q()
    for term in search_terms[:6]:
        q |= (
            Q(name_en__icontains=term)
            | Q(name_rw__icontains=term)
            | Q(description_en__icontains=term)
        )

    candidates = list(
        Product.objects
        .filter(is_active=True, vendor_id__in=visible_vendors)
        .filter(q)
        .select_related('vendor__vendor_profile', 'category')
        .prefetch_related('images')
        .order_by('-view_count', '-like_count')
        [:20]  # over-fetch before the name filter
    )

    # Name-level relevance filter
    def _name_matches(product) -> bool:
        combined_name = (product.name_en + ' ' + product.name_rw).lower()
        return any(term in combined_name for term in search_terms)

    relevant = [p for p in candidates if _name_matches(p)][:5]

    if not relevant:
        return [], ''

    lines = []
    for p in relevant:
        try:
            shop = p.vendor.vendor_profile.shop_name
        except Exception:
            shop = 'Unknown Shop'
        lines.append(f"- {p.name_en} ({int(p.price):,} RWF, Shop: {shop})")

    context = "Database Context (use this to answer the user's product question):\n" + "\n".join(lines)
    return relevant, context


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
    Accept {role/parts} (native Gemini) or {role/content} (legacy Claude) format.
    Maps "assistant" → "model".  Drops any entry with an invalid role.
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
        if parts:
            result.append({'role': role, 'parts': parts})
    return result


# ─────────────────────────────────────────────────────────────────────────────
# View
# ─────────────────────────────────────────────────────────────────────────────

@api_view(['POST'])
@permission_classes([AllowAny])
def chat_endpoint(request):
    """POST /api/chat/"""
    # ── Parse payload ──────────────────────────────────────────────────────
    message = request.data.get('message', '')
    history = request.data.get('history', [])

    # Backward compat: accept old {"messages": [...]} array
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

    # ── Smart context injection ────────────────────────────────────────────
    products = []
    if _is_conversational(message):
        # Pure greeting/chitchat — no DB query, no context block in prompt
        prompt = message
    else:
        search_terms = _extract_search_terms(message)
        products, context = _fetch_relevant_products(search_terms)
        prompt = f"{context}\n\nUser: {message}" if context else message

    # ── Call Gemini ────────────────────────────────────────────────────────
    try:
        genai.configure(api_key=api_key)
        model = genai.GenerativeModel(
            model_name='gemini-1.5-flash',
            system_instruction=SYSTEM_INSTRUCTION,
        )
        chat = model.start_chat(history=_to_gemini_history(history))
        gemini_response = chat.send_message(prompt)

        return Response({
            'reply': gemini_response.text,
            'products': _serialize_products(products, request),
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
