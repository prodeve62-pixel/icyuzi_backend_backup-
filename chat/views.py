"""
POST /api/chat/

Icyuzi Assistant — conversational AI shopping agent powered by Gemini.

Request body (primary format):
  {
    "message": "user text",
    "history": [
      {"role": "user",  "parts": ["previous user turn"]},
      {"role": "model", "parts": ["previous model turn"]},
      ...
    ]
  }

Backward-compatible format also accepted:
  {
    "messages": [
      {"role": "user",      "content": "..."},
      {"role": "assistant", "content": "..."},
      ...
    ]
  }

Response:
  {
    "response":     "AI message here",
    "context_used": true | false
  }
"""
import os
import google.generativeai as genai
from django.db.models import Q
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework import status as http_status


SYSTEM_INSTRUCTION = (
    "You are the official AI Assistant for Icyuzi Market, an e-commerce platform in Rwanda. "
    "Be helpful, polite, and concise. "
    "Respond in the same language the user writes in (English or Kinyarwanda). "
    "When database context is provided at the start of a message, use it to answer product "
    "queries accurately. If a product isn't in the context, tell the user to try the search bar. "
    "Never invent product names, prices, or shop names. "
    "For payment questions: Icyuzi uses MTN MoMo Pay and Airtel Money (MoMo number: 641647). "
    "For delivery: vendors handle delivery nationwide, typically 1–3 days in Kigali, "
    "2–5 days upcountry. Always mention prices in RWF."
)


# ─────────────────────────────────────────────────────────────────────────────
# DB context retrieval
# ─────────────────────────────────────────────────────────────────────────────

def _build_product_context(message: str) -> str:
    """
    Keyword-search active products from visible shops and format the top 5
    as a context string to inject into the Gemini prompt.
    Returns an empty string when no relevant products are found so the caller
    can skip the context block entirely.
    """
    from products.models import Product
    from users.models import VendorProfile
    from products.views import _public_shop_q

    # Strip punctuation and keep words > 3 chars to avoid noise terms like "the", "for"
    keywords = [
        w.strip('?.,!()') for w in message.split()
        if len(w.strip('?.,!()')) > 3
    ]
    if not keywords:
        return ''

    visible_vendors = VendorProfile.objects.filter(_public_shop_q()).values('user_id')

    q = Q()
    for kw in keywords[:6]:
        q |= (
            Q(name_en__icontains=kw)
            | Q(name_rw__icontains=kw)
            | Q(description_en__icontains=kw)
        )

    products = (
        Product.objects
        .filter(is_active=True, vendor_id__in=visible_vendors)
        .filter(q)
        .select_related('vendor__vendor_profile')
        .order_by('-view_count', '-like_count')
        [:5]
    )

    if not products:
        return ''

    lines = []
    for p in products:
        try:
            shop = p.vendor.vendor_profile.shop_name
        except Exception:
            shop = 'Unknown Shop'
        lines.append(f"- {p.name_en} ({int(p.price):,} RWF, Shop: {shop})")

    return "Available Products Context:\n" + "\n".join(lines)


# ─────────────────────────────────────────────────────────────────────────────
# History format conversion
# ─────────────────────────────────────────────────────────────────────────────

def _to_gemini_history(history: list) -> list:
    """
    Normalise history to Gemini's {role, parts} format.

    Accepts either:
      {"role": "user"|"model",     "parts": ["..."]}   (native Gemini)
      {"role": "user"|"assistant", "content": "..."}   (legacy Claude format)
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
    """
    POST /api/chat/
    """
    # ── Parse payload ──────────────────────────────────────────────────────
    message = request.data.get('message', '')
    history = request.data.get('history', [])

    # Backward compat: accept old {"messages": [...]} array format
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

    # ── API key check ──────────────────────────────────────────────────────
    api_key = os.environ.get('GEMINI_API_KEY')
    if not api_key:
        return Response(
            {'error': 'AI service is not configured.'},
            status=http_status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    # ── Build DB context and compose prompt ───────────────────────────────
    context = _build_product_context(message)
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
            'response': gemini_response.text,
            'context_used': bool(context),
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
