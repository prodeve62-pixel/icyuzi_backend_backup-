"""
POST /api/chat/  →  ai_assistant view

Icyuzi AI Assistant — Phase 1 router with persistent session memory.

Flow per turn:
  1. Resolve / create ChatSession (anonymous or attached to request.user).
  2. Append the user message to the session.
  3. Preprocess: detect language (sticky on the session), brand-correct typos.
  4. Classify intent via Gemini, passing the last 6 turns as context.
  5. Dispatch:
       product_search   → tools.search_products(...)
       shop_search      → tools.find_shops(...)
       product_compare  → tools.compare_items(...)
       general_chat     → Gemini free-form reply (FAQ shortcut for "how do I…")
  6. Append the assistant turn and emit the rich frontend contract:
       {
         text, products, shops, suggestions, corrected_query,
         session_id, language, intent,
       }

The legacy {type, data, intent} envelope is gone — frontend (FloatingChatbot)
already expects the rich shape.
"""

import json
import logging
import os
import re

from rest_framework import status as http_status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from .models import ChatMessage, ChatSession, UserBehaviorEvent
from .preprocess import detect_language, expand_query
from . import tools
from . import search as hybrid

logger = logging.getLogger(__name__)

# Override via the GEMINI_MODEL env var when Google retires the default.
# Retired (404 on v1beta): 'gemini-1.5-flash', 'gemini-1.5-pro', 'gemini-2.0-flash'.
# Current GA on v1beta as of 2026-05: gemini-2.5-flash (default),
# gemini-2.5-flash-lite, gemini-2.5-pro.
_MODEL_NAME = os.environ.get('GEMINI_MODEL', 'gemini-2.5-flash')
_GEMINI_TIMEOUT = 12  # seconds — prevents a stuck request from holding a worker
_HISTORY_TURNS = 6    # how many prior messages to include in the classifier prompt

_VALID_INTENTS = {'product_search', 'shop_search', 'product_compare', 'general_chat'}

_DEFAULT_INTENT = {
    'intent': 'general_chat',
    'product': '',
    'location': '',
    'price_range': '',
    'product_ids': [],
}


# ─── Gemini helpers ─────────────────────────────────────────────────────── #

def _get_client():
    """Return a configured google-genai Client, or None if no API key is set."""
    from google import genai
    from google.genai import types as gtypes
    api_key = os.environ.get('GEMINI_API_KEY')
    if not api_key:
        logger.warning(
            'GEMINI_API_KEY is not set — chat will return the offline '
            'fallback. Add the env var in Railway and redeploy.'
        )
        return None
    return genai.Client(
        api_key=api_key,
        http_options=gtypes.HttpOptions(timeout=_GEMINI_TIMEOUT),
    )


_FENCE_RE = re.compile(r'```(?:json)?\s*(.*?)\s*```', re.DOTALL)
_JSON_BLOCK_RE = re.compile(r'\{[^{}]*\}', re.DOTALL)


def _extract_json(text):
    """Pull a JSON object out of arbitrary Gemini output."""
    text = (text or '').strip()
    if not text:
        return ''
    fence_match = _FENCE_RE.search(text)
    if fence_match:
        text = fence_match.group(1).strip()
    if not text.startswith('{'):
        block = _JSON_BLOCK_RE.search(text)
        if block:
            text = block.group(0)
    return text.replace("'", '"')


def _format_history(messages):
    """Convert ChatMessage rows to a compact prompt prefix."""
    if not messages:
        return ''
    lines = []
    for m in messages:
        speaker = 'Customer' if m.role == 'user' else 'Assistant'
        snippet = (m.content or '')[:300]
        lines.append(f'{speaker}: {snippet}')
    return 'Recent conversation (oldest first):\n' + '\n'.join(lines) + '\n\n'


# ─── Intent classifier ─────────────────────────────────────────────────── #

_CLASSIFIER_PROMPT = (
    "You are Icyuzi Market's AI assistant. Classify the user's latest message "
    "into ONE of: product_search, shop_search, product_compare, general_chat.\n\n"
    "Rules:\n"
    "- product_search: user wants to find products (\"show phones\", \"erekana telefoni\").\n"
    "- shop_search:    user wants to find vendors/stores (\"shops in Kigali\", \"amaduka\").\n"
    "- product_compare: user wants to compare 2+ items (\"compare X and Y\").\n"
    "- general_chat:   greetings, thanks, how-does-this-work, anything else.\n\n"
    "Also extract:\n"
    "- product:    main keyword they care about (e.g. \"samsung phone\")\n"
    "- location:   province/district/sector if mentioned (e.g. \"Kigali\")\n"
    "- price_range: free-form like \"under 100000\" or \"50000-150000\" if mentioned\n"
    "- product_ids: list of integer product IDs the user names (empty list if none)\n\n"
    "Kinyarwanda hints (informal phrasings, do NOT echo the gloss):\n"
    "- \"telefone idahenze\"     → cheap phone        (product_search)\n"
    "- \"mudasobwa nshya\"        → new laptop         (product_search)\n"
    "- \"amaduka i Kigali\"       → shops in Kigali    (shop_search)\n"
    "- \"gereranya iPhone na Tecno\" → compare iPhone vs Tecno (product_compare)\n"
    "- \"ndashaka inkweto z'umuhungu\" → I want boys' shoes (product_search)\n"
    "- \"kuntu kugura?\" / \"gute mfasha?\" → how to buy / how do I → general_chat\n\n"
    "Return ONLY strict JSON:\n"
    '{"intent": "...", "product": "...", "location": "...", "price_range": "...", "product_ids": []}'
)


def classify_intent(message, history_messages=None):
    """Return a sanitised intent dict (with `product_ids` list)."""
    from google.genai import types as gtypes
    client = _get_client()
    if client is None:
        return _heuristic_intent(message)

    prompt_parts = [_CLASSIFIER_PROMPT]
    if history_messages:
        prompt_parts.append(_format_history(history_messages))
    prompt_parts.append(f'User message: "{message}"')
    full_prompt = '\n\n'.join(prompt_parts)

    try:
        resp = client.models.generate_content(
            model=_MODEL_NAME,
            contents=full_prompt,
            config=gtypes.GenerateContentConfig(
                response_mime_type='application/json',
                thinking_config=gtypes.ThinkingConfig(thinking_budget=0),
            ),
        )
        raw = (resp.text or '').strip()
        parsed = json.loads(_extract_json(raw))
    except Exception as exc:
        logger.exception('classify_intent failed: %s', exc)
        return _heuristic_intent(message)

    if not isinstance(parsed, dict):
        return _heuristic_intent(message)

    intent = str(parsed.get('intent') or '').strip().lower()
    if intent not in _VALID_INTENTS:
        intent = 'general_chat'

    product_ids = parsed.get('product_ids') or []
    if not isinstance(product_ids, list):
        product_ids = []
    product_ids = [int(x) for x in product_ids if isinstance(x, (int, str)) and str(x).isdigit()]

    return {
        'intent': intent,
        'product': str(parsed.get('product') or ''),
        'location': str(parsed.get('location') or ''),
        'price_range': str(parsed.get('price_range') or ''),
        'product_ids': product_ids,
    }


_GREETING_RE = re.compile(
    r'^(hello|hi|hey|muraho|mwaramutse|mwiriwe|amakuru|good\s+(morning|afternoon|evening))[\s!?,.:]*$',
    re.I,
)
_SHOP_RE = re.compile(r'\b(shop|store|amaduka|iduka|vendor|seller)\b', re.I)
_COMPARE_RE = re.compile(r'\b(compare|gereranya|vs|versus)\b', re.I)


def _heuristic_intent(message):
    """No-Gemini fallback. Rough but always returns a sane shape."""
    text = (message or '').strip()
    intent = 'general_chat'
    if _GREETING_RE.match(text):
        intent = 'general_chat'
    elif _COMPARE_RE.search(text):
        intent = 'product_compare'
    elif _SHOP_RE.search(text):
        intent = 'shop_search'
    elif text:
        intent = 'product_search'
    return {**_DEFAULT_INTENT, 'intent': intent, 'product': text}


# ─── Price range parsing ───────────────────────────────────────────────── #

_NUM_RE = re.compile(r'(\d{1,3}(?:[,.]?\d{3})+|\d+)')


def _parse_price_range(price_str):
    """Best-effort extraction of (min, max) RWF from arbitrary text."""
    if not price_str:
        return None, None
    text = price_str.lower()

    nums = [int(n.replace(',', '').replace('.', '').replace(' ', ''))
            for n in _NUM_RE.findall(text)]
    if not nums:
        return None, None

    # "under X" / "below X" / "less than X" / "munsi ya X"
    if re.search(r'\b(under|below|less\s*than|munsi)\b', text):
        return None, nums[0]
    # "over X" / "above X" / "more than X" / "hejuru ya X"
    if re.search(r'\b(over|above|more\s*than|hejuru)\b', text):
        return nums[0], None
    # "between X and Y" / "X to Y" / "X-Y" / "from X to Y"
    if len(nums) >= 2:
        return nums[0], nums[1]
    return None, nums[0]


# ─── Reply generation (general_chat) ───────────────────────────────────── #

_GENERAL_CHAT_TEMPLATE = (
    "You are the Icyuzi Market AI assistant — a bilingual (English & Kinyarwanda) "
    "shopping companion for Rwanda. Reply ONLY in {lang_label}.\n"
    "Be friendly, concise (2-4 short sentences), and steer the user toward what "
    "they can do here: search products, compare prices, find verified shops.\n"
    "If the user asks about delivery, payment, returns, or how to sell on "
    "Icyuzi, give a short factual answer.\n\n"
    "{history}"
    "User: {message}"
)

_OFFLINE_FALLBACK = {
    'en': "I can't reach the AI brain right now — please try again in a moment.",
    'rw': "Ubu sinshobora gufata ubwenge bw'ubukorano — gerageza nyuma y'umunota.",
}

_PLATFORM_FAQ_RE = re.compile(
    r'\b(how\s+(do\s+i|to)|delivery|deliver|pay|payment|momo|airtel|return|refund|'
    r'sell|vendor|register|subscription|kugura|kwishyura|kugeza|kugurisha|'
    r'gute|inama)\b',
    re.I,
)


def general_chat(message, language, history_messages):
    """Free-form Gemini reply, sticky to the session language."""
    if _PLATFORM_FAQ_RE.search(message or ''):
        # Cheap path for FAQ-style questions: bypass Gemini and return the
        # canned platform info — accurate, no hallucination, no quota burn.
        info = tools.get_platform_info(message)
        return info.get('text') or _OFFLINE_FALLBACK[language]

    from google.genai import types as gtypes
    client = _get_client()
    if client is None:
        return _OFFLINE_FALLBACK[language]

    lang_label = 'Kinyarwanda' if language == 'rw' else 'English'
    prompt = _GENERAL_CHAT_TEMPLATE.format(
        lang_label=lang_label,
        history=_format_history(history_messages),
        message=message,
    )
    try:
        resp = client.models.generate_content(
            model=_MODEL_NAME,
            contents=prompt,
            config=gtypes.GenerateContentConfig(
                thinking_config=gtypes.ThinkingConfig(thinking_budget=0),
            ),
        )
        text = (resp.text or '').strip()
        return text or _OFFLINE_FALLBACK[language]
    except Exception as exc:
        logger.exception('general_chat failed: %s', exc)
        return _OFFLINE_FALLBACK[language]


# ─── Suggestion chips ──────────────────────────────────────────────────── #

_SUGGESTIONS = {
    'product_search': {
        'en': ['Cheaper options', 'Different brand', 'Compare top picks'],
        'rw': ['Birahendutse', 'Ubundi bwoko', 'Gereranya'],
    },
    'shop_search': {
        'en': ['View their products', 'Browse more shops'],
        'rw': ['Reba ibicuruzwa', 'Andi maduka'],
    },
    'product_compare': {
        'en': ['More options', 'Cheapest pick', 'Premium picks'],
        'rw': ['Ibindi', 'Irahendutse', 'Byiza cyane'],
    },
    'general_chat': {
        'en': ['Phones', 'Fashion', 'Shops', 'Help'],
        'rw': ['Telefoni', 'Imyambaro', 'Amaduka', 'Gufasha'],
    },
}


def _suggestions_for(intent_name, language):
    return _SUGGESTIONS.get(intent_name, _SUGGESTIONS['general_chat']).get(language, _SUGGESTIONS[intent_name]['en'])


# ─── Search handlers (real implementations) ────────────────────────────── #

def _no_results_text(query, language):
    if language == 'rw':
        return f"Sinshoboye kubona ibicuruzwa byihuje na \"{query}\". Gerageza ijambo rindi."
    return f"I couldn't find products matching \"{query}\". Try a different keyword."


def handle_product_search(intent, language, request):
    """Dispatch to hybrid search + shape the response."""
    query = (intent.get('product') or '').strip()
    if not query:
        return {
            'text': _no_results_text('your search', language),
            'products': [],
            'shops': [],
        }
    min_price, max_price = _parse_price_range(intent.get('price_range') or '')
    location = (intent.get('location') or '').strip() or None
    user = request.user if request.user.is_authenticated else None

    # Phase 2: hybrid search (MySQL FULLTEXT + Gemini embedding rerank +
    # personalisation + location boost). Falls back to keyword-only when
    # embeddings are missing or DB is SQLite.
    products = hybrid.hybrid_search(
        query,
        language=language,
        user=user,
        location=location,
        min_price=min_price,
        max_price=max_price,
        request=request,
    )
    if products:
        if language == 'rw':
            text = f"Nabonye ibicuruzwa {len(products)} bihuje na \"{query}\"."
            if max_price:
                text += f" Munsi ya {max_price:,} RWF."
        else:
            text = f"Found {len(products)} products matching \"{query}\"."
            if max_price:
                text += f" Under {max_price:,} RWF."
    else:
        text = _no_results_text(query, language)

    return {'text': text, 'products': products, 'shops': []}


def handle_shop_search(intent, language, request):
    """Dispatch to tools.find_shops and shape the response."""
    query = (intent.get('product') or 'shop').strip() or 'shop'
    location = (intent.get('location') or '').strip() or None
    result = tools.find_shops(query=query, location=location, request=request)
    shops = result.get('data') or []
    if shops:
        if language == 'rw':
            text = f"Nabonye amaduka {len(shops)}"
            if location:
                text += f" muri {location}"
            text += '.'
        else:
            text = f"Found {len(shops)} shops"
            if location:
                text += f" in {location}"
            text += '.'
    else:
        if language == 'rw':
            text = 'Sinshoboye kubona amaduka. Gerageza ijambo rindi.'
        else:
            text = "I couldn't find any matching shops. Try a different keyword."
    return {'text': text, 'products': [], 'shops': shops}


def handle_compare(intent, language, request):
    """Compare two products and tag each with a `comparison_label` badge
    (BEST_VALUE / MOST_POPULAR / PREMIUM_PICK / HIGHEST_RATED).

    If fewer than 2 IDs were extracted, fall back to running a product
    search and surfacing the top two — then run the same badge logic so
    the frontend always gets meaningful labels.
    """
    ids = list(intent.get('product_ids') or [])
    products = []

    if len(ids) >= 2:
        # Direct path — tools.compare_items already runs assign_comparison_badges.
        result = tools.compare_items(ids[0], ids[1], request=request)
        data = result.get('data') or {}
        a, b = data.get('item_a'), data.get('item_b')
        if a:
            products.append(a)
        if b:
            products.append(b)

    if len(products) < 2 and intent.get('product'):
        # Fall back to hybrid search and badge the top two manually.
        search_dicts = hybrid.hybrid_search(
            intent['product'],
            language=language,
            user=request.user if request.user.is_authenticated else None,
            request=request,
            limit=2,
        )
        if len(search_dicts) >= 2:
            from products.models import Product
            top_ids = [d['id'] for d in search_dicts[:2]]
            id_to_product = {
                p.id: p for p in
                Product.objects.filter(id__in=top_ids)
                .select_related('vendor__vendor_profile', 'category')
                .prefetch_related('reviews')
            }
            ordered = [(d, id_to_product.get(d['id'])) for d in search_dicts[:2]]
            ordered = [(d, p) for d, p in ordered if p is not None]
            tools.assign_comparison_badges([d for d, _ in ordered], [p for _, p in ordered])
            products = [d for d, _ in ordered]

    if len(products) >= 2:
        if language == 'rw':
            text = (
                f"Dore kugereranya: **{products[0].get('name')}** "
                f"({products[0].get('price_formatted')}) na "
                f"**{products[1].get('name')}** "
                f"({products[1].get('price_formatted')})."
            )
        else:
            text = (
                f"Here's a comparison: **{products[0].get('name')}** "
                f"({products[0].get('price_formatted')}) vs "
                f"**{products[1].get('name')}** "
                f"({products[1].get('price_formatted')})."
            )
    else:
        if language == 'rw':
            text = "Sinshoboye kubona ibicuruzwa bihagije byo kugereranya. Mbwira amazina."
        else:
            text = "I couldn't find enough products to compare. Tell me the names you have in mind."
    return {'text': text, 'products': products, 'shops': []}


# ─── Session helpers ───────────────────────────────────────────────────── #

def _resolve_session(request, session_id, language_hint):
    """Get or create a ChatSession. Attaches the authenticated user when
    available so cross-device handoff is possible later.
    """
    user = request.user if request.user.is_authenticated else None
    session = None
    if session_id:
        try:
            # Bad UUIDs raise ValueError; missing rows just return None.
            session = ChatSession.objects.filter(id=session_id).first()
        except (ValueError, TypeError):
            session = None

    if session is None:
        session = ChatSession.objects.create(
            user=user,
            language=language_hint or 'en',
        )
    elif user and session.user_id != getattr(user, 'id', None):
        # Adopt the session under the now-logged-in user.
        session.user = user
        session.save(update_fields=['user'])

    return session


def _recent_messages(session, limit=_HISTORY_TURNS):
    """Last `limit` messages in chronological order."""
    qs = session.messages.order_by('-created_at')[:limit]
    return list(reversed(list(qs)))


# ─── Main router ───────────────────────────────────────────────────────── #

@api_view(['POST'])
@permission_classes([AllowAny])
def ai_assistant(request):
    """POST /api/chat/

    Body:
      {
        "message":    "...",
        "language":   "en" | "rw"   (optional client hint)
        "session_id": "<uuid>"      (optional — created on first turn)
      }

    Response:
      {
        "text":            "...",
        "products":        [...],
        "shops":           [...],
        "suggestions":     ["chip 1", "chip 2"],
        "corrected_query": "samsung" | null,
        "session_id":      "<uuid>",
        "language":        "en" | "rw",
        "intent":          {...}
      }
    """
    raw_message = (request.data.get('message') or '').strip()
    if not raw_message:
        return Response(
            {'error': 'message field is required.'},
            status=http_status.HTTP_400_BAD_REQUEST,
        )

    client_lang = (request.data.get('language') or '').lower().strip()
    if client_lang not in ('en', 'rw'):
        client_lang = None

    session_id = request.data.get('session_id')
    session = _resolve_session(request, session_id, client_lang)

    # Sticky language: detect using the session's current language as the
    # hint, then update if the new message is decisively in the other lang.
    detected_lang = detect_language(raw_message, hint=session.language)
    if detected_lang != session.language:
        session.language = detected_lang
        session.save(update_fields=['language'])

    cleaned, corrected = expand_query(raw_message, language=detected_lang)

    # Save the user turn before classification so it shows in history if
    # the next request fires before this one finishes.
    ChatMessage.objects.create(
        session=session,
        role='user',
        content=raw_message,
    )

    history = _recent_messages(session)
    # Classify on the brand-corrected text — improves recall without hiding
    # the original input from the user.
    intent = classify_intent(corrected or cleaned, history_messages=history)
    logger.info(
        'chat session=%s intent=%s product=%r location=%r',
        session.id, intent['intent'], intent.get('product'), intent.get('location'),
    )

    if intent['intent'] == 'product_search':
        result = handle_product_search(intent, detected_lang, request)
    elif intent['intent'] == 'shop_search':
        result = handle_shop_search(intent, detected_lang, request)
    elif intent['intent'] == 'product_compare':
        result = handle_compare(intent, detected_lang, request)
    else:
        text = general_chat(raw_message, detected_lang, history)
        result = {'text': text, 'products': [], 'shops': []}

    text = result.get('text') or ''
    products = result.get('products') or []
    shops = result.get('shops') or []

    # Persist the assistant turn
    ChatMessage.objects.create(
        session=session,
        role='assistant',
        content=text,
        intent=intent,
    )

    # Log a behavior event for the personalisation re-ranker. Authenticated
    # users only — the FK is non-null, and anonymous events would not help
    # personalisation anyway. Best-effort: never fail the response over it.
    if request.user.is_authenticated:
        try:
            UserBehaviorEvent.objects.create(
                user=request.user,
                event='search',
                query=raw_message[:255],
            )
        except Exception as exc:
            logger.warning('UserBehaviorEvent log (search) failed: %s', exc)

    return Response({
        'text': text,
        'products': products,
        'shops': shops,
        'suggestions': _suggestions_for(intent['intent'], detected_lang),
        'corrected_query': corrected,
        'session_id': str(session.id),
        'language': detected_lang,
        'intent': intent,
    })


# ─── AI product description generator ───────────────────────────────────── #

_DESCRIPTION_PROMPT = """\
You are a product copywriter for Icyuzi Market, a Rwandan e-commerce platform.

Given the product name, category, and optional keywords, write two short product descriptions:
1. `description_en` — natural, professional English (2–4 sentences). Focus on benefits and appeal.
2. `description_rw` — natural, idiomatic Kinyarwanda (2–4 sentences). Do NOT translate word-for-word from English. Write as a native Kinyarwanda speaker would describe the product to a customer at a Rwandan market.

Return ONLY strict JSON with exactly these two keys:
{{"description_en": "...", "description_rw": "..."}}

Product name: {product_name}
Category: {category}
Keywords: {keywords}
"""


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def generate_description(request):
    """
    POST /api/ai/generate-description/

    Body: {
        "product_name": "Wireless Headphones",
        "category": "Electronics",          // optional
        "keywords": "noise cancellation, bass"  // optional
    }

    Response: { "description_en": "...", "description_rw": "..." }
    """
    product_name = (request.data.get('product_name') or '').strip()
    if not product_name:
        return Response(
            {'error': 'product_name is required.'},
            status=http_status.HTTP_400_BAD_REQUEST,
        )

    category = (request.data.get('category') or '').strip() or 'General'
    keywords = (request.data.get('keywords') or '').strip() or 'none'

    from google.genai import types as gtypes
    client = _get_client()
    if client is None:
        return Response(
            {'error': 'AI service is offline. Set GEMINI_API_KEY and redeploy.'},
            status=http_status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    prompt = _DESCRIPTION_PROMPT.format(
        product_name=product_name,
        category=category,
        keywords=keywords,
    )

    try:
        resp = client.models.generate_content(
            model=_MODEL_NAME,
            contents=prompt,
            config=gtypes.GenerateContentConfig(
                response_mime_type='application/json',
                thinking_config=gtypes.ThinkingConfig(thinking_budget=0),
            ),
        )
        raw = (resp.text or '').strip()
        parsed = json.loads(_extract_json(raw))
    except Exception as exc:
        logger.exception('generate_description failed for product=%r: %s', product_name, exc)
        return Response(
            {'error': 'Failed to generate description. Please try again.'},
            status=http_status.HTTP_502_BAD_GATEWAY,
        )

    if not isinstance(parsed, dict):
        return Response(
            {'error': 'AI returned unexpected format. Please try again.'},
            status=http_status.HTTP_502_BAD_GATEWAY,
        )

    return Response({
        'description_en': str(parsed.get('description_en') or '').strip(),
        'description_rw': str(parsed.get('description_rw') or '').strip(),
    })


# ────────────────────────────────────────────────────────────────────────── #
#  Specs / Highlights generator (physical products)
# ────────────────────────────────────────────────────────────────────────── #

_SPECS_PROMPT = """\
You are a product copywriter for Icyuzi Market, a Rwandan e-commerce platform.

Given the product name, category, and optional keywords, return a JSON object
describing the product's structured specifications and key highlights. Use ONLY
factual, verifiable attributes — never invent serial numbers, certifications,
warranties, or made-up benchmarks. If you genuinely don't know a value, omit
that row instead of guessing.

Category-aware guidance:
- Electronics / Smartphones / Laptops: include Display, RAM, Storage, Battery,
  Camera, Processor, OS, SIM, Connectivity, Colors, Weight.
- Fashion / Clothing / Shoes: include Material, Available Sizes, Available
  Colors, Care Instructions, Country of Origin, Gender, Style.
- Home / Appliances: include Power, Capacity, Dimensions, Energy Class, Color.
- Beauty / Health: include Volume, Skin Type, Key Ingredients, Made In.
- Generic fallback: 4–8 most relevant attributes for this kind of item.

Return STRICT JSON with this exact shape:
{{
  "specs": [
    {{"label": "RAM",     "value": "8 GB"}},
    {{"label": "Storage", "value": "128 GB"}}
  ],
  "highlights": [
    "100% Original",
    "1-Year Warranty",
    "Fast Charging Supported"
  ]
}}

Constraints:
- 4 to 10 spec rows.
- 3 to 6 highlights (short marketing-friendly phrases).
- Each label ≤ 24 characters, each value ≤ 60 characters.
- No nested objects, no extra keys, no trailing commas.

Product name: {product_name}
Category: {category}
Keywords: {keywords}
"""


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def generate_specifications(request):
    """
    POST /api/ai/generate-specifications/

    Body: { "product_name": "...", "category": "...", "keywords": "..." }
    Response: { "specs": [{label, value}, ...], "highlights": [...] }
    """
    product_name = (request.data.get('product_name') or '').strip()
    if not product_name:
        return Response({'error': 'product_name is required.'},
                        status=http_status.HTTP_400_BAD_REQUEST)

    category = (request.data.get('category') or '').strip() or 'General'
    keywords = (request.data.get('keywords') or '').strip() or 'none'

    from google.genai import types as gtypes
    client = _get_client()
    if client is None:
        return Response(
            {'error': 'AI service is offline. Set GEMINI_API_KEY and redeploy.'},
            status=http_status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    prompt = _SPECS_PROMPT.format(
        product_name=product_name, category=category, keywords=keywords,
    )

    try:
        resp = client.models.generate_content(
            model=_MODEL_NAME,
            contents=prompt,
            config=gtypes.GenerateContentConfig(
                response_mime_type='application/json',
                thinking_config=gtypes.ThinkingConfig(thinking_budget=0),
            ),
        )
        parsed = json.loads(_extract_json((resp.text or '').strip()))
    except Exception as exc:
        logger.exception('generate_specifications failed for %r: %s', product_name, exc)
        return Response(
            {'error': 'Failed to generate specifications. Please try again.'},
            status=http_status.HTTP_502_BAD_GATEWAY,
        )

    if not isinstance(parsed, dict):
        return Response({'error': 'AI returned unexpected format.'},
                        status=http_status.HTTP_502_BAD_GATEWAY)

    # Clean + cap shape — never trust the model blindly.
    specs = parsed.get('specs') or []
    if not isinstance(specs, list):
        specs = []
    cleaned_specs = []
    for row in specs[:12]:
        if not isinstance(row, dict):
            continue
        label = str(row.get('label') or '').strip()[:24]
        value = str(row.get('value') or '').strip()[:60]
        if label and value:
            cleaned_specs.append({'label': label, 'value': value})

    highlights = parsed.get('highlights') or []
    if not isinstance(highlights, list):
        highlights = []
    cleaned_highlights = [
        str(h).strip()[:80] for h in highlights[:8]
        if isinstance(h, (str, int, float)) and str(h).strip()
    ]

    return Response({
        'specs': cleaned_specs,
        'highlights': cleaned_highlights,
    })


# ────────────────────────────────────────────────────────────────────────── #
#  Service packages + FAQs generator
# ────────────────────────────────────────────────────────────────────────── #

_SERVICE_PROMPT = """\
You are a marketplace copywriter for Icyuzi Market, a Rwandan platform that
hosts both physical products and professional services.

Given a service name and category, generate a complete service listing in
JSON: three pricing tiers (Basic / Standard / Premium), 4–6 FAQs in BOTH
English AND Kinyarwanda, and a short About summary.

Pricing in Rwandan Francs (RWF). Realistic tier ratio roughly 1×/2.5×/5×.
Faqs cover: timeline, revisions, deliverables, support, payment, ownership.

Return STRICT JSON:
{{
  "about_en": "1–2 sentences in English.",
  "about_rw": "1–2 sentences in Kinyarwanda.",
  "service": {{
    "delivery_days": 4,
    "revisions": 3,
    "languages": ["English", "Kinyarwanda"]
  }},
  "packages": [
    {{
      "name": "Basic",
      "price": 15000,
      "delivery_days": 2,
      "revisions": 1,
      "features": ["1 concept", "JPG & PNG output"]
    }},
    {{
      "name": "Standard", "price": 35000, "delivery_days": 3, "revisions": 3,
      "features": ["2 concepts", "High-quality files"]
    }},
    {{
      "name": "Premium", "price": 80000, "delivery_days": 4, "revisions": 99,
      "features": ["3 concepts", "All file formats", "Source files"]
    }}
  ],
  "faqs": [
    {{"q_en": "...", "a_en": "...", "q_rw": "...", "a_rw": "..."}}
  ]
}}

Constraints:
- Exactly 3 packages, names exactly "Basic", "Standard", "Premium".
- price = integer RWF, no decimals, no currency symbol.
- revisions = integer (use 99 for "Unlimited").
- 4 to 6 FAQs.
- Each feature ≤ 60 chars, each FAQ answer ≤ 200 chars.

Service: {service_name}
Category: {category}
Keywords: {keywords}
"""


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def generate_service_listing(request):
    """
    POST /api/ai/generate-service-listing/

    Body: { "service_name": "...", "category": "...", "keywords": "..." }
    Response: full structured service listing (about/packages/faqs/service).
    """
    name = (request.data.get('service_name') or request.data.get('product_name') or '').strip()
    if not name:
        return Response({'error': 'service_name is required.'},
                        status=http_status.HTTP_400_BAD_REQUEST)

    category = (request.data.get('category') or '').strip() or 'Services'
    keywords = (request.data.get('keywords') or '').strip() or 'none'

    from google.genai import types as gtypes
    client = _get_client()
    if client is None:
        return Response(
            {'error': 'AI service is offline. Set GEMINI_API_KEY and redeploy.'},
            status=http_status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    prompt = _SERVICE_PROMPT.format(
        service_name=name, category=category, keywords=keywords,
    )

    try:
        resp = client.models.generate_content(
            model=_MODEL_NAME,
            contents=prompt,
            config=gtypes.GenerateContentConfig(
                response_mime_type='application/json',
                thinking_config=gtypes.ThinkingConfig(thinking_budget=0),
            ),
        )
        parsed = json.loads(_extract_json((resp.text or '').strip()))
    except Exception as exc:
        logger.exception('generate_service_listing failed for %r: %s', name, exc)
        return Response(
            {'error': 'Failed to generate service listing. Please try again.'},
            status=http_status.HTTP_502_BAD_GATEWAY,
        )

    if not isinstance(parsed, dict):
        return Response({'error': 'AI returned unexpected format.'},
                        status=http_status.HTTP_502_BAD_GATEWAY)

    # Sanitise package list (always exactly 3 named tiers, integer prices).
    raw_packages = parsed.get('packages') or []
    packages = []
    expected_names = ('Basic', 'Standard', 'Premium')
    for i, pkg in enumerate(raw_packages[:3]):
        if not isinstance(pkg, dict):
            continue
        try:
            price = int(float(pkg.get('price') or 0))
        except (ValueError, TypeError):
            price = 0
        try:
            delivery_days = int(pkg.get('delivery_days') or 0) or None
        except (ValueError, TypeError):
            delivery_days = None
        try:
            revisions = int(pkg.get('revisions') or 0)
        except (ValueError, TypeError):
            revisions = 0
        features = pkg.get('features') or []
        if not isinstance(features, list):
            features = []
        features = [str(f).strip()[:60] for f in features[:8] if str(f).strip()]
        packages.append({
            'name': expected_names[i] if i < len(expected_names) else str(pkg.get('name') or '').strip()[:20],
            'price': max(0, price),
            'delivery_days': delivery_days,
            'revisions': revisions,
            'features': features,
        })

    # Sanitise FAQs.
    raw_faqs = parsed.get('faqs') or []
    faqs = []
    for f in raw_faqs[:6]:
        if not isinstance(f, dict):
            continue
        faqs.append({
            'q_en': str(f.get('q_en') or '').strip()[:120],
            'a_en': str(f.get('a_en') or '').strip()[:300],
            'q_rw': str(f.get('q_rw') or '').strip()[:120],
            'a_rw': str(f.get('a_rw') or '').strip()[:300],
        })

    service_block = parsed.get('service') if isinstance(parsed.get('service'), dict) else {}
    try:
        delivery_days = int(service_block.get('delivery_days') or 0) or None
    except (ValueError, TypeError):
        delivery_days = None
    try:
        revisions = int(service_block.get('revisions') or 0)
    except (ValueError, TypeError):
        revisions = 0
    languages = service_block.get('languages') or []
    if not isinstance(languages, list):
        languages = []
    languages = [str(l).strip()[:30] for l in languages[:5] if str(l).strip()]

    return Response({
        'about_en': str(parsed.get('about_en') or '').strip(),
        'about_rw': str(parsed.get('about_rw') or '').strip(),
        'service': {
            'delivery_days': delivery_days,
            'revisions': revisions,
            'languages': languages,
        },
        'packages': packages,
        'faqs': faqs,
    })
