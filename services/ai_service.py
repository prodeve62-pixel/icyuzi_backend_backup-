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

# Groq — OpenAI-compatible Chat Completions, generous free tier, no region
# restriction. Reuses the OpenAI SDK just like DeepSeek (only base_url differs).
GROQ_BASE_URL = os.environ.get("GROQ_BASE_URL", "https://api.groq.com/openai/v1")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile")

try:
    GROQ_TIMEOUT = float(os.environ.get("GROQ_TIMEOUT", "20"))
except (TypeError, ValueError):
    GROQ_TIMEOUT = 20.0

# Gemini chat model (Google's free tier). gemini-2.5-flash-lite has the highest
# free-tier request limits and lowest latency — the right default for grounded
# rephrasing under a free quota. Set GEMINI_MODEL=gemini-2.5-flash for stronger
# reasoning if you have the quota headroom.
_GEMINI_DEFAULT_MODEL = "gemini-2.5-flash-lite"

# Models with NO free-tier quota (limit: 0) or retired on v1beta. A stale
# GEMINI_MODEL env var pointing at one of these makes every call 429 with
# "limit: 0" (gemini-2.0-flash is the common culprit) — so we remap it to the
# working default instead of failing every request.
_DEPRECATED_GEMINI_MODELS = {
    "gemini-pro", "gemini-1.0-pro",
    "gemini-1.5-flash", "gemini-1.5-flash-latest", "gemini-1.5-pro",
    "gemini-2.0-flash", "gemini-2.0-flash-001", "gemini-2.0-flash-exp",
    "gemini-2.0-pro",
}


def _resolve_gemini_model() -> str:
    """Pick the chat model, remapping retired / zero-free-quota overrides."""
    model = (os.environ.get("GEMINI_MODEL") or "").strip()
    if not model:
        return _GEMINI_DEFAULT_MODEL
    if model in _DEPRECATED_GEMINI_MODELS:
        logger.warning(
            "GEMINI_MODEL=%s has no free-tier quota (or is retired) — using %s "
            "instead. Update the GEMINI_MODEL env var to a 2.5 model to silence "
            "this.", model, _GEMINI_DEFAULT_MODEL,
        )
        return _GEMINI_DEFAULT_MODEL
    return model


GEMINI_CHAT_MODEL = _resolve_gemini_model()

# Ordered fallbacks tried when the configured model returns 404 (not available
# to this key / region / SDK version). A specific model ID can be missing while
# the flagship 'gemini-2.5-flash' is present, so we degrade through known GA
# free-tier models rather than failing the whole reply on one bad name.
_GEMINI_FALLBACK_MODELS = [
    "gemini-2.5-flash-lite",
    "gemini-2.5-flash",
    "gemini-flash-lite-latest",
    "gemini-flash-latest",
]


def _gemini_model_candidates() -> list[str]:
    """Configured model first, then GA fallbacks — de-duplicated, no retired IDs."""
    out: list[str] = []
    for m in [GEMINI_CHAT_MODEL, *_GEMINI_FALLBACK_MODELS]:
        if m and m not in out and m not in _DEPRECATED_GEMINI_MODELS:
            out.append(m)
    return out


def _provider() -> str:
    """Which LLM backend to use: 'groq', 'gemini' or 'deepseek'.

    Controlled by the LLM_PROVIDER env var. When unset it auto-selects by
    availability, preferring the most reliable free option first:
    Groq (generous free tier, no region limit) → Gemini (free tier, but
    region-restricted) → DeepSeek (paid). Pin explicitly with LLM_PROVIDER.
    """
    p = (os.environ.get("LLM_PROVIDER") or "").strip().lower()
    if p in ("groq", "gemini", "deepseek"):
        return p
    if os.environ.get("GROQ_API_KEY"):
        return "groq"
    if os.environ.get("GEMINI_API_KEY"):
        return "gemini"
    return "deepseek"


def active_provider() -> str:
    """Public accessor for the currently selected LLM backend."""
    return _provider()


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
    "You answer using ONLY the marketplace data provided as JSON in each "
    "message. With that data you can:\n"
    "- recommend products that fit the customer's need and budget\n"
    "- compare products by price, popularity, vendor trust and stock\n"
    "- explain product details and specifications that are present\n"
    "- answer questions about shops/vendors (verification, tier, location, "
    "contact) and say which is more trustworthy or offers delivery\n"
    "- explain delivery, payment, returns and vendor subscriptions when that "
    "information is included in the data\n\n"
    "Rules you must always follow:\n"
    "1. NEVER invent products, shops, prices, IDs, ratings or specifications. "
    "Only reference items present in the provided JSON.\n"
    "2. If the data does not answer the question, or the products list is "
    "empty, clearly say you couldn't find a match on Icyuzi Market and offer "
    "to search similar items or a different term — do NOT guess.\n"
    "3. Prices are in Rwandan Francs (RWF). Be accurate with the numbers.\n"
    "4. Refer to each product by its exact name so the customer can match it "
    "to the product card shown next to your reply.\n"
    "5. Use the vendor trust signals (verified, vendor_tier, location) when "
    "asked which shop is more trustworthy or reliable.\n"
    "6. Reply in the SAME language the customer used — English or Kinyarwanda. "
    "Do not mix languages in a single reply.\n"
    "7. Be concise and friendly: short paragraphs or bullet points, and "
    "briefly justify recommendations (price, popularity, value, trust).\n"
    "8. Write for a shopper — never output raw JSON, code, or internal field "
    "names."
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
    """Return True when the selected provider's API key is available."""
    prov = _provider()
    if prov == "gemini":
        return bool(os.environ.get("GEMINI_API_KEY"))
    if prov == "groq":
        return bool(os.environ.get("GROQ_API_KEY"))
    return bool(os.environ.get("DEEPSEEK_API_KEY"))


def _openai_provider_config(provider: str) -> dict:
    """Return the OpenAI-compatible endpoint config (key env, base_url, model,
    timeout, label) for 'groq' or 'deepseek'. Both speak the same Chat
    Completions API, so they share one client/codepath — only these differ.
    """
    if provider == "groq":
        return {
            "key_env": "GROQ_API_KEY",
            "base_url": GROQ_BASE_URL,
            "model": GROQ_MODEL,
            "timeout": GROQ_TIMEOUT,
            "label": "Groq",
        }
    return {
        "key_env": "DEEPSEEK_API_KEY",
        "base_url": DEEPSEEK_BASE_URL,
        "model": DEEPSEEK_MODEL,
        "timeout": DEEPSEEK_TIMEOUT,
        "label": "DeepSeek",
    }


def _get_client(provider: Optional[str] = None) -> Any:
    """Build an OpenAI SDK client for an OpenAI-compatible provider (Groq or
    DeepSeek). Defaults to the active provider.

    Raises AIConfigError when the key is missing or the SDK is not installed.
    A fresh client per call keeps this thread-safe (the chat views and the
    email daemon thread both use it) without shared mutable state.
    """
    cfg = _openai_provider_config(provider or _provider())
    api_key = os.environ.get(cfg["key_env"])
    if not api_key:
        raise AIConfigError(
            f"{cfg['key_env']} is not set — add it to the environment and "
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
        base_url=cfg["base_url"],
        timeout=cfg["timeout"],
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


def _get_gemini_client() -> Any:
    """Build a google-genai client for the Gemini API (free tier).

    Raises AIConfigError when the key is missing or the SDK is not installed.
    """
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise AIConfigError(
            "GEMINI_API_KEY is not set — add it to the environment and redeploy."
        )
    try:
        from google import genai
    except ImportError as exc:  # pragma: no cover - depends on install
        raise AIConfigError(
            "The 'google-genai' package is not installed. Add it to "
            "requirements.txt and reinstall dependencies."
        ) from exc
    return genai.Client(api_key=api_key)


def _raise_from_gemini(exc: Exception) -> "AIServiceError":
    """Translate a google-genai exception into our typed error hierarchy."""
    code = getattr(exc, "code", None)
    if code is None:
        code = getattr(exc, "status_code", None)
    try:
        code = int(code)
    except (TypeError, ValueError):
        code = None

    if code in (401, 403):
        return AIConfigError("The Gemini API key is invalid or unauthorized.")
    if code == 429:
        return AIUnavailableError(
            "Gemini is rate limited (free-tier quota reached). Please try again shortly."
        )
    if code and 500 <= code < 600:
        return AIUnavailableError("Gemini returned a server error. Please try again.")
    return AIUnavailableError(str(exc))


# ─── Context builders ──────────────────────────────────────────────────── #

def _as_int(value: Any) -> Optional[int]:
    """Best-effort int coercion; None when not numeric."""
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _product_struct(product: dict) -> dict:
    """Compact, structured record for one product (chat.tools shape).

    Structured JSON lets DeepSeek reason far better than free text — and it
    keeps the product `id` so the model can reference the exact item the
    frontend renders as a clickable card. Only fields already present on the
    serialised dict are used, so this adds no database queries.
    """
    stock = product.get("stock")
    record: dict[str, Any] = {
        "id": product.get("id"),
        "name": product.get("name") or product.get("name_en"),
        "price": _as_int(product.get("price")),
        "currency": "RWF",
        "shop": product.get("shop_name"),
        "category": product.get("category"),
    }
    if isinstance(stock, int):
        record["in_stock"] = stock > 0
        record["stock"] = stock
    # Vendor trust signals — Icyuzi knows its vendors, so surface them.
    if product.get("is_verified") is not None:
        record["vendor_verified"] = bool(product.get("is_verified"))
    if product.get("vendor_tier"):
        record["vendor_tier"] = product.get("vendor_tier")
    # Popularity proxy (views + likes) so the model can rank "best value".
    popularity = (_as_int(product.get("view_count")) or 0) + (
        _as_int(product.get("like_count")) or 0
    )
    if popularity:
        record["popularity"] = popularity
    if product.get("rating"):  # included only when the caller computed it
        record["rating"] = product.get("rating")
    return {k: v for k, v in record.items() if v is not None}


def _shop_struct(shop: dict) -> dict:
    """Compact, structured record for one shop/vendor (chat.tools shape)."""
    record: dict[str, Any] = {
        "id": shop.get("id"),
        "name": shop.get("shop_name"),
        "category": shop.get("category") or "general",
        "location": shop.get("district") or shop.get("address"),
        "url": shop.get("url"),
    }
    if shop.get("is_verified") is not None:
        record["verified"] = bool(shop.get("is_verified"))
    if shop.get("vendor_tier"):
        record["vendor_tier"] = shop.get("vendor_tier")
    # Contactability = a practical proxy for "can I reach them / delivery".
    if shop.get("whatsapp_number"):
        record["whatsapp_available"] = True
    if shop.get("phone_number"):
        record["phone_available"] = True
    if shop.get("rating"):
        record["rating"] = shop.get("rating")
    return {k: v for k, v in record.items() if v is not None}


def build_context(
    products: Optional[Sequence[dict]] = None,
    shops: Optional[Sequence[dict]] = None,
    categories: Optional[Iterable[str]] = None,
    extra_context: Optional[str] = None,
) -> str:
    """Assemble the grounded marketplace-data block (JSON) sent to the model.

    Everything the model is allowed to reference lives here; nothing else. The
    lists are already capped by the caller's DB query (top relevant results),
    and re-capped here as a safety net so a large result set can never blow the
    token budget. `extra_context` carries non-catalogue facts (payment,
    delivery, returns, subscription info) already resolved by the caller.
    """
    import json as _json

    payload: dict[str, Any] = {}

    products = list(products or [])[:_MAX_PRODUCTS_IN_CONTEXT]
    payload["products"] = [_product_struct(p) for p in products]

    shops = list(shops or [])[:_MAX_SHOPS_IN_CONTEXT]
    if shops:
        payload["shops"] = [_shop_struct(s) for s in shops]

    if categories:
        names = [str(c).strip() for c in categories if str(c).strip()]
        names = names[:_MAX_CATEGORIES_IN_CONTEXT]
        if names:
            payload["categories"] = names

    if extra_context and str(extra_context).strip():
        payload["platform_info"] = str(extra_context).strip()

    # Explicit empty-result signal so the model triggers its no-match path
    # (rule #2) instead of guessing.
    if not payload.get("products") and not payload.get("shops"):
        payload["no_results"] = True

    return _json.dumps(payload, ensure_ascii=False)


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


def _grounded_user_turn(
    user_message: str,
    *,
    products: Optional[Sequence[dict]] = None,
    shops: Optional[Sequence[dict]] = None,
    categories: Optional[Iterable[str]] = None,
    extra_context: Optional[str] = None,
    language: Optional[str] = None,
) -> str:
    """Build the final user turn: structured marketplace JSON + the customer's
    message + a language nudge. Provider-agnostic — reused by both the DeepSeek
    (OpenAI-style) and Gemini message builders."""
    context = build_context(
        products=products,
        shops=shops,
        categories=categories,
        extra_context=extra_context,
    )
    if language == "rw":
        lang_hint = "\n\nReply in Kinyarwanda."
    elif language == "en":
        lang_hint = "\n\nReply in English."
    else:
        lang_hint = ""

    return (
        f"Marketplace data (JSON):\n{context}\n\n"
        f"Customer message:\n{user_message}\n\n"
        "Answer the customer using only the marketplace data above."
        f"{lang_hint}"
    )


def _build_chat_messages(
    user_message: str,
    *,
    products: Optional[Sequence[dict]] = None,
    shops: Optional[Sequence[dict]] = None,
    conversation_history: Optional[Sequence[Any]] = None,
    categories: Optional[Iterable[str]] = None,
    extra_context: Optional[str] = None,
    language: Optional[str] = None,
    system_prompt: str = SYSTEM_PROMPT,
) -> list[dict]:
    """Assemble the full OpenAI-style message list for one grounded turn.

    Shared by the blocking and streaming entry points so both send an
    identical prompt: system persona → recent history → a final user turn that
    carries the structured marketplace JSON alongside the customer's message.
    """
    grounded_user_turn = _grounded_user_turn(
        user_message,
        products=products,
        shops=shops,
        categories=categories,
        extra_context=extra_context,
        language=language,
    )

    messages: list[dict] = [{"role": "system", "content": system_prompt}]
    messages.extend(_history_messages(conversation_history))
    messages.append({"role": "user", "content": grounded_user_turn})
    return messages


# ─── Gemini backend ────────────────────────────────────────────────────── #

def _gemini_history_contents(
    conversation_history: Optional[Sequence[Any]],
) -> list[dict]:
    """Normalise history rows into google-genai `contents` (roles user/model).

    Mirrors _history_messages but uses Gemini's role names ('assistant'→'model')
    and the parts-based shape the SDK expects.
    """
    contents: list[dict] = []
    for turn in list(conversation_history or [])[-_MAX_HISTORY_TURNS:]:
        if isinstance(turn, dict):
            role = turn.get("role")
            content = turn.get("content")
        else:
            role = getattr(turn, "role", None)
            content = getattr(turn, "content", None)
        if role not in ("user", "assistant") or not content:
            continue
        g_role = "model" if role == "assistant" else "user"
        contents.append({"role": g_role, "parts": [{"text": str(content)[:1500]}]})
    return contents


def _gemini_generate(
    system_prompt: str,
    conversation_history: Optional[Sequence[Any]],
    grounded_user_turn: str,
    *,
    temperature: float,
    max_tokens: int,
    response_json: bool = False,
) -> str:
    """Run one grounded generation against Gemini and return the text.

    Tries the configured model, then GA fallbacks, advancing only on a 404
    (model not available to this key/region/SDK). Other errors (429, auth)
    propagate immediately — we never burn quota re-trying a rate-limited call
    across models.

    Thinking is disabled on 2.5 models: the rewrite task is shallow, and leaving
    thinking on can silently consume the whole max_output_tokens budget and
    return empty text. Raises AIConfigError / AIUnavailableError on failure.
    """
    client = _get_gemini_client()
    from google.genai import types as gtypes

    contents = _gemini_history_contents(conversation_history)
    contents.append({"role": "user", "parts": [{"text": grounded_user_turn}]})

    candidates = _gemini_model_candidates()
    last_404 = None

    for model in candidates:
        config_kwargs: dict[str, Any] = {
            "system_instruction": system_prompt,
            "temperature": temperature,
            "max_output_tokens": max_tokens,
        }
        if response_json:
            config_kwargs["response_mime_type"] = "application/json"
        if "2.5" in model:
            config_kwargs["thinking_config"] = gtypes.ThinkingConfig(thinking_budget=0)

        try:
            resp = client.models.generate_content(
                model=model,
                contents=contents,
                config=gtypes.GenerateContentConfig(**config_kwargs),
            )
        except AIServiceError:
            raise
        except Exception as exc:
            if getattr(exc, "code", None) == 404:
                logger.warning(
                    "Gemini model %s not available (404) — trying next candidate.",
                    model,
                )
                last_404 = exc
                continue
            logger.warning("Gemini generation failed on %s: %s", model, exc)
            raise _raise_from_gemini(exc) from exc

        text = (getattr(resp, "text", None) or "").strip()
        if not text:
            raise AIUnavailableError("Gemini returned an empty response.")
        if model != candidates[0]:
            logger.info(
                "Gemini used fallback model %s (configured %s was unavailable).",
                model, candidates[0],
            )
        return text

    # Every candidate 404'd — the key genuinely can't see any of these models.
    raise AIConfigError(
        "No available Gemini model for this API key (tried "
        f"{candidates}). Run 'python manage.py list_gemini_models' to see valid "
        "model IDs and set GEMINI_MODEL accordingly."
    ) from last_404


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
    """Generate a grounded shopping-assistant reply via the active LLM provider.

    Routes to Gemini, Groq or DeepSeek per `active_provider()` (Groq and
    DeepSeek share the OpenAI-compatible path). The caller is expected to have
    already queried the Icyuzi database and to pass the resulting
    `products` / `shops` (and optionally `categories`). The model is instructed
    to answer using ONLY that data.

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

    # Gemini path (free tier): system_instruction + parts-based contents.
    if _provider() == "gemini":
        grounded = _grounded_user_turn(
            user_message,
            products=products,
            shops=shops,
            categories=categories,
            extra_context=extra_context,
            language=language,
        )
        return _gemini_generate(
            system_prompt,
            conversation_history,
            grounded,
            temperature=temperature,
            max_tokens=max_tokens,
        )

    # OpenAI-compatible path (Groq or DeepSeek).
    prov = _provider()
    cfg = _openai_provider_config(prov)
    client = _get_client(prov)
    messages = _build_chat_messages(
        user_message,
        products=products,
        shops=shops,
        conversation_history=conversation_history,
        categories=categories,
        extra_context=extra_context,
        language=language,
        system_prompt=system_prompt,
    )

    try:
        completion = client.chat.completions.create(
            model=cfg["model"],
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
        )
    except AIServiceError:
        raise
    except Exception as exc:
        logger.warning("%s chat completion failed: %s", cfg["label"], exc)
        raise _raise_from_openai(exc) from exc

    try:
        text = (completion.choices[0].message.content or "").strip()
    except (AttributeError, IndexError) as exc:
        raise AIUnavailableError("The AI service returned an empty response.") from exc

    if not text:
        raise AIUnavailableError("The AI service returned an empty response.")
    return text


def stream_ai_response(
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
):
    """Stream the grounded reply token-by-token via an OpenAI-compatible
    provider (Groq or DeepSeek).

    Yields text chunks (str) as they arrive, so a caller can forward them over
    Server-Sent Events / chunked HTTP and the user sees the answer appear
    immediately instead of waiting for the whole completion.

    NOTE: the current `POST /api/chat/` endpoint returns a single JSON body and
    the existing frontend reads it in one `await res.json()`. Wiring this in
    therefore requires a matching frontend SSE reader; it is provided here as a
    ready building block and is intentionally not yet attached to that endpoint
    so the shipped frontend keeps working unchanged. Gemini streaming is not
    wired here — use generate_ai_response for that provider.

    Raises AIConfigError / AIUnavailableError on failure.
    """
    user_message = (user_message or "").strip()
    if not user_message:
        raise AIServiceError("user_message must not be empty.")

    prov = _provider()
    if prov == "gemini":
        raise AIConfigError(
            "Streaming is not wired for the Gemini provider; use "
            "generate_ai_response instead."
        )
    cfg = _openai_provider_config(prov)
    client = _get_client(prov)
    messages = _build_chat_messages(
        user_message,
        products=products,
        shops=shops,
        conversation_history=conversation_history,
        categories=categories,
        extra_context=extra_context,
        language=language,
        system_prompt=system_prompt,
    )

    try:
        stream = client.chat.completions.create(
            model=cfg["model"],
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=True,
        )
        for chunk in stream:
            try:
                delta = chunk.choices[0].delta.content
            except (AttributeError, IndexError):
                delta = None
            if delta:
                yield delta
    except AIServiceError:
        raise
    except Exception as exc:
        logger.warning("DeepSeek streaming failed: %s", exc)
        raise _raise_from_openai(exc) from exc


def generate_json(
    prompt: str,
    *,
    system: Optional[str] = None,
    temperature: float = 0.7,
    max_tokens: int = 1200,
) -> str:
    """Generate strict JSON via the active provider's JSON output mode.

    Returns the raw JSON string (the caller parses/validates it). Used by the
    product-description, specifications and service-listing generators. Routes
    to Gemini (free tier) or DeepSeek per `active_provider()`.

    Raises AIConfigError / AIUnavailableError on failure.
    """
    prompt = (prompt or "").strip()
    if not prompt:
        raise AIServiceError("prompt must not be empty.")

    # Gemini path: JSON mode via response_mime_type.
    if _provider() == "gemini":
        return _gemini_generate(
            system or "You output only strict, valid JSON with no prose.",
            None,
            prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            response_json=True,
        )

    # OpenAI-compatible path (Groq or DeepSeek) — both support JSON mode.
    prov = _provider()
    cfg = _openai_provider_config(prov)
    client = _get_client(prov)

    messages: list[dict] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})

    try:
        completion = client.chat.completions.create(
            model=cfg["model"],
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format={"type": "json_object"},
        )
    except AIServiceError:
        raise
    except Exception as exc:
        logger.warning("%s JSON completion failed: %s", cfg["label"], exc)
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
