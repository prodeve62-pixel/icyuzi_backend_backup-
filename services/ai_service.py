"""
DeepSeek-backed AI service for Icyuzi Market.

Single integration point for every LLM call in the project. The rest of the
application (chat assistant, product-description generator, etc.) imports the
helpers here and never talks to the AI provider directly — so swapping models
or providers again later is a one-file change.

Provider
--------
DeepSeek, accessed through the official OpenAI Python SDK (DeepSeek exposes an
OpenAI-compatible Chat Completions API):

    from openai import OpenAI
    client = OpenAI(api_key=os.getenv("DEEPSEEK_API_KEY"),
                    base_url="https://api.deepseek.com")

Configuration (environment variables)
-------------------------------------
DEEPSEEK_API_KEY   required — the API key. Never hard-coded.
DEEPSEEK_MODEL     optional — chat model id (default: "deepseek-chat").
DEEPSEEK_BASE_URL  optional — override the API base (default DeepSeek prod).
DEEPSEEK_TIMEOUT   optional — per-request timeout in seconds (default: 20).

Public surface
--------------
generate_ai_response(user_message, products, shops, conversation_history, ...)
    Grounded shopping-assistant reply. Builds a context block from the
    marketplace data the caller already fetched from the database and asks
    DeepSeek to answer using ONLY that context.

generate_json(prompt, *, system=None, ...)
    Strict-JSON generation used by the product/service copy generators.

is_configured()
    True when DEEPSEEK_API_KEY is present.

friendly_error(exc, language='en')
    Maps an AIServiceError to a short, user-facing message (en/rw).

Errors
------
All failures raise a subclass of AIServiceError:
    AIConfigError       — missing/invalid API key or SDK not installed.
    AIUnavailableError  — timeout, rate limit, network or upstream error.
Callers decide whether to surface friendly_error() or fall back to a
non-AI code path (the chat views fall back to their rule-based text so the
assistant keeps working even with no key configured).
"""
from __future__ import annotations

import logging
import os
from typing import Any, Iterable, Optional, Sequence

logger = logging.getLogger(__name__)


# ─── Configuration ─────────────────────────────────────────────────────── #

DEEPSEEK_BASE_URL = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
DEEPSEEK_MODEL = os.environ.get("DEEPSEEK_MODEL", "deepseek-chat")

try:
    DEEPSEEK_TIMEOUT = float(os.environ.get("DEEPSEEK_TIMEOUT", "20"))
except (TypeError, ValueError):
    DEEPSEEK_TIMEOUT = 20.0

# How many prior turns to forward as conversation context.
_MAX_HISTORY_TURNS = 8
# Hard caps so a huge catalogue never blows the prompt budget.
_MAX_PRODUCTS_IN_CONTEXT = 8
_MAX_SHOPS_IN_CONTEXT = 6
_MAX_CATEGORIES_IN_CONTEXT = 25


# ─── System prompt ─────────────────────────────────────────────────────── #

SYSTEM_PROMPT = (
    "You are Icyuzi Market AI, the shopping assistant for Icyuzi Market — "
    "Rwanda's online marketplace.\n\n"
    "You help customers find products, compare prices, explain product "
    "specifications, recommend shops, and answer questions using ONLY the "
    "information provided from the Icyuzi Market database in each message.\n\n"
    "Rules you must always follow:\n"
    "1. NEVER invent products, shops, prices, or specifications. Only mention "
    "items that appear in the provided marketplace data.\n"
    "2. If the provided data does not contain the answer, clearly say you "
    "don't have that information instead of making it up. Suggest the customer "
    "try a different search term or browse categories.\n"
    "3. Prices are in Rwandan Francs (RWF). Be accurate with numbers.\n"
    "4. Respond naturally in the SAME language the customer used — English or "
    "Kinyarwanda. Do not mix languages in a single reply.\n"
    "5. Be concise, friendly, and helpful. Use short paragraphs or bullet "
    "points. When recommending, briefly explain why (price, popularity, "
    "value).\n"
    "6. Do not output raw JSON, code, or internal field names — write for a "
    "shopper."
)


# ─── Exceptions ────────────────────────────────────────────────────────── #

class AIServiceError(Exception):
    """Base class for all AI service failures."""


class AIConfigError(AIServiceError):
    """Missing API key / SDK, or the provider rejected the credentials."""


class AIUnavailableError(AIServiceError):
    """Transient failure: timeout, rate limit, network or upstream error."""


# ─── Client ────────────────────────────────────────────────────────────── #

def is_configured() -> bool:
    """Return True when a DeepSeek API key is available."""
    return bool(os.environ.get("DEEPSEEK_API_KEY"))


def _get_client() -> Any:
    """Build an OpenAI SDK client pointed at DeepSeek.

    Raises AIConfigError when the key is missing or the SDK is not installed.
    A fresh client per call keeps this thread-safe (the chat views and the
    email daemon thread both use it) without shared mutable state.
    """
    api_key = os.environ.get("DEEPSEEK_API_KEY")
    if not api_key:
        raise AIConfigError(
            "DEEPSEEK_API_KEY is not set — add it to the environment and "
            "redeploy."
        )
    try:
        from openai import OpenAI
    except ImportError as exc:  # pragma: no cover - depends on install
        raise AIConfigError(
            "The 'openai' package is not installed. Add it to requirements.txt "
            "and reinstall dependencies."
        ) from exc

    return OpenAI(
        api_key=api_key,
        base_url=DEEPSEEK_BASE_URL,
        timeout=DEEPSEEK_TIMEOUT,
    )


def _raise_from_openai(exc: Exception) -> "AIServiceError":
    """Translate an OpenAI-SDK exception into our typed error hierarchy."""
    # Import lazily so the module still imports when the SDK is absent.
    try:
        import openai
    except Exception:  # pragma: no cover
        return AIUnavailableError(str(exc))

    if isinstance(exc, getattr(openai, "AuthenticationError", ())):
        return AIConfigError("The DeepSeek API key is invalid or unauthorized.")
    if isinstance(exc, getattr(openai, "PermissionDeniedError", ())):
        return AIConfigError("The DeepSeek API key lacks permission for this request.")
    if isinstance(exc, getattr(openai, "RateLimitError", ())):
        return AIUnavailableError("The AI service is rate limited. Please try again shortly.")
    if isinstance(exc, getattr(openai, "APITimeoutError", ())):
        return AIUnavailableError("The AI service timed out. Please try again.")
    if isinstance(exc, getattr(openai, "APIConnectionError", ())):
        return AIUnavailableError("Could not reach the AI service. Please try again.")
    if isinstance(exc, getattr(openai, "APIError", ())):
        return AIUnavailableError("The AI service returned an error. Please try again.")
    return AIUnavailableError(str(exc))


# ─── Context builders ──────────────────────────────────────────────────── #

def _fmt_price(value: Any) -> str:
    """Format a numeric price as 'NNN,NNN RWF'; fall back gracefully."""
    try:
        return f"{int(float(value)):,} RWF"
    except (TypeError, ValueError):
        return "price on request"


def _product_line(product: dict) -> str:
    """One compact catalogue line for a product dict (chat.tools shape)."""
    name = product.get("name") or product.get("name_en") or "Unnamed product"
    price = product.get("price_formatted") or _fmt_price(product.get("price"))
    shop = product.get("shop_name") or "unknown shop"
    parts = [f"- {name} | {price} | Store: {shop}"]
    category = product.get("category")
    if category:
        parts.append(f"Category: {category}")
    stock = product.get("stock")
    if isinstance(stock, int):
        parts.append("In stock" if stock > 0 else "Out of stock")
    return " | ".join(parts)


def _shop_line(shop: dict) -> str:
    """One compact directory line for a shop/vendor dict."""
    name = shop.get("shop_name") or "Unnamed shop"
    category = shop.get("category") or "general"
    location = shop.get("district") or shop.get("address") or "Rwanda"
    line = f"- {name} | {category} | {location}"
    url = shop.get("url")
    if url:
        line += f" | {url}"
    return line


def build_context(
    products: Optional[Sequence[dict]] = None,
    shops: Optional[Sequence[dict]] = None,
    categories: Optional[Iterable[str]] = None,
    extra_context: Optional[str] = None,
) -> str:
    """Assemble the grounded marketplace-data block sent to the model.

    Everything the model is allowed to reference lives here; nothing else.
    `extra_context` carries non-catalogue facts (payment, delivery, returns,
    subscription info) already resolved by the caller.
    """
    blocks: list[str] = []

    if extra_context and str(extra_context).strip():
        blocks.append(str(extra_context).strip())

    products = list(products or [])[:_MAX_PRODUCTS_IN_CONTEXT]
    if products:
        lines = "\n".join(_product_line(p) for p in products)
        blocks.append(f"Available products:\n{lines}")

    shops = list(shops or [])[:_MAX_SHOPS_IN_CONTEXT]
    if shops:
        lines = "\n".join(_shop_line(s) for s in shops)
        blocks.append(f"Available shops:\n{lines}")

    if categories:
        names = [str(c).strip() for c in categories if str(c).strip()]
        names = names[:_MAX_CATEGORIES_IN_CONTEXT]
        if names:
            blocks.append("Marketplace categories:\n" + ", ".join(names))

    if not blocks:
        return "No matching marketplace data was found for this request."
    return "\n\n".join(blocks)


def _history_messages(conversation_history: Optional[Sequence[Any]]) -> list[dict]:
    """Normalise ChatMessage rows (or dicts) into OpenAI chat messages.

    Accepts objects exposing `.role`/`.content` or dicts with the same keys.
    Only 'user' and 'assistant' turns are forwarded; anything else is skipped.
    """
    if not conversation_history:
        return []
    turns = list(conversation_history)[-_MAX_HISTORY_TURNS:]
    messages: list[dict] = []
    for turn in turns:
        if isinstance(turn, dict):
            role = turn.get("role")
            content = turn.get("content")
        else:
            role = getattr(turn, "role", None)
            content = getattr(turn, "content", None)
        if role not in ("user", "assistant") or not content:
            continue
        messages.append({"role": role, "content": str(content)[:1500]})
    return messages


# ─── Public API ────────────────────────────────────────────────────────── #

def generate_ai_response(
    user_message: str,
    products: Optional[Sequence[dict]] = None,
    shops: Optional[Sequence[dict]] = None,
    conversation_history: Optional[Sequence[Any]] = None,
    *,
    categories: Optional[Iterable[str]] = None,
    extra_context: Optional[str] = None,
    language: Optional[str] = None,
    system_prompt: str = SYSTEM_PROMPT,
    temperature: float = 0.4,
    max_tokens: int = 700,
) -> str:
    """Generate a grounded shopping-assistant reply via DeepSeek.

    The caller is expected to have already queried the Icyuzi database and to
    pass the resulting `products` / `shops` (and optionally `categories`).
    The model is instructed to answer using ONLY that data.

    Parameters
    ----------
    user_message
        The raw customer message.
    products, shops
        Lists of serialised dicts (chat.tools._product_to_dict /
        _vendor_to_dict shape). Either may be empty.
    conversation_history
        Prior turns (ChatMessage rows or {role, content} dicts), oldest first.
    categories
        Optional iterable of category names to expose for browsing hints.
    language
        'en' or 'rw' — nudges the reply language (the model also detects it).
    system_prompt, temperature, max_tokens
        Generation controls with production-safe defaults.

    Returns
    -------
    str
        The assistant's natural-language reply.

    Raises
    ------
    AIConfigError, AIUnavailableError
        On configuration or transient provider failures.
    """
    user_message = (user_message or "").strip()
    if not user_message:
        raise AIServiceError("user_message must not be empty.")

    client = _get_client()

    context = build_context(
        products=products,
        shops=shops,
        categories=categories,
        extra_context=extra_context,
    )
    lang_hint = ""
    if language == "rw":
        lang_hint = "\n\nReply in Kinyarwanda."
    elif language == "en":
        lang_hint = "\n\nReply in English."

    grounded_user_turn = (
        f"{context}\n\n"
        f"Customer message:\n{user_message}\n\n"
        "Answer the customer using only the marketplace data above."
        f"{lang_hint}"
    )

    messages: list[dict] = [{"role": "system", "content": system_prompt}]
    messages.extend(_history_messages(conversation_history))
    messages.append({"role": "user", "content": grounded_user_turn})

    try:
        completion = client.chat.completions.create(
            model=DEEPSEEK_MODEL,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
        )
    except AIServiceError:
        raise
    except Exception as exc:
        logger.warning("DeepSeek chat completion failed: %s", exc)
        raise _raise_from_openai(exc) from exc

    try:
        text = (completion.choices[0].message.content or "").strip()
    except (AttributeError, IndexError) as exc:
        raise AIUnavailableError("The AI service returned an empty response.") from exc

    if not text:
        raise AIUnavailableError("The AI service returned an empty response.")
    return text


def generate_json(
    prompt: str,
    *,
    system: Optional[str] = None,
    temperature: float = 0.7,
    max_tokens: int = 1200,
) -> str:
    """Generate strict JSON via DeepSeek's JSON output mode.

    Returns the raw JSON string (the caller parses/validates it). Used by the
    product-description, specifications and service-listing generators.

    Raises AIConfigError / AIUnavailableError on failure.
    """
    prompt = (prompt or "").strip()
    if not prompt:
        raise AIServiceError("prompt must not be empty.")

    client = _get_client()

    messages: list[dict] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})

    try:
        completion = client.chat.completions.create(
            model=DEEPSEEK_MODEL,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format={"type": "json_object"},
        )
    except AIServiceError:
        raise
    except Exception as exc:
        logger.warning("DeepSeek JSON completion failed: %s", exc)
        raise _raise_from_openai(exc) from exc

    try:
        text = (completion.choices[0].message.content or "").strip()
    except (AttributeError, IndexError) as exc:
        raise AIUnavailableError("The AI service returned an empty response.") from exc

    if not text:
        raise AIUnavailableError("The AI service returned an empty response.")
    return text


# ─── User-facing error messages ────────────────────────────────────────── #

_FRIENDLY_ERRORS = {
    "config": {
        "en": "The shopping assistant is temporarily unavailable. Please try again later.",
        "rw": "Umufasha wo guhaha ntabwo aboneka ubu. Ongera ugerageze nyuma.",
    },
    "unavailable": {
        "en": "I'm having trouble reaching the assistant right now. Please try again in a moment.",
        "rw": "Mfite ikibazo cyo kugera ku mufasha ubu. Ongera ugerageze mu kanya.",
    },
}


def friendly_error(exc: Exception, language: str = "en") -> str:
    """Return a short, user-facing message for an AI failure (en/rw)."""
    lang = language if language in ("en", "rw") else "en"
    key = "config" if isinstance(exc, AIConfigError) else "unavailable"
    return _FRIENDLY_ERRORS[key][lang]
