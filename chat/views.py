"""
POST /api/chat/  →  ai_assistant view

Icyuzi AI Assistant — intent-router architecture.

Flow:
  1. classify_intent(message)  — Gemini call #1, strict JSON output:
         {intent: product_search | shop_search | product_compare | general_chat,
          product, location, price_range}
  2. Router dispatches to a dedicated handler.
  3. general_chat(message)     — Gemini call #2, free-form bilingual reply.
     Search/compare handlers are mocks until DB wiring lands.

Response shape (frontend contract):
  {
    "type":   "text",
    "data":   "<assistant reply or handler payload>",
    "intent": {"intent": "...", "product": "...", "location": "...",
               "price_range": "..."}
  }
"""

import json
import logging
import os
import re

import google.generativeai as genai
from rest_framework import status as http_status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

logger = logging.getLogger(__name__)

_MODEL_NAME = 'gemini-1.5-flash'
_GEMINI_TIMEOUT = 12  # seconds — prevents a stuck request from holding a worker

_VALID_INTENTS = {'product_search', 'shop_search', 'product_compare', 'general_chat'}

_DEFAULT_INTENT = {
    'intent': 'general_chat',
    'product': '',
    'location': '',
    'price_range': '',
}


# ─── Gemini helpers ─────────────────────────────────────────────────────── #

def _configured_model():
    """Return a configured GenerativeModel, or None if no API key is set.

    Logs a single warning if the key is missing so it's obvious in Railway
    logs why every chat turn falls back to the canned message.
    """
    api_key = os.environ.get('GEMINI_API_KEY')
    if not api_key:
        logger.warning(
            'GEMINI_API_KEY is not set — chat will return the offline '
            'fallback. Add the env var in Railway and redeploy.'
        )
        return None
    genai.configure(api_key=api_key)
    return genai.GenerativeModel(_MODEL_NAME)


_FENCE_RE = re.compile(r'```(?:json)?\s*(.*?)\s*```', re.DOTALL)
_JSON_BLOCK_RE = re.compile(r'\{[^{}]*\}', re.DOTALL)


def _extract_json(text: str) -> str:
    """Pull a JSON object out of arbitrary Gemini output.

    Handles three shapes the model commonly returns even when asked for
    strict JSON:
      1. Plain JSON          → returned as-is
      2. Markdown-fenced     → ```json {...} ``` → fence is stripped
      3. JSON inside prose   → "Sure, here's the JSON: {...}." → regex
                               grabs the first {...} block.
    Single-quoted JSON (which the brief's prompt asks for) is normalised
    to double-quoted so json.loads accepts it.
    """
    text = (text or '').strip()
    if not text:
        return ''

    # Strip markdown fences if present
    fence_match = _FENCE_RE.search(text)
    if fence_match:
        text = fence_match.group(1).strip()

    # If still not a clean JSON-looking string, pull the first {...} block
    if not text.startswith('{'):
        block = _JSON_BLOCK_RE.search(text)
        if block:
            text = block.group(0)

    # Normalise single quotes → double quotes
    text = text.replace("'", '"')
    return text


# ─── 1. Intent classifier ───────────────────────────────────────────────── #

_CLASSIFIER_PROMPT = (
    "You are the Icyuzi Market AI. Classify the user message into one of "
    "these intents: `product_search`, `shop_search`, `product_compare`, "
    "`general_chat`. Extract `product`, `location`, and `price_range` if "
    "mentioned. Return ONLY strict JSON: {'intent': '', 'product': '', "
    "'location': '', 'price_range': ''}."
)


def classify_intent(message: str) -> dict:
    """
    Send the user message through Gemini's classifier prompt and return a
    sanitized intent dict. Always returns a dict with the four expected
    keys — falls back to general_chat on any error so the caller can
    proceed without special-casing failures.
    """
    model = _configured_model()
    if model is None:
        return dict(_DEFAULT_INTENT)

    full_prompt = f'{_CLASSIFIER_PROMPT}\n\nUser message: "{message}"'

    try:
        resp = model.generate_content(
            full_prompt,
            # Force JSON-only output. When supported, this eliminates
            # markdown fences and prose wrappers in one shot.
            generation_config={'response_mime_type': 'application/json'},
            request_options={'timeout': _GEMINI_TIMEOUT},
        )
        raw = (resp.text or '').strip()
        normalised = _extract_json(raw)
        parsed = json.loads(normalised)
    except Exception as exc:
        logger.exception(
            'classify_intent failed for message=%r — falling back to general_chat. %s',
            message[:120], exc,
        )
        return dict(_DEFAULT_INTENT)

    if not isinstance(parsed, dict):
        logger.warning('classify_intent got non-dict JSON: %r', parsed)
        return dict(_DEFAULT_INTENT)

    intent = str(parsed.get('intent') or '').strip().lower()
    if intent not in _VALID_INTENTS:
        intent = 'general_chat'

    return {
        'intent': intent,
        'product': str(parsed.get('product') or ''),
        'location': str(parsed.get('location') or ''),
        'price_range': str(parsed.get('price_range') or ''),
    }


# ─── 3. General chat handler ────────────────────────────────────────────── #

_GENERAL_CHAT_TEMPLATE = (
    "You are the Icyuzi Market AI assistant. Detect the user's language. "
    "Speak Kinyarwanda or English depending on the user. Be friendly and "
    "helpful. User: {message}"
)

# Bilingual fallback shown when the AI is offline (no API key, network
# error, etc.) so the chat box never goes silent.
_OFFLINE_FALLBACK = (
    "Hello! I'm the Icyuzi Market assistant. Right now I can't reach the "
    "AI brain — please try again in a moment.\n"
    "Muraho! Ndi umufasha wa Icyuzi Market. Ubu sinshobora gufata icyemezo "
    "cy'ubwenge bw'ubukorano — gerageza nyuma y'umunota."
)


def general_chat(message: str) -> dict:
    """Free-form bilingual response. Mirrors the user's language."""
    model = _configured_model()
    if model is None:
        return {'type': 'text', 'data': _OFFLINE_FALLBACK}

    try:
        resp = model.generate_content(
            _GENERAL_CHAT_TEMPLATE.format(message=message),
            request_options={'timeout': _GEMINI_TIMEOUT},
        )
        text = (resp.text or '').strip()
        if not text:
            return {'type': 'text', 'data': _OFFLINE_FALLBACK}
        return {'type': 'text', 'data': text}
    except Exception as exc:
        logger.exception('general_chat failed: %s', exc)
        return {'type': 'text', 'data': _OFFLINE_FALLBACK}


# ─── 4. Search/compare handlers (mocks) ─────────────────────────────────── #

def handle_product_search(intent: dict) -> dict:
    return {'type': 'text', 'data': 'Search handler coming soon.'}


def handle_shop_search(intent: dict) -> dict:
    return {'type': 'text', 'data': 'Search handler coming soon.'}


def handle_compare(intent: dict) -> dict:
    return {'type': 'text', 'data': 'Search handler coming soon.'}


# ─── 2. Main router ─────────────────────────────────────────────────────── #

@api_view(['POST'])
@permission_classes([AllowAny])
def ai_assistant(request):
    """POST /api/chat/  body: {"message": "..."}"""
    message = (request.data.get('message') or '').strip()
    if not message:
        return Response(
            {'error': 'message field is required.'},
            status=http_status.HTTP_400_BAD_REQUEST,
        )

    intent = classify_intent(message)
    logger.info('chat intent=%s product=%r message=%r',
                intent['intent'], intent.get('product'), message[:120])

    if intent['intent'] == 'product_search':
        result = handle_product_search(intent)
    elif intent['intent'] == 'shop_search':
        result = handle_shop_search(intent)
    elif intent['intent'] == 'product_compare':
        result = handle_compare(intent)
    else:
        result = general_chat(message)

    return Response({**result, 'intent': intent})


# ─── 5. AI product description generator ────────────────────────────────── #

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

    model = _configured_model()
    if model is None:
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
        resp = model.generate_content(
            prompt,
            generation_config={'response_mime_type': 'application/json'},
            request_options={'timeout': _GEMINI_TIMEOUT},
        )
        raw = (resp.text or '').strip()
        normalised = _extract_json(raw)
        parsed = json.loads(normalised)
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
