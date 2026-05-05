"""
POST /api/chat/  →  ai_assistant view

Icyuzi AI Assistant — intent-router architecture.

Flow:
  1. classify_intent(message)  — Gemini call #1: returns one of
       product_search | shop_search | product_compare | general_chat
       plus extracted entities (product, location, price_range).
  2. Router dispatches to a dedicated handler.
  3. general_chat handler  — Gemini call #2: free-form bilingual reply.
     Search/compare handlers are mocks until the database wiring lands.

Response shape (frontend contract):
  {
    "type":   "text",
    "data":   "<assistant reply or handler payload>",
    "intent": {"intent": "...", "product": "...", "location": "...",
               "price_range": "..."}
  }
"""

import json
import os
import re

import google.generativeai as genai
from rest_framework import status as http_status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response


_MODEL_NAME = 'gemini-1.5-flash'

_VALID_INTENTS = {'product_search', 'shop_search', 'product_compare', 'general_chat'}

_DEFAULT_INTENT = {
    'intent': 'general_chat',
    'product': '',
    'location': '',
    'price_range': '',
}


# ─── Gemini helpers ─────────────────────────────────────────────────────── #

def _configured_model():
    """Return a configured GenerativeModel, or None if no API key is set."""
    api_key = os.environ.get('GEMINI_API_KEY')
    if not api_key:
        return None
    genai.configure(api_key=api_key)
    return genai.GenerativeModel(_MODEL_NAME)


def _strip_code_fence(text: str) -> str:
    """Gemini sometimes wraps JSON in ```json ... ``` fences. Strip them."""
    text = text.strip()
    if text.startswith('```'):
        # Remove opening fence (```json or ```)
        text = re.sub(r'^```(?:json)?\s*', '', text)
        # Remove closing fence
        text = re.sub(r'\s*```\s*$', '', text)
    return text.strip()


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
        resp = model.generate_content(full_prompt)
        raw = _strip_code_fence(resp.text or '')
        # The prompt asks for single-quoted JSON. Standard json doesn't
        # accept that, so swap to double quotes before parsing.
        normalised = raw.replace("'", '"')
        parsed = json.loads(normalised)
    except Exception:
        return dict(_DEFAULT_INTENT)

    if not isinstance(parsed, dict):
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


def general_chat(message: str) -> dict:
    """Free-form bilingual response. Mirrors the user's language."""
    model = _configured_model()
    if model is None:
        return {
            'type': 'text',
            'data': 'AI service is not configured.',
        }

    try:
        resp = model.generate_content(_GENERAL_CHAT_TEMPLATE.format(message=message))
        return {'type': 'text', 'data': resp.text or ''}
    except Exception as exc:
        return {
            'type': 'text',
            'data': f'AI service error: {exc}',
        }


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

    if intent['intent'] == 'product_search':
        result = handle_product_search(intent)
    elif intent['intent'] == 'shop_search':
        result = handle_shop_search(intent)
    elif intent['intent'] == 'product_compare':
        result = handle_compare(intent)
    else:
        result = general_chat(message)

    return Response({**result, 'intent': intent})
