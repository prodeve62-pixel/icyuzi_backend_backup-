"""
POST /api/chat/

Icyuzi Assistant — Gemini agent with native function calling.

Three tools the model can call:
  - search_products(query, max_price?, sort_by?)
  - find_shops(query, location?)
  - get_product_details(product_id)

The model decides when to call them. Greetings, language switches, and
general conversation never trigger a tool call.

Request:
    { "message": "...", "history": [{role, parts}|{role, content}, ...] }

Response (JSON):
    {
      "reply":    "<assistant text>",
      "products": [...],          # populated when search_products / get_product_details ran
      "shops":    [...],          # populated when find_shops ran
      "tool_calls": ["search_products", ...]   # debug aid
    }
"""
import os

import google.generativeai as genai
from rest_framework import status as http_status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from chat.tools import execute_tool


# ─────────────────────────────────────────────────────────────────────────────
# System instruction (verbatim from the upgrade brief)
# ─────────────────────────────────────────────────────────────────────────────

SYSTEM_INSTRUCTION = (
    "You are the official Icyuzi Market AI Assistant. You are friendly, "
    "helpful, and highly capable.\n"
    "CRITICAL: You are fully bilingual in English and Kinyarwanda. Always "
    "mirror the user's language. If they speak Kinyarwanda, you MUST reply "
    "natively in Kinyarwanda.\n"
    "You can have general conversations and help users with anything. If "
    "they want to shop, find specific stores, get the lowest prices, or "
    "find items near them, use your available tools to query the database. "
    "Do not hallucinate products; only show what the tools return."
)


# ─────────────────────────────────────────────────────────────────────────────
# Gemini tool schemas (proto definitions — more reliable than docstring parsing)
# ─────────────────────────────────────────────────────────────────────────────

_T = genai.protos.Type
_S = genai.protos.Schema


def _build_tools():
    return [
        genai.protos.Tool(
            function_declarations=[
                genai.protos.FunctionDeclaration(
                    name='search_products',
                    description=(
                        'Search the Icyuzi Market product catalogue. Use this '
                        'whenever the user wants to find, buy, or browse a '
                        'product. Pass sort_by="price_asc" when the user asks '
                        'for the cheapest options or best deals.'
                    ),
                    parameters=_S(
                        type=_T.OBJECT,
                        properties={
                            'query': _S(
                                type=_T.STRING,
                                description=(
                                    'Core product noun(s). Strip filler — '
                                    '"Samsung phone" not "do you have any '
                                    'Samsung phones".'
                                ),
                            ),
                            'max_price': _S(
                                type=_T.NUMBER,
                                description='Optional max price in RWF.',
                            ),
                            'sort_by': _S(
                                type=_T.STRING,
                                description=(
                                    '"relevance" (default) | "price_asc" '
                                    '(cheapest first, use for "best deals") | '
                                    '"price_desc"'
                                ),
                            ),
                        },
                        required=['query'],
                    ),
                ),
                genai.protos.FunctionDeclaration(
                    name='find_shops',
                    description=(
                        'Discover vendor shops on Icyuzi Market. Use this when '
                        'the user wants to find a specific store, browse vendors '
                        'in an area, or shop near them. If the user mentions a '
                        'place ("near Kigali", "in Huye"), pass it as `location`.'
                    ),
                    parameters=_S(
                        type=_T.OBJECT,
                        properties={
                            'query': _S(
                                type=_T.STRING,
                                description=(
                                    'Shop name, category, or vendor type — '
                                    'e.g. "electronics", "fashion".'
                                ),
                            ),
                            'location': _S(
                                type=_T.STRING,
                                description=(
                                    'District / city / province name. Shops '
                                    'matching this location are surfaced first.'
                                ),
                            ),
                        },
                        required=['query'],
                    ),
                ),
                genai.protos.FunctionDeclaration(
                    name='get_product_details',
                    description=(
                        'Fetch full details for a specific product by id. Call '
                        'this when the user asks "tell me more about", "what '
                        'are the specs of", or references a product id from a '
                        'previous search result.'
                    ),
                    parameters=_S(
                        type=_T.OBJECT,
                        properties={
                            'product_id': _S(
                                type=_T.INTEGER,
                                description='Product id from a previous result.',
                            ),
                        },
                        required=['product_id'],
                    ),
                ),
            ]
        )
    ]


# ─────────────────────────────────────────────────────────────────────────────
# History normalisation
# ─────────────────────────────────────────────────────────────────────────────

def _to_gemini_history(history):
    """Accept {role/parts} (Gemini native) or {role/content} (legacy).
    Maps "assistant" → "model". Drops any function-call internals from old
    sessions — those stay server-side."""
    out = []
    for msg in history or []:
        role = msg.get('role', 'user')
        if role == 'assistant':
            role = 'model'
        if role not in ('user', 'model'):
            continue
        parts = msg.get('parts') or msg.get('content', '')
        if isinstance(parts, str):
            parts = [parts]
        text_parts = [p for p in parts if isinstance(p, str) and p.strip()]
        if text_parts:
            out.append({'role': role, 'parts': text_parts})
    return out


# ─────────────────────────────────────────────────────────────────────────────
# View
# ─────────────────────────────────────────────────────────────────────────────

_MAX_TOOL_LOOPS = 4  # safety cap against infinite tool-call loops
_MODEL_NAME = 'gemini-1.5-flash'


@api_view(['POST'])
@permission_classes([AllowAny])
def chat_endpoint(request):
    """POST /api/chat/"""
    # Parse body
    message = request.data.get('message', '')
    history = request.data.get('history', [])

    # Backward compat: old {"messages":[...]} format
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

    api_key = os.environ.get('GEMINI_API_KEY')
    if not api_key:
        return Response(
            {'error': 'AI service is not configured.'},
            status=http_status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    try:
        genai.configure(api_key=api_key)
        model = genai.GenerativeModel(
            model_name=_MODEL_NAME,
            tools=_build_tools(),
            system_instruction=SYSTEM_INSTRUCTION,
        )
        chat = model.start_chat(history=_to_gemini_history(history))
        response = chat.send_message(message)

        # Aggregated structured output the frontend renders alongside `reply`.
        products = []
        shops = []
        tool_calls_made = []

        for _ in range(_MAX_TOOL_LOOPS):
            fn_calls = [
                part.function_call
                for part in response.parts
                if hasattr(part, 'function_call') and part.function_call.name
            ]
            if not fn_calls:
                break  # final text response

            fn_response_parts = []
            for fc in fn_calls:
                args = dict(fc.args)
                tool_calls_made.append(fc.name)
                result = execute_tool(fc.name, args, request=request)
                # Surface structured data to the frontend; keep `text` for the model.
                if fc.name in ('search_products', 'get_product_details'):
                    data = result.get('data')
                    if isinstance(data, list):
                        products = data
                    elif isinstance(data, dict):
                        products = [data]
                elif fc.name == 'find_shops':
                    if isinstance(result.get('data'), list):
                        shops = result['data']

                fn_response_parts.append(
                    genai.protos.Part(
                        function_response=genai.protos.FunctionResponse(
                            name=fc.name,
                            response={'result': result.get('text', '')},
                        )
                    )
                )

            response = chat.send_message(fn_response_parts)

        return Response({
            'text': response.text,
            'reply': response.text,    # backward-compat alias for older frontend builds
            'products': products,
            'shops': shops,
            'tool_calls': tool_calls_made,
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
