"""
POST /api/chat/  (alias /api/assistant/chat/)  →  ai_assistant view

Icyuzi AI Assistant — MCP tool-calling with a rule-based floor.

Flow per turn:
  1. Resolve / create ChatSession (anonymous or attached to request.user).
  2. Append the user message to the session.
  3. Preprocess: detect language (sticky on the session), brand-correct typos.
  4. PRIMARY — chat/agent.py: hand the model the MCP tool list and let it
     decide what to look up. It searches, compares and fetches details itself,
     over several rounds if the question needs it. Every LLM call goes through
     the credential pool (assistant/router.py), which fails over to the next
     model or key on a 429.
  5. FALLBACK — when MCP is unreachable or every credential is cooling down,
     the pre-tool-calling pipeline runs instead: classify_intent → one of the
     handle_* handlers → rule-based bilingual text, optionally grounded by the
     LLM if a credential frees up. The shopper always gets an answer.
  6. Append the assistant turn and emit the frontend contract:
       {
         text, products, shops, suggestions, corrected_query,
         session_id, language, intent, assistant_busy,
       }

The response deliberately says nothing about which model, provider or key
handled the request — that lives in the logs and in AIRequestLog.
"""

import hashlib
import json
import logging
import re

from django.core.cache import cache
from rest_framework import status as http_status
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from users.throttles import AssistantRateThrottle, AssistantSustainedThrottle

from .models import ChatMessage, ChatSession, UserBehaviorEvent
from .preprocess import detect_language, expand_query
from . import agent
from . import tools
from . import search as hybrid
from assistant.router import AllCredentialsBusy
from services import ai_service

logger = logging.getLogger(__name__)

# Override via the GEMINI_MODEL env var when Google retires the default.
# Retired (404 on v1beta): 'gemini-1.5-flash', 'gemini-1.5-pro', 'gemini-2.0-flash'.
# Current GA on v1beta as of 2026-05: gemini-2.5-flash (default),
# gemini-2.5-flash-lite, gemini-2.5-pro.
_HISTORY_TURNS = 6    # how many prior messages to include in the classifier / model context

# Longest shopper message we accept. Generous for real questions, small enough
# that a pasted wall of text can't drive up token cost or bloat the DB row.
MAX_MESSAGE_LENGTH = 2000

_VALID_INTENTS = {'product_search', 'shop_search', 'product_compare', 'general_chat'}

_DEFAULT_INTENT = {
    'intent': 'general_chat',
    'product': '',
    'location': '',
    'price_range': '',
    'product_ids': [],
}


# ─── JSON extraction helpers ────────────────────────────────────────────── #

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


# ─── Intent classifier ─────────────────────────────────────────────────── #

def classify_intent(message, history_messages=None):
    """Classify user intent using pattern matching — no external API calls."""
    return _heuristic_intent(message)


_GREETING_RE = re.compile(
    r'^(hello|hi|hey|good\s+(morning|afternoon|evening)|howdy|greetings|'
    r'muraho|mwaramutse|mwiriwe|amakuru|bonjour|salut|sup|yo|hola)'
    r'(\s+(there|everyone|all|guys|friend|bro|team))?[\s!?,.:]*$',
    re.I,
)
_SHOP_RE = re.compile(
    r'\b(shops?|stores?|amaduka|iduka|vendors?|sellers?|merchant|dealer)\b', re.I,
)
_WHERE_SHOP_RE = re.compile(
    r'\b(where\s+(can\s+i|do\s+i|to|should\s+i|could\s+i)\s+(get|buy|find|order|purchase)|'
    r'where\s+(is\s+it\s+available|can\s+i\s+find\s+it|to\s+buy)|'
    r'aho\s+(nguza|nabona|naguze|bagurisha|bagurishije)|'
    r'near\s+me|near\s+my\s+(location|place|area)|'
    r'closest\s+to\s+me|in\s+my\s+area|locally\s+available)\b',
    re.I,
)
_COMPARE_RE = re.compile(
    r'\b(compare|gereranya|vs|versus|hagati|itandukaniro|bungana)\b', re.I,
)

# Words that make an extracted "product" keyword meaningless — used to detect
# when we should fall back to the previous search context from history.
_PRONOUN_WORDS = frozenset({'it', 'this', 'that', 'them', 'one', 'these', 'those', ''})

# Refinement words that describe HOW to narrow the previous search rather than
# naming a new product ("cheaper options", "different brand", "premium picks").
# When the whole keyword is made of these (plus pronouns / bare numbers), the
# message is a follow-up on the previous subject, so we inherit it from history.
_REFINEMENT_WORDS = frozenset({
    'cheap', 'cheaper', 'cheapest', 'affordable', 'budget', 'inexpensive',
    'expensive', 'premium', 'luxury', 'pricey', 'costly', 'quality',
    'option', 'options', 'pick', 'picks', 'choice', 'choices',
    'different', 'other', 'another', 'alternative', 'alternatives',
    'similar', 'instead', 'brand', 'brands', 'type', 'types', 'kind', 'kinds',
    'version', 'more', 'less', 'better', 'best', 'top',
    'around', 'about', 'approximately', 'approx', 'roughly', 'near',
    'under', 'below', 'over', 'above', 'between', 'price', 'cost',
    'rwf', 'frw', 'francs', 'amafaranga',
    # Bare follow-ups. Without these, "anything cheaper?" reads as a product
    # named "anything cheaper" and gets searched literally instead of
    # narrowing the previous subject.
    'anything', 'something', 'everything', 'else', 'others', 'available',
    'any', 'some', 'show', 'find', 'need', 'want', 'looking', 'give', 'get',
})
_PURE_NUM_RE = re.compile(r'^\d[\d,.\s]*[km]?$', re.I)
_PRODUCT_SEARCH_RE = re.compile(
    r'\b(show|find|search|looking|need|want|buy|get|display|list|recommend|suggest|'
    r'available|have|stock|cheap|affordable|expensive|budget|best|popular|new|latest|'
    r'erekana|shakisha|ndashaka|nshaka|ndifuza|reba|gura|ibicuruzwa|igicuruzwa|'
    r'ibiciro|price|cost|idahenge|rahisi)\b',
    re.I,
)
_PLATFORM_QUESTION_RE = re.compile(
    r'\b(how\s+(does?|do\s+i|to|can\s+i|long|much|many)|'
    r'what\s+(is|are)\s+(icyuzi|the\s+platform|delivery|payment|return)|'
    r'tell\s+me\s+(about|how)|explain|ni\s+iki\s+icyuzi|'
    r'kuntu|gute\s+(bikorwa|kwishyura|kugeza)|nigute)\b',
    re.I,
)
_THANKS_RE = re.compile(
    r'\b(thank|thanks|thank\s+you|urakoze|murakoze|merci|asante|nagode|appreciate)\b',
    re.I,
)

_IMPLICIT_PRICE_MAP = [
    (re.compile(r'\b(cheap(?:er|est)?|affordable|budget|inexpensive|idahenge|rahisi|budget.friendly)\b', re.I), 'under 80000'),
    (re.compile(r'\b(mid.?range|moderate|average|ordinary)\b', re.I), '50000-250000'),
    (re.compile(r'\b(expensive|premium|luxury|high.?end|byiza\s+cyane)\b', re.I), 'above 200000'),
]

_RWANDA_LOCATIONS = [
    'kigali', 'musanze', 'rubavu', 'huye', 'nyanza', 'rusizi', 'karongi',
    'ruhango', 'muhanga', 'nyamagabe', 'nyabihu', 'gicumbi', 'rulindo',
    'gakenke', 'burera', 'rwamagana', 'kayonza', 'kirehe', 'ngoma',
    'bugesera', 'gatsibo', 'nyagatare', 'nyaruguru', 'nyamasheke',
    'northern', 'southern', 'eastern', 'western',
    'amajyaruguru', 'amajyepfo', 'uburengerazuba', 'uburasirazuba',
]

_INTENT_STOP_WORDS = frozenset({
    'show', 'find', 'search', 'looking', 'for', 'need', 'want', 'buy', 'get',
    'me', 'i', 'please', 'a', 'an', 'the', 'some', 'any', 'give', 'tell',
    'recommend', 'suggest', 'list', 'display', 'help', 'can', 'you', 'could',
    'are', 'is', 'do', 'does', 'have', 'has', 'with', 'and', 'or', 'in',
    'at', 'to', 'from', 'of', 'on', 'by', 'my', 'your', 'their',
    'erekana', 'shakisha', 'ndashaka', 'nshaka', 'ndifuza', 'reba', 'gura',
    'mfashe', 'gufasha', 'kindly',
    # pronouns — carrying these into a product search is never useful
    'it', 'its', 'this', 'that', 'them', 'these', 'those', 'one', 'such',
    # location/question noise
    'near', 'nearby', 'closest', 'here', 'there', 'where', 'which',
    'who', 'just', 'also', 'only', 'really', 'very', 'quite',
})

_FAQ_START = ('how ', 'what ', 'why ', 'when ', 'where ', 'is ', 'can ', 'tell ', 'does ')


def _extract_product_keyword(message):
    """Strip intent/stop words and return the product-relevant terms.

    Returns empty string when nothing meaningful remains — callers that need
    a fallback (e.g. the multi-word product-search branch) handle it themselves,
    and the history-inheritance path in ai_assistant() fills it from context.
    """
    words = re.split(r'\s+', (message or '').strip().lower())
    filtered = [
        w.strip('.,!?:;()[]"\'')
        for w in words
        if w.strip('.,!?:;()[]"\'') not in _INTENT_STOP_WORDS
        and len(w.strip('.,!?:;()[]"\'')) > 1
    ]
    return ' '.join(filtered).strip()


def _extract_location_hint(text_lower):
    """Extract a known Rwanda location name from text."""
    for loc in _RWANDA_LOCATIONS:
        if loc in text_lower:
            return loc.title()
    return ''


def _extract_implicit_price(text_lower):
    """Map qualitative price words to a price_range string."""
    for pattern, price_range in _IMPLICIT_PRICE_MAP:
        if pattern.search(text_lower):
            return price_range
    return ''


# ─── Explicit budget extraction ────────────────────────────────────────── #
#
# A follow-up like "I need it around 20k" or "under 50000 rwf" carries a real
# budget. If the number is left inside the product keyword it both pollutes the
# search ("around 20k" matches nothing sensible) AND blocks session-context
# inheritance (the keyword looks non-empty, so "shoes" is never re-used). We
# pull the budget out as a canonical price_range string and strip the price
# words so the remaining keyword is a clean product noun (often empty → inherit).

_PRICE_QUALIFIER_RE = re.compile(
    r'\b(under|below|less\s+than|up\s+to|max|munsi|'
    r'over|above|more\s+than|at\s+least|min|hejuru|'
    r'around|about|approximately|approx|roughly|near|'
    r'between|from)\b',
    re.I,
)
# A number, optionally with thousands separators and a k / m magnitude suffix:
# "20k", "20,000", "200000", "2.5m", "50 000".
_PRICE_NUM_RE = re.compile(
    r'\b(\d{1,3}(?:[,.\s]\d{3})+|\d+(?:\.\d+)?)\s*([km])?\b',
    re.I,
)
_CURRENCY_RE = re.compile(r'\b(rwf|frw|francs?|amafaranga)\b', re.I)
_UNDER_RE = re.compile(
    r'\b(under|below|less\s+than|up\s+to|max|munsi|'
    r'around|about|approximately|approx|roughly|near)\b',
    re.I,
)
_OVER_RE = re.compile(r'\b(over|above|more\s+than|at\s+least|min|hejuru|from)\b', re.I)


def _num_to_int(num_str, suffix):
    """'20' + 'k' -> 20000, '2.5' + 'm' -> 2500000, '20,000' -> 20000."""
    try:
        n = float(num_str.replace(',', '').replace(' ', ''))
    except (ValueError, TypeError):
        return None
    if suffix:
        s = suffix.lower()
        if s == 'k':
            n *= 1_000
        elif s == 'm':
            n *= 1_000_000
    return int(round(n))


def _extract_explicit_price(text_lower):
    """Return a canonical price_range string for an explicit budget, else ''.

    The string is one `_parse_price_range()` already understands:
    'under 20000', 'over 50000', or '20000-30000'. A bare model number with no
    budget cue ("iphone 13") is deliberately ignored so it isn't read as money.
    """
    matches = list(_PRICE_NUM_RE.finditer(text_lower))
    nums = [v for v in (_num_to_int(m.group(1), m.group(2)) for m in matches) if v]
    if not nums:
        return ''

    has_suffix = any(m.group(2) for m in matches)
    has_currency = bool(_CURRENCY_RE.search(text_lower))
    has_qualifier = bool(_PRICE_QUALIFIER_RE.search(text_lower))
    # Only treat the number(s) as a price when there's a magnitude/currency cue
    # or an explicit budget qualifier — never on a lone unqualified integer.
    if not (has_suffix or has_currency or has_qualifier):
        return ''

    if _UNDER_RE.search(text_lower):
        return f'under {max(nums)}'
    if _OVER_RE.search(text_lower):
        return f'over {min(nums)}'
    if len(nums) >= 2:
        lo, hi = sorted(nums)[:2]
        return f'{lo}-{hi}'
    return f'under {nums[0]}'


def _strip_price_tokens(text):
    """Remove budget phrases (qualifiers, numbers, currency) from `text`.

    Used only once a price has been detected, so what remains is the product
    noun — e.g. 'shoes around 20k' -> 'shoes', 'it around 20k' -> 'it'.
    """
    out = _PRICE_QUALIFIER_RE.sub(' ', text)
    out = _PRICE_NUM_RE.sub(' ', out)
    out = _CURRENCY_RE.sub(' ', out)
    return re.sub(r'\s+', ' ', out).strip()


def _product_and_price(text, text_lower):
    """Extract (product_keyword, price_range) for a product-search message,
    keeping an explicit budget out of the product terms so it doesn't pollute
    the search query."""
    price_range = _extract_explicit_price(text_lower)
    if price_range:
        keyword = _extract_product_keyword(_strip_price_tokens(text))
    else:
        keyword = _extract_product_keyword(text)
        price_range = _extract_implicit_price(text_lower)
    return keyword, price_range


def _heuristic_intent(message):
    """
    Gemini-free intent classifier using layered pattern matching.
    Always returns a valid intent dict.
    """
    text = (message or '').strip()
    text_lower = text.lower()

    # 1. Greetings
    if _GREETING_RE.match(text):
        return {**_DEFAULT_INTENT, 'intent': 'general_chat', 'product': ''}

    # 2. Short "thank you" messages
    if _THANKS_RE.search(text) and len(text.split()) <= 5:
        return {**_DEFAULT_INTENT, 'intent': 'general_chat', 'product': ''}

    # 2.5. Help / usage guide — "help", "i need help", "what can you do", "ubufasha" etc.
    #      Only short-circuits when there is no real product keyword left after stripping
    #      stop words, so "help me find a laptop" still falls through to product_search.
    if _HELP_RE.search(text) and not _extract_product_keyword(text):
        return {**_DEFAULT_INTENT, 'intent': 'general_chat', 'product': ''}

    # 3. Compare — high-precision early check
    if _COMPARE_RE.search(text):
        return {**_DEFAULT_INTENT, 'intent': 'product_compare',
                'product': _extract_product_keyword(text)}

    # 4a. "Where can I get / buy / find it" → shop search (checked before product
    #     triggers so "get" in these phrases doesn't fire product_search)
    if _WHERE_SHOP_RE.search(text):
        return {**_DEFAULT_INTENT, 'intent': 'shop_search',
                'product': _extract_product_keyword(text),
                'location': _extract_location_hint(text_lower)}

    # 4b. Explicit shop keyword
    if _SHOP_RE.search(text):
        return {**_DEFAULT_INTENT, 'intent': 'shop_search',
                'product': _extract_product_keyword(text),
                'location': _extract_location_hint(text_lower)}

    # 5. Platform FAQ / how-to questions
    if _PLATFORM_QUESTION_RE.search(text):
        return {**_DEFAULT_INTENT, 'intent': 'general_chat', 'product': ''}

    # 6. Explicit product-search triggers
    if _PRODUCT_SEARCH_RE.search(text):
        keyword, price_range = _product_and_price(text, text_lower)
        return {
            **_DEFAULT_INTENT,
            'intent': 'product_search',
            'product': keyword,
            'price_range': price_range,
            'location': _extract_location_hint(text_lower),
        }

    # 7. Multi-word phrases that don't start with a question word → product search.
    #    Accept when a product keyword survives OR when only a budget remains
    #    ("around 20k") — an empty keyword is later filled from session context,
    #    so a price-only refinement keeps searching the previous subject.
    words = text.split()
    if len(words) >= 2 and not text_lower.startswith(_FAQ_START):
        keyword, price_range = _product_and_price(text, text_lower)
        if keyword or price_range:
            return {
                **_DEFAULT_INTENT,
                'intent': 'product_search',
                'product': keyword,
                'price_range': price_range,
                'location': _extract_location_hint(text_lower),
            }

    # 8. Catch-all → general chat
    return {**_DEFAULT_INTENT, 'intent': 'general_chat', 'product': ''}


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


# ─── Rule-based chat response engine ───────────────────────────────────── #

_CANNED = {
    'greeting': {
        'en': (
            "Hello! I'm your Icyuzi shopping assistant — here to help you find "
            "products, compare prices, discover shops, and answer questions about "
            "our marketplace. What are you looking for today?"
        ),
        'rw': (
            "Muraho! Ndi umufasha wawe wa Icyuzi — hano kukugira inama ku bicuruzwa, "
            "gukigereranya ibiciro, kubona amaduka, no gusubiza ibibazo ku isoko ryacu. "
            "Urashaka iki uyu munsi?"
        ),
    },
    'thanks': {
        'en': "You're welcome! Let me know if you need anything else.",
        'rw': "Nta kibazo! Mbwira niba ukeneye ikindi.",
    },
    'about': {
        'en': (
            "Icyuzi Market is Rwanda's online marketplace — connecting buyers with "
            "verified local vendors across the country. Browse thousands of products, "
            "compare prices, and order for delivery anywhere in Rwanda. Visit us at icyuzi.rw."
        ),
        'rw': (
            "Icyuzi Market ni isoko ry'intaneti rya Rwanda — rihuriza abaguzi n'abatugage "
            "bemewe mu gihugu cyose. Reba ibihumbi by'ibicuruzwa, igereranya ibiciro, "
            "no gutumiza aho utuye hose mu Rwanda. Tutemere kuri icyuzi.rw."
        ),
    },
    'how_to_buy': {
        'en': (
            "Buying on Icyuzi is easy:\n"
            "1. Search for your product or ask me to find it.\n"
            "2. Click the product to see details and vendor info.\n"
            "3. Click 'Buy Now' or contact the vendor via WhatsApp.\n"
            "4. Pay via MTN MoMo Pay or Airtel Money.\n"
            "5. Your order is delivered to your location."
        ),
        'rw': (
            "Kugura ku Icyuzi ni byoroshye:\n"
            "1. Shakisha igicuruzwa cyawe cyangwa unbaze.\n"
            "2. Kanda igicuruzwa kugirango ubone amakuru n'amakuru y'umuguzi.\n"
            "3. Kanda 'Gura Ubu' cyangwa ugenesha umuguzi kuri WhatsApp.\n"
            "4. Ishyura kuri MTN MoMo Pay cyangwa Airtel Money.\n"
            "5. Igicuruzwa kizagezwa aho utuye."
        ),
    },
    'how_to_sell': {
        'en': (
            "Start selling on Icyuzi in minutes!\n"
            "1. Go to icyuzi.rw and click 'Become a Vendor'.\n"
            "2. Fill in your shop details and register.\n"
            "3. Choose a plan: Basic 5,000 RWF/mo | VIP 10,000 RWF/mo | Enterprise 40,000 RWF/mo.\n"
            "4. Pay via MoMo — our team will approve your shop.\n"
            "5. List your products and start selling!"
        ),
        'rw': (
            "Tangira kugurisha ku Icyuzi vuba!\n"
            "1. Jya kuri icyuzi.rw ukande 'Iyandikishe nk'Umuguzi'.\n"
            "2. Uzuza amakuru y'iduka ryawe ukwiyandikishe.\n"
            "3. Hitamo gahunda: Basic 5,000 RWF/ukwezi | VIP 10,000 | Enterprise 40,000.\n"
            "4. Ishyura kuri MoMo — itsinda ryacu rizemeze iduka ryawe.\n"
            "5. Shyiraho ibicuruzwa byawe utangire kugurisha!"
        ),
    },
    'payment': {
        'en': (
            "Icyuzi supports MTN MoMo Pay and Airtel Money.\n"
            "• Dial *182*1*1# or use the MoMo app.\n"
            "• Send to account: 641647 (Icyuzi Market).\n"
            "• Include your order number as the payment reference.\n"
            "You can also pay directly to the vendor's MoMo number shown at checkout."
        ),
        'rw': (
            "Icyuzi ikoresha MTN MoMo Pay na Airtel Money.\n"
            "• Kanda *182*1*1# cyangwa koresha porogaramu ya MoMo.\n"
            "• Ohereza kuri konti: 641647 (Icyuzi Market).\n"
            "• Shyira umubare w'iteka mu bisobanuro by'ubwishyu.\n"
            "Ushobora no kwishyura kuri numero ya MoMo y'umuguzi igaragara igihe cyo kwishyura."
        ),
    },
    'delivery': {
        'en': (
            "Delivery is handled by each individual vendor.\n"
            "• Kigali: typically 1–3 business days.\n"
            "• Upcountry: typically 2–5 business days.\n"
            "• Delivery fees are shown at checkout.\n"
            "Contact the vendor via WhatsApp to arrange delivery details."
        ),
        'rw': (
            "Ikigega gikorwa n'umuguzi buri wese.\n"
            "• I Kigali: imyaka 1–3 y'akazi muri rusange.\n"
            "• Mu turere tw'inyuma: imyaka 2–5 y'akazi.\n"
            "• Amafaranga y'ikigega aragaragara igihe cyo kwishyura.\n"
            "Genesha umuguzi kuri WhatsApp guteganya amabwiriza y'ikigega."
        ),
    },
    'returns': {
        'en': (
            "Returns are handled directly with the vendor you bought from.\n"
            "• Contact them via WhatsApp (shown on their shop page).\n"
            "• Reach out within 48 hours of receiving your order.\n"
            "• Icyuzi does not currently have a platform-wide return guarantee."
        ),
        'rw': (
            "Gusubiza ibicuruzwa bikorwa directly n'umuguzi wagurishije.\n"
            "• Batuye kuri WhatsApp (ugaragara ku ipaji y'iduka ryabo).\n"
            "• Vugisha mu masaa 48 nyuma yo guhabwa igicuruzwa.\n"
            "• Icyuzi nta garantiya y'isoko yose ifite ubu."
        ),
    },
    'subscription': {
        'en': (
            "Icyuzi vendor subscription plans:\n"
            "• Basic: 5,000 RWF/month — list products, enhanced listing.\n"
            "• VIP: 10,000 RWF/month — unlimited products, top placement, delivery integration.\n"
            "• Enterprise: 40,000 RWF/month — everything VIP plus priority support and featured-brand placement, ideal for big businesses.\n"
            "Pay via MoMo and our team will activate your plan."
        ),
        'rw': (
            "Gahunda za kwisonera z'abatugage ba Icyuzi:\n"
            "• Basic: 5,000 RWF/ukwezi — shyiraho ibicuruzwa, kugaragara gutoroshye.\n"
            "• VIP: 10,000 RWF/ukwezi — ibicuruzwa nta limite, aho hejuru, gutangaza.\n"
            "• Enterprise: 40,000 RWF/ukwezi — byose VIP itanga, ubufasha bw'ubwato n'ahantu hashishikajwe, ku bigo binini.\n"
            "Ishyura kuri MoMo kandi itsinda ryacu rizashyiraho gahunda yawe."
        ),
    },
    'clarify': {
        'en': (
            "I'd love to help! Could you tell me more about what you're looking for? "
            "For example: 'Samsung phone under 200,000 RWF', 'shoes for kids', "
            "'laptop for school', or 'electronics shops in Kigali'."
        ),
        'rw': (
            "Nshimishwa no gufasha! Ushobora kungira amakuru arambuye ku kigo ushaka? "
            "Urugero: 'Telefoni ya Samsung munsi ya 200,000 RWF', 'inkweto z'abana', "
            "'mudasobwa y'ishuri', cyangwa 'amaduka y'ikoranabuhanga i Kigali'."
        ),
    },
    'default': {
        'en': (
            "I'm here to help you shop smarter on Icyuzi! You can:\n"
            "• Search products: \"Show me phones under 150,000 RWF\"\n"
            "• Find shops: \"Electronics shops in Kigali\"\n"
            "• Compare: \"Compare Samsung A15 vs Tecno Spark\"\n"
            "• Ask about payment, delivery, returns, or selling\n\n"
            "What would you like to do?"
        ),
        'rw': (
            "Ndi hano kukugira inama mu kugura neza kuri Icyuzi! Ushobora:\n"
            "• Shakisha ibicuruzwa: \"Erekana telefoni munsi ya 150,000 RWF\"\n"
            "• Shakisha amaduka: \"Amaduka y'ikoranabuhanga i Kigali\"\n"
            "• Gereranya: \"Gereranya Samsung A15 na Tecno Spark\"\n"
            "• Baza ibibazo ku bwishyu, ikigega, gusubiza, cyangwa kugurisha\n\n"
            "Urashaka gukora iki?"
        ),
    },
    'help': {
        'en': (
            "Here's how to get the best out of me — just type naturally:\n\n"
            "FIND A PRODUCT\n"
            "  'iPhone 13'  |  'laptop for school'  |  'kids shoes'\n"
            "  Add a budget: 'phone under 200000' or 'cheap headphones'\n"
            "  Keywords: find, show me, looking for, I want, search\n\n"
            "FIND A SHOP\n"
            "  'electronics shops in Kigali'  |  'where can I buy a TV'\n"
            "  'shops near me'  |  'who sells laptops'\n"
            "  Keywords: shop, store, where, near me, who sells\n\n"
            "COMPARE PRODUCTS\n"
            "  'compare Samsung A15 vs Tecno Spark'\n"
            "  Keywords: compare, vs, difference between\n\n"
            "ASK ABOUT ICYUZI\n"
            "  How to buy / how to sell / payment / delivery / returns\n"
            "  Vendor plans and pricing\n\n"
            "TIP: mention a price ('under 100000'), a place ('in Kigali'), "
            "or a brand to get sharper results."
        ),
        'rw': (
            "Dore uko wanyungukiramo neza — andika mu buryo busanzwe:\n\n"
            "SHAKISHA IGICURUZWA\n"
            "  'iPhone 13'  |  'mudasobwa y'ishuri'  |  'inkweto z'abana'\n"
            "  Ongeraho igiciro: 'telefoni munsi ya 200000' cyangwa 'udufungasho duhendutse'\n"
            "  Amagambo y'ingenzi: shakisha, nyereka, ndashaka, nshaka\n\n"
            "SHAKISHA IDUKA\n"
            "  'amaduka y'ikoranabuhanga i Kigali'  |  'aho nagura televiziyo'\n"
            "  'amaduka ari hafi yanjye'  |  'ninde ugurisha mudasobwa'\n"
            "  Amagambo y'ingenzi: iduka, amaduka, aho, hafi, ninde ugurisha\n\n"
            "GERERANYA IBICURUZWA\n"
            "  'gereranya Samsung A15 na Tecno Spark'\n"
            "  Amagambo y'ingenzi: gereranya, na, itandukaniro\n\n"
            "BAZA KU ICYUZI\n"
            "  Uko bagura / uko bagurisha / ubwishyu / kugeza / gusubiza\n"
            "  Gahunda z'abacuruzi n'ibiciro\n\n"
            "INAMA: vuga igiciro ('munsi ya 100000'), ahantu ('i Kigali'), "
            "cyangwa izina ry'igicuruzwa kugira ngo ubone ibisubizo byiza."
        ),
    },
}

_ABOUT_RE = re.compile(
    r'\b(what\s+(is|are)\s+icyuzi|about\s+icyuzi|tell\s+me\s+about\s+icyuzi|'
    r'platform|marketplace|ni\s+iki\s+icyuzi|ibikorwa\s+bya\s+icyuzi)\b',
    re.I,
)
_HOW_BUY_RE = re.compile(
    r'\b(how\s+(do\s+i|to)\s+(buy|order|purchase)|steps?\s+(to|for)\s+buy|'
    r'guide.*buy|kugura\s+bite|gute\s+kugura)\b',
    re.I,
)
_HOW_SELL_RE = re.compile(
    r'\b(how\s+(do\s+i|to)\s+(sell|register|become\s+vendor|start\s+selling)|'
    r'kugurisha\s+bite|gute\s+kugurisha|become\s+a?\s+vendor|start\s+selling)\b',
    re.I,
)
_PAYMENT_RE = re.compile(
    r'\b(pay|payment|momo|mobile\s+money|airtel|kwishyura|how\s+(do\s+i|to)\s+pay)\b',
    re.I,
)
_DELIVERY_RE = re.compile(
    r'\b(deliver|delivery|shipping|transport|kugeza|how\s+long.*deliver|when.*arrive)\b',
    re.I,
)
_RETURNS_RE = re.compile(
    r'\b(return|refund|exchange|cancel|wrong.*order|broken|damaged|gusubiza)\b',
    re.I,
)
_SUBSCRIPTION_RE = re.compile(
    r'\b(subscription|plan|tier|pricing|monthly|vendor\s+plan|kwisonera|gahunda\s+y|'
    r'how\s+much.*sell|price\s+to\s+sell)\b',
    re.I,
)
_VAGUE_RE = re.compile(
    r'^(ndashaka\s+igicuruzwa|i\s+want\s+a\s+product|i\s+want\s+something|'
    r'ndashaka\s+gugurishwa|show\s+me\s+something|find\s+me\s+something|'
    r'help\s+me|gufasha|ubufasha)[\s!?,.:]*$',
    re.I,
)
# "What can you do / how do I use this / what keywords" → show the usage guide.
_HELP_RE = re.compile(
    r'\b(what\s+can\s+you\s+do|what\s+do\s+you\s+do|how\s+(do\s+i|to)\s+use\s+(you|this)|'
    r'how\s+can\s+you\s+help|what\s+(keywords?|commands?|can\s+i\s+ask)|'
    r'help|guide|menu|options|instructions?|'
    r'ushobora\s+iki|ukora\s+iki|nakoresha\s+(ute|gute)|amagambo\s+yo\s+gukoresha|'
    r'gufasha|umfashe|mfasha|dufashe|ubufasha|ubuyobozi|amabwiriza)\b',
    re.I,
)


def _rule_based_chat(message, language):
    """Pure rule-based response engine — no external API calls."""
    text = (message or '').strip()

    if _GREETING_RE.match(text):
        return _CANNED['greeting'][language]
    if _THANKS_RE.search(text) and len(text.split()) <= 5:
        return _CANNED['thanks'][language]
    if _ABOUT_RE.search(text):
        return _CANNED['about'][language]
    if _HOW_BUY_RE.search(text):
        return _CANNED['how_to_buy'][language]
    if _HOW_SELL_RE.search(text):
        return _CANNED['how_to_sell'][language]
    if _PAYMENT_RE.search(text):
        return _CANNED['payment'][language]
    if _DELIVERY_RE.search(text):
        return _CANNED['delivery'][language]
    if _RETURNS_RE.search(text):
        return _CANNED['returns'][language]
    if _SUBSCRIPTION_RE.search(text):
        return _CANNED['subscription'][language]
    if _HELP_RE.search(text):
        return _CANNED['help'][language]
    if _VAGUE_RE.match(text) or len(text.split()) <= 2:
        return _CANNED['clarify'][language]
    return _CANNED['default'][language]


def general_chat(message, language, history_messages):
    """Rule-based general chat — no external API calls."""
    return _rule_based_chat(message, language)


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


def _is_context_reference(keyword):
    """True when `keyword` names no real product — only pronouns, refinement
    words, or bare numbers ('cheaper options', 'different brand', 'around 20k').

    Such a message refines the PREVIOUS search, so the caller should inherit the
    earlier product subject from session history instead of searching the
    keyword literally.
    """
    toks = [t.strip('.,!?:;()[]"\'') for t in re.split(r'\s+', (keyword or '').strip().lower())]
    toks = [t for t in toks if t]
    if not toks:
        return True
    for t in toks:
        if t in _PRONOUN_WORDS or t in _REFINEMENT_WORDS or _PURE_NUM_RE.match(t):
            continue
        return False  # a genuine product word survives → not a pure reference
    return True


def _inherit_product_from_history(history):
    """Return the most recent meaningful product keyword from assistant history.

    Used when the current message uses a pronoun ("it", "this", "one") or
    has no product keyword — the user is referring to the last thing they
    searched for, so we re-use that context for a better result.
    """
    for msg in reversed(history):
        if msg.role != 'assistant':
            continue
        stored = msg.intent if isinstance(msg.intent, dict) else {}
        product = (stored.get('product') or '').strip().lower()
        if product and product not in _PRONOUN_WORDS:
            return stored.get('product', '').strip()
    return ''


# ─── DeepSeek grounding ────────────────────────────────────────────────── #

# Short-lived cache so repeated identical asks ("cheapest iphone") reuse one
# DeepSeek call instead of paying for a fresh generation each time. Keyed on the
# message + the exact result set + language, so personalised/changed results
# naturally miss. Uses Django's cache backend (LocMemCache by default; becomes
# Redis automatically when CACHES is configured for it).
_AI_REPLY_CACHE_SECONDS = 60


def _ai_reply_cache_key(user_message, products, shops, language, intent_name):
    """Deterministic cache key for a grounded reply."""
    pid = ','.join(str(p.get('id')) for p in (products or []))
    sid = ','.join(str(s.get('id')) for s in (shops or []))
    raw = f'{language}|{intent_name}|{(user_message or "").lower().strip()}|{pid}|{sid}'
    return 'chat:aireply:' + hashlib.sha256(raw.encode('utf-8')).hexdigest()


def _ground_reply(
    user_message,
    fallback_text,
    *,
    products=None,
    shops=None,
    history=None,
    language='en',
    categories=None,
    extra_context=None,
    intent_name='general_chat',
):
    """Turn retrieved marketplace data into a natural reply via DeepSeek.

    The heavy lifting (product/shop search) already happened; this only
    rewrites the summary text so it reads like a helpful human assistant while
    staying grounded in the exact items we found.

    A 60s cache short-circuits identical repeat queries to cut token cost and
    latency. Fails safe: when DeepSeek is unconfigured or unreachable, the
    pre-computed rule-based `fallback_text` is returned unchanged, so the
    assistant keeps working with the same behaviour it had before this
    integration.

    Every branch is logged (see the `chat` logger) so it's unambiguous from the
    logs whether DeepSeek was actually reached: "not configured" (no API key)
    vs "cache hit" vs "called → ok" vs "called → failed, fell back". If the
    assistant is only ever returning the rule-based DB summary, these logs tell
    you which of those is happening.
    """
    n_products = len(products or [])
    n_shops = len(shops or [])

    if not ai_service.is_configured():
        # Root cause of "only DB results, no AI text": the active LLM provider's
        # API key is not set, so generate_ai_response is never called and the
        # rule-based summary is what the user sees. Set the provider's key
        # (GEMINI_API_KEY for gemini, DEEPSEEK_API_KEY for deepseek) to enable
        # the conversational layer.
        logger.warning(
            'LLM provider=%s NOT configured (API key missing) — returning '
            'rule-based fallback for intent=%s products=%d shops=%d.',
            ai_service.active_provider(), intent_name, n_products, n_shops,
        )
        return fallback_text

    cache_key = _ai_reply_cache_key(user_message, products, shops, language, intent_name)
    cached = cache.get(cache_key)
    if cached:
        logger.info(
            'DeepSeek reply cache HIT for intent=%s products=%d shops=%d.',
            intent_name, n_products, n_shops,
        )
        return cached

    logger.info(
        'DeepSeek grounding CALL: intent=%s products=%d shops=%d lang=%s.',
        intent_name, n_products, n_shops, language,
    )
    try:
        reply = ai_service.generate_ai_response(
            user_message,
            products=products or [],
            shops=shops or [],
            conversation_history=history,
            categories=categories,
            extra_context=extra_context,
            language=language,
        )
    except ai_service.AIServiceError as exc:
        logger.warning('DeepSeek reply failed (%s); using rule-based fallback.', exc)
        return fallback_text
    except Exception as exc:  # never let the assistant 500 over the LLM
        logger.exception('Unexpected DeepSeek failure: %s', exc)
        return fallback_text

    logger.info(
        'DeepSeek grounding OK: intent=%s produced %d chars of AI text '
        '(cards still attached separately).',
        intent_name, len(reply or ''),
    )
    cache.set(cache_key, reply, _AI_REPLY_CACHE_SECONDS)
    return reply


# ─── Degraded-mode (rule-based) pipeline ───────────────────────────────── #

# Kept as the floor under the tool-calling assistant. When the credential pool
# is fully rate-limited or MCP is unreachable, this still answers from the
# database — the shopper gets a useful reply instead of an error.
_BUSY_TEXT = {
    'en': "I'm handling a lot of questions right now — please try again in a moment.",
    'rw': 'Mfite ibibazo byinshi ubu — ongera ugerageze mu kanya.',
}


def _rule_based_turn(raw_message, cleaned, corrected, language, history, request,
                     session=None):
    """The pre-tool-calling pipeline: classify → dispatch → ground the summary.

    Returns (result_dict, intent).
    """
    intent = classify_intent(corrected or cleaned, history_messages=history)

    # Context carry-over: when the user says "it", "this", "cheaper options",
    # "around 20k" etc., inherit the last product keyword from the session so
    # the assistant keeps searching the same subject.
    if intent['intent'] in ('product_search', 'shop_search', 'product_compare'):
        current_product = (intent.get('product') or '').strip().lower()
        if _is_context_reference(current_product):
            # Prefer the session's recorded subject — it survives even when the
            # tool-calling path drove the earlier turns — then fall back to
            # scanning stored intents.
            inherited = agent.remembered_subject(session) or _inherit_product_from_history(history)
            if inherited:
                intent = {**intent, 'product': inherited}
        else:
            # A real product noun this turn: it becomes the running subject, so
            # a later tool-calling turn stays on the same topic.
            agent.record_subject(session, [{
                'tool': 'search_products',
                'arguments': {'query': intent.get('product') or ''},
            }])

    if intent['intent'] == 'product_search':
        result = handle_product_search(intent, language, request)
    elif intent['intent'] == 'shop_search':
        result = handle_shop_search(intent, language, request)
    elif intent['intent'] == 'product_compare':
        result = handle_compare(intent, language, request)
    else:
        result = {
            'text': general_chat(raw_message, language, history),
            'products': [],
            'shops': [],
        }

    # Ground the summary with the LLM when a credential is free. general_chat
    # already has polished bilingual canned answers, so it spends no quota.
    if intent['intent'] != 'general_chat':
        result['text'] = _ground_reply(
            raw_message,
            result.get('text') or '',
            products=result.get('products') or [],
            shops=result.get('shops') or [],
            history=history[:-1] if history else [],
            language=language,
            intent_name=intent['intent'],
        )

    return result, intent


def _intent_from_tools(turn):
    """Derive the legacy `intent` envelope from what the model actually called.

    The response contract has always carried `intent`; existing consumers keep
    working if it stays populated. Tool names are not sensitive — they say
    nothing about which model or credential ran.

    `product` is filled from the turn's subject. That matters beyond the
    response: `_inherit_product_from_history` reads it off stored assistant
    turns, so a later fallback turn can still tell what the conversation is
    about after the tool-calling path has been driving.
    """
    names = [call.get('tool') for call in (turn.tool_calls or [])]
    if any(n == 'compare_products' for n in names):
        name = 'product_compare'
    elif any(n in ('find_shops', 'get_vendor_profile') for n in names):
        name = 'shop_search' if not turn.products else 'product_search'
    elif any(n in ('search_products', 'get_recommendations', 'get_product_details')
             for n in names):
        name = 'product_search'
    else:
        name = 'general_chat'
    return {**_DEFAULT_INTENT, 'intent': name, 'product': turn.subject or ''}


# ─── Main router ───────────────────────────────────────────────────────── #

@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([AssistantRateThrottle, AssistantSustainedThrottle])
def ai_assistant(request):
    """POST /api/chat/  (alias: POST /api/assistant/chat/)

    One assistant, one chat box. The model drives MCP tools against live
    marketplace data; if the credential pool is exhausted or MCP is down, the
    rule-based pipeline answers instead. Either way the response shape is the
    same and says nothing about which model, provider or key was involved.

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
        "intent":          {...},
        "assistant_busy":  false
      }
    """
    raw_message = (request.data.get('message') or '').strip()
    if not raw_message:
        return Response(
            {'error': 'message field is required.'},
            status=http_status.HTTP_400_BAD_REQUEST,
        )
    # Cap the input. Prompt size drives token cost on a metered free tier, and
    # an unbounded field is also an unbounded TextField write per turn.
    if len(raw_message) > MAX_MESSAGE_LENGTH:
        return Response(
            {'error': f'message must be {MAX_MESSAGE_LENGTH} characters or fewer.'},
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
    # `history[:-1]` drops the current user turn (saved just above) so the
    # model doesn't see it twice.
    prior_history = history[:-1] if history else []

    text = ''
    products = []
    shops = []
    intent = dict(_DEFAULT_INTENT)
    assistant_busy = False

    # ── Primary path: let the model drive MCP tools ──────────────────── #
    try:
        turn = agent.run_turn(
            raw_message,
            session=session,
            language=detected_lang,
            history=prior_history,
        )
        text = turn.text
        products = turn.products
        shops = turn.shops
        intent = _intent_from_tools(turn)
        logger.info(
            'chat session=%s served by tool-calling: %d round(s), %d tool call(s), '
            '%d product(s), %d shop(s)',
            session.id, turn.rounds, len(turn.tool_calls), len(products), len(shops),
        )
    except (agent.AgentUnavailable, AllCredentialsBusy) as exc:
        # Either MCP is unreachable or every credential is cooling down. Fall
        # back to the rule-based pipeline so the shopper still gets an answer.
        logger.warning('Tool-calling path unavailable (%s) — using rule-based fallback.', exc)
        assistant_busy = isinstance(exc, AllCredentialsBusy)
        result, intent = _rule_based_turn(
            raw_message, cleaned, corrected, detected_lang, history, request,
            session=session,
        )
        text = result.get('text') or ''
        products = result.get('products') or []
        shops = result.get('shops') or []
    except Exception as exc:
        # An unexpected failure in the agent must never 500 the chat box.
        logger.exception('Tool-calling path errored (%s) — using rule-based fallback.', exc)
        result, intent = _rule_based_turn(
            raw_message, cleaned, corrected, detected_lang, history, request,
            session=session,
        )
        text = result.get('text') or ''
        products = result.get('products') or []
        shops = result.get('shops') or []

    # The agent can return cards with no prose when the pool goes busy
    # mid-turn. Cards alone are still useful — pair them with an honest note.
    if not text:
        assistant_busy = True
        text = (
            _no_results_text(raw_message, detected_lang) if not (products or shops)
            else _BUSY_TEXT[detected_lang if detected_lang in _BUSY_TEXT else 'en']
        )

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

    # NOTE: nothing about the model, provider or credential appears here, by
    # design. The shopper sees one "Icyuzi AI Assistant". Which credential
    # served the request is in the logs and AIRequestLog only.
    return Response({
        'text': text,
        'products': products,
        'shops': shops,
        'suggestions': _suggestions_for(intent['intent'], detected_lang),
        'corrected_query': corrected,
        'session_id': str(session.id),
        'language': detected_lang,
        'intent': intent,
        'assistant_busy': assistant_busy,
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

    prompt = _DESCRIPTION_PROMPT.format(
        product_name=product_name,
        category=category,
        keywords=keywords,
    )

    try:
        raw = ai_service.generate_json(prompt)
        parsed = json.loads(_extract_json(raw))
    except ai_service.AIConfigError:
        return Response(
            {'error': 'AI service is offline. Set DEEPSEEK_API_KEY and redeploy.'},
            status=http_status.HTTP_503_SERVICE_UNAVAILABLE,
        )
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

    prompt = _SPECS_PROMPT.format(
        product_name=product_name, category=category, keywords=keywords,
    )

    try:
        raw = ai_service.generate_json(prompt)
        parsed = json.loads(_extract_json(raw))
    except ai_service.AIConfigError:
        return Response(
            {'error': 'AI service is offline. Set DEEPSEEK_API_KEY and redeploy.'},
            status=http_status.HTTP_503_SERVICE_UNAVAILABLE,
        )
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

    prompt = _SERVICE_PROMPT.format(
        service_name=name, category=category, keywords=keywords,
    )

    try:
        raw = ai_service.generate_json(prompt)
        parsed = json.loads(_extract_json(raw))
    except ai_service.AIConfigError:
        return Response(
            {'error': 'AI service is offline. Set DEEPSEEK_API_KEY and redeploy.'},
            status=http_status.HTTP_503_SERVICE_UNAVAILABLE,
        )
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
