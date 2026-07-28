"""
Tool-calling loop for the Icyuzi AI Assistant.

This is the assistant's primary path. The model is given the MCP tool list and
decides for itself what to look up — so "compare these two blenders" works by
the model searching, then comparing, rather than by a regex happening to match
first. Multi-step questions work for the same reason.

    turn = agent.run_turn(message, session=..., language=..., history=...)

Degradation is the point of the design, not an afterthought. `run_turn` raises
`AgentUnavailable` when there is no credential or no MCP server, and the view
falls back to the rule-based intent router in `chat/views.py`. The shopper
always gets an answer.

Privacy rule: `AgentTurn` carries `credential` and `attempts` for logging and
the trace command only. The view must never put them in an HTTP response — the
end user sees one "Icyuzi AI Assistant" and never learns which model answered.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Optional

from django.conf import settings

from assistant import router
from assistant.router import AllCredentialsBusy
from services import ai_service

from . import mcp_client

logger = logging.getLogger('assistant.agent')

# Cap on how many prior turns to replay into the model context.
MAX_HISTORY_TURNS = 8
# Guard against a tool result blowing the prompt budget.
MAX_TOOL_RESULT_CHARS = 6000
# How many products the model reads per tool result. The shopper sees every
# card that came back; this only bounds prompt size.
MAX_PRODUCTS_IN_CONTEXT = 8

# Words that refine a search rather than name a product. Stripped when we
# record what the shopper is shopping for, so "a cheaper hotel room" is
# remembered as "hotel room" and the next turn doesn't search for the word
# "cheaper".
_REFINEMENT_WORDS = frozenset({
    'cheap', 'cheaper', 'cheapest', 'affordable', 'budget', 'low', 'lower',
    'expensive', 'premium', 'better', 'best', 'good', 'nice', 'other', 'another',
    'different', 'alternative', 'similar', 'more', 'less', 'any', 'some',
    'option', 'options', 'one', 'ones', 'thing', 'things', 'item', 'items',
    'show', 'find', 'need', 'want', 'looking', 'give', 'get', 'me', 'my', 'i',
    'a', 'an', 'the', 'for', 'with', 'in', 'on', 'at', 'to', 'of', 'and', 'or',
    'under', 'below', 'above', 'around', 'about', 'than', 'please', 'rwf',
    # Bare follow-ups. Without these, "anything else?" would be recorded as the
    # subject and the next turn would search for the literal words.
    'anything', 'something', 'everything', 'else', 'others', 'available',
    'there', 'that', 'this', 'these', 'those', 'it', 'them', 'what', 'which',
    'is', 'are', 'do', 'does', 'you', 'have', 'has', 'can', 'could', 'would',
    'sell', 'sells', 'selling', 'buy', 'see', 'like', 'also', 'too', 'much',
    'many', 'up', 'down', 'from', 'by', 'but', 'not', 'no', 'yes', 'ok',
})

# Tool-calling instructions layered on top of the shared grounding rules in
# services/ai_service.py::SYSTEM_PROMPT (never invent products, RWF prices,
# mirror the shopper's language, no raw JSON). Those rules are already correct;
# this only adds how to use the tools.
TOOL_SYSTEM_PROMPT = ai_service.SYSTEM_PROMPT + (
    "\n\n"
    "You have tools that read live Icyuzi Market data. Use them:\n"
    "- Call a tool before answering any question about products, prices, stock, "
    "shops or categories. Never answer those from memory.\n"
    "- Search FIRST, ask questions second. If the shopper refers to items "
    "vaguely — 'these two blenders', 'the phones you showed me', 'that shoe' — "
    "search for them and work with the best matches. Only ask the shopper to "
    "clarify if a search actually comes back empty or genuinely ambiguous.\n"
    "- STAY ON SUBJECT. A follow-up like 'a cheaper option', 'anything else?', "
    "'what about in Kigali?' or 'around 20,000' refines the SAME thing the "
    "shopper was already looking for. Keep searching for that subject and only "
    "change the filters. Never switch to a different kind of product unless the "
    "shopper clearly names one.\n"
    "- Put only the product itself in `query`. Words like cheap, cheapest, "
    "affordable, better, best and other are not products — express them as "
    "`max_price`/`min_price` or by sorting the results you get back. Searching "
    "for 'cheap hotel room' finds nothing; search 'hotel room' with a "
    "`max_price` instead.\n"
    "- Only pass `category` if it is one that `list_categories` returned. "
    "Guessing a category name silently filters everything out. When unsure, "
    "leave it off — the search works fine without it.\n"
    "- To compare items whose IDs you don't know, search for them first, then "
    "call the comparison tool with the IDs the search returned.\n"
    "- When a search returns nothing, try one broader or differently-worded "
    "search, or list the categories, before telling the shopper it isn't "
    "available.\n"
    "- If a tool reports an error or that data is unreachable, tell the shopper "
    "you can't check right now — never invent the answer.\n"
    "- Mention it when something is OUT_OF_STOCK or LOW_STOCK, and prefer "
    "recommending items that are in stock.\n"
    "- Do NOT write links, image URLs or 'click here' — every product you "
    "mention is shown to the shopper as a clickable card right below your "
    "reply. Refer to products by name and let the card do the linking.\n"
    "- Once you have what you need, stop calling tools and answer.\n"
    "Write the final answer for a shopper: no tool names, no IDs, no JSON."
)


class AgentUnavailable(Exception):
    """The agentic path can't run — the caller must fall back."""


# ─── Conversation subject memory ───────────────────────────────────────── #
#
# Left to itself, the model re-derives "what are we shopping for?" from
# truncated prose on every turn, and drifts: ask about hotel rooms, say "a
# cheap option", and it can come back with books. The rule-based pipeline
# never had this problem because it explicitly inherited the previous product
# keyword (chat/views.py::_inherit_product_from_history). This is the same
# idea for the tool-calling path — the subject is recorded on the session and
# fed back as an authoritative instruction, not left to inference.

def _subject_from_query(query: str) -> str:
    """Reduce a search query to the product subject it names.

    Drops refinement words so "cheap hotel room in Kigali" is remembered as
    "hotel room in kigali" — the thing being shopped for, not how it was
    being narrowed this turn.
    """
    import re

    tokens = [
        t for t in re.findall(r"[\w']+", (query or '').lower())
        if t not in _REFINEMENT_WORDS and not t.isdigit() and len(t) > 1
    ]
    return ' '.join(tokens).strip()


def remembered_subject(session) -> str:
    """What the shopper is currently shopping for, per the session."""
    if session is None:
        return ''
    prefs = session.preferences if isinstance(session.preferences, dict) else {}
    return (prefs.get('subject') or '').strip()


def record_subject(session, tool_calls) -> str:
    """Persist the subject of this turn's searches onto the session.

    Only search-shaped tools carry a subject; a bare `compare_products` or
    `list_categories` call refines what we already knew, so an existing
    subject survives rather than being wiped.
    """
    if session is None:
        return ''

    subject = ''
    for call in tool_calls or []:
        if call.get('tool') not in ('search_products', 'get_recommendations', 'find_shops'):
            continue
        candidate = _subject_from_query((call.get('arguments') or {}).get('query') or '')
        if candidate:
            subject = candidate
            break

    if not subject:
        return remembered_subject(session)

    prefs = dict(session.preferences) if isinstance(session.preferences, dict) else {}
    if prefs.get('subject') == subject:
        return subject
    prefs['subject'] = subject
    session.preferences = prefs
    try:
        session.save(update_fields=['preferences'])
    except Exception as exc:  # never fail a reply over memory bookkeeping
        logger.warning('Could not persist chat subject: %s', exc)
    return subject


def _subject_note(subject: str) -> str:
    """The instruction that keeps a follow-up on topic."""
    return (
        f'CONVERSATION CONTEXT: the shopper is currently looking for "{subject}". '
        'Unless this message clearly names something different, it refines that '
        f'same search — keep searching for "{subject}" and adjust only the '
        'filters (price, location, category). Do not switch to a different kind '
        'of product.'
    )


@dataclass
class AgentTurn:
    """One completed turn. Fields after `shops` are operator-facing only."""

    text: str
    products: list = field(default_factory=list)
    shops: list = field(default_factory=list)
    tool_calls: list = field(default_factory=list)   # [{tool, arguments, found, error}]
    rounds: int = 0
    # What the shopper is shopping for, carried into the next turn so a
    # follow-up like "a cheaper option" stays on topic.
    subject: str = ''
    credential: Any = None
    attempts: int = 0
    latency_ms: int = 0


# ─── Result harvesting ─────────────────────────────────────────────────── #

def _dedupe_by_id(items: list) -> list:
    """Preserve order, drop repeats — the model often re-fetches the same item."""
    seen, out = set(), []
    for item in items:
        if not isinstance(item, dict):
            continue
        key = item.get('id')
        if key is None or key in seen:
            if key is None:
                out.append(item)
            continue
        seen.add(key)
        out.append(item)
    return out


def _harvest(result: dict, products: list, shops: list) -> None:
    """Pull renderable cards out of one tool result.

    The frontend renders `products` and `shops` as cards, so anything a tool
    returned in those shapes is collected regardless of which tool produced it.
    """
    if not isinstance(result, dict):
        return

    products.extend(p for p in (result.get('products') or []) if isinstance(p, dict))
    shops.extend(s for s in (result.get('shops') or []) if isinstance(s, dict))

    single_product = result.get('product')
    if isinstance(single_product, dict):
        products.append(single_product)

    vendor = result.get('vendor')
    if isinstance(vendor, dict):
        # A vendor lookup nests its listings; surface them as product cards too.
        nested = vendor.get('products')
        if isinstance(nested, list):
            products.extend(p for p in nested if isinstance(p, dict))
        shops.append({k: v for k, v in vendor.items() if k != 'products'})


def _summarise(result: dict) -> str:
    """Compact string form of a tool result for the model's context.

    Product/shop lists are trimmed to the fields that support reasoning —
    sending full card payloads (200-char descriptions, image URLs) wastes the
    token budget the free tiers are stingy with.
    """
    if not isinstance(result, dict):
        return json.dumps({'message': str(result)})[:MAX_TOOL_RESULT_CHARS]

    trimmed: dict[str, Any] = {}
    for key in ('found', 'message', 'error'):
        if key in result:
            trimmed[key] = result[key]

    def slim_product(p: dict) -> dict:
        # Deliberately excludes image/url: the frontend renders those as cards,
        # and putting links in the model's context invites it to paste raw URLs
        # into prose. `availability` IS included — the model needs it so it
        # doesn't recommend something that's sold out.
        keep = ('id', 'name', 'price', 'price_formatted', 'stock', 'availability',
                'category', 'shop_name', 'vendor_id', 'is_verified', 'vendor_tier',
                'comparison_label', 'short_description')
        return {k: p[k] for k in keep if p.get(k) is not None}

    def slim_shop(s: dict) -> dict:
        keep = ('id', 'shop_name', 'handle', 'category', 'district', 'address',
                'is_verified', 'vendor_tier', 'url', 'product_count')
        return {k: s[k] for k in keep if s.get(k) is not None}

    if isinstance(result.get('products'), list):
        # The card payload can be large (a browsable shelf); the model only
        # needs enough to reason and recommend. Trimming here keeps token
        # cost flat as the visible result count grows.
        listed = [p for p in result['products'] if isinstance(p, dict)]
        trimmed['products'] = [slim_product(p) for p in listed[:MAX_PRODUCTS_IN_CONTEXT]]
        if len(listed) > MAX_PRODUCTS_IN_CONTEXT:
            trimmed['note'] = (
                f'{len(listed)} products matched; the {MAX_PRODUCTS_IN_CONTEXT} '
                'most relevant are listed here and the shopper can see them all '
                'as cards. Do not claim only these exist.'
            )
    if isinstance(result.get('shops'), list):
        trimmed['shops'] = [slim_shop(s) for s in result['shops'] if isinstance(s, dict)]
    if isinstance(result.get('product'), dict):
        product = slim_product(result['product'])
        full = result['product'].get('description_full')
        if full:
            product['description_full'] = str(full)[:600]
        trimmed['product'] = product
    if isinstance(result.get('vendor'), dict):
        vendor = slim_shop(result['vendor'])
        listings = result['vendor'].get('products')
        if isinstance(listings, list):
            vendor['products'] = [slim_product(p) for p in listings if isinstance(p, dict)]
        trimmed['vendor'] = vendor
    if 'categories' in result:
        trimmed['categories'] = result['categories']
    if 'info' in result:
        trimmed['info'] = result['info']

    return json.dumps(trimmed, ensure_ascii=False)[:MAX_TOOL_RESULT_CHARS]


# ─── Message assembly ──────────────────────────────────────────────────── #

def _history_messages(history) -> list[dict]:
    """Normalise ChatMessage rows into OpenAI chat messages."""
    messages = []
    for turn in list(history or [])[-MAX_HISTORY_TURNS:]:
        if isinstance(turn, dict):
            role, content = turn.get('role'), turn.get('content')
        else:
            role, content = getattr(turn, 'role', None), getattr(turn, 'content', None)
        if role in ('user', 'assistant') and content:
            messages.append({'role': role, 'content': str(content)[:1500]})
    return messages


def _parse_tool_call(tool_call) -> tuple[str, dict, str]:
    """(name, arguments, call_id) from a provider tool_call object.

    Malformed JSON arguments are common on smaller models — treat them as an
    empty argument set rather than failing the turn.
    """
    function = getattr(tool_call, 'function', None)
    name = getattr(function, 'name', '') or ''
    call_id = getattr(tool_call, 'id', '') or name

    raw = getattr(function, 'arguments', '') or '{}'
    if isinstance(raw, dict):
        return name, raw, call_id
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        logger.warning('Tool %s produced unparseable arguments: %r', name, raw)
        parsed = {}
    return name, (parsed if isinstance(parsed, dict) else {}), call_id


def _assistant_message(result) -> dict:
    """Rebuild the model's tool-call turn for the next request.

    Providers need the assistant's tool_calls echoed back verbatim alongside
    the tool results, or the follow-up request is rejected as malformed.
    """
    return {
        'role': 'assistant',
        'content': result.text or None,
        'tool_calls': [
            {
                'id': getattr(tc, 'id', '') or f'call_{i}',
                'type': 'function',
                'function': {
                    'name': getattr(getattr(tc, 'function', None), 'name', ''),
                    'arguments': getattr(getattr(tc, 'function', None), 'arguments', '') or '{}',
                },
            }
            for i, tc in enumerate(result.tool_calls)
        ],
    }


# ─── Entry point ───────────────────────────────────────────────────────── #

def run_turn(
    user_message: str,
    *,
    session=None,
    language: str = 'en',
    history=None,
    on_event=None,
) -> AgentTurn:
    """Answer one shopper message using MCP tools and the credential pool.

    `on_event(kind, payload)` is an optional observer used by the trace command
    ('tools', 'llm', 'tool_call', 'final').

    Raises
    ------
    AgentUnavailable
        No MCP tools, or the whole credential pool is busy. Caller must fall back.
    """
    tool_specs = mcp_client.get_tool_specs()
    if not tool_specs:
        raise AgentUnavailable('No MCP tools available.')
    if on_event:
        on_event('tools', [s['function']['name'] for s in tool_specs])

    lang_hint = (
        'Reply in Kinyarwanda.' if language == 'rw'
        else 'Reply in English.' if language == 'en' else ''
    )
    # Pin the running subject so a refinement ("a cheap option") narrows the
    # current search instead of starting an unrelated one.
    #
    # This goes in the leading system prompt, NOT as a system message after the
    # history. Several providers reject a system turn once the conversation has
    # started — Mistral answers 400 "Unexpected role 'system' after role
    # 'assistant'" — which would silently knock those models out of the pool.
    subject = remembered_subject(session)
    system_prompt = TOOL_SYSTEM_PROMPT
    if subject:
        system_prompt = f'{TOOL_SYSTEM_PROMPT}\n\n{_subject_note(subject)}'
        if on_event:
            on_event('subject', subject)

    messages: list[dict] = [{'role': 'system', 'content': system_prompt}]
    messages.extend(_history_messages(history))
    messages.append({
        'role': 'user',
        'content': f'{user_message}\n\n{lang_hint}'.strip(),
    })

    products: list = []
    shops: list = []
    executed: list = []
    total_latency = 0
    credential = None
    attempts = 0

    max_rounds = max(1, int(getattr(settings, 'ASSISTANT_MAX_TOOL_ROUNDS', 4)))

    for round_index in range(1, max_rounds + 1):
        # The final round drops the tools so the model has to produce prose
        # instead of looping forever on lookups.
        is_final_round = round_index == max_rounds
        try:
            result = router.run_completion(
                messages,
                tools=None if is_final_round else tool_specs,
                chat_session=session,
                # Stay on whichever credential answered the previous round.
                # Round-robin spreads load across turns; within one turn it
                # would send round 2 to the back of the queue and re-try every
                # slower credential before the one we know is working.
                prefer=credential,
            )
        except AllCredentialsBusy:
            if products or shops:
                # We already have data but can't get prose. Better to hand the
                # cards to the caller than to throw the lookups away.
                logger.warning(
                    'Pool went busy mid-turn after %d round(s) — returning '
                    'retrieved data without a generated summary.', round_index - 1,
                )
                return AgentTurn(
                    text='', products=_dedupe_by_id(products), shops=_dedupe_by_id(shops),
                    tool_calls=executed, rounds=round_index - 1,
                    credential=credential, attempts=attempts, latency_ms=total_latency,
                    subject=record_subject(session, executed),
                )
            raise

        credential = result.credential
        attempts += result.attempt
        total_latency += result.latency_ms
        if on_event:
            on_event('llm', result)

        if not result.tool_calls:
            if on_event:
                on_event('final', result.text)
            return AgentTurn(
                text=result.text,
                products=_dedupe_by_id(products),
                shops=_dedupe_by_id(shops),
                tool_calls=executed,
                rounds=round_index,
                credential=credential,
                attempts=attempts,
                latency_ms=total_latency,
                subject=record_subject(session, executed),
            )

        parsed = [_parse_tool_call(tc) for tc in result.tool_calls]
        logger.info(
            'Tool round %d/%d: %s', round_index, max_rounds,
            ', '.join(f'{name}({json.dumps(args, ensure_ascii=False)})' for name, args, _ in parsed),
        )

        outcomes = mcp_client.call_tools([(name, args) for name, args, _ in parsed])

        messages.append(_assistant_message(result))
        for (name, args, call_id), outcome in zip(parsed, outcomes):
            _harvest(outcome, products, shops)
            summary = _summarise(outcome)
            executed.append({
                'tool': name,
                'arguments': args,
                'found': outcome.get('found') if isinstance(outcome, dict) else None,
                'error': bool(isinstance(outcome, dict) and outcome.get('error')),
            })
            if on_event:
                on_event('tool_call', (name, args, outcome))
            messages.append({
                'role': 'tool',
                'tool_call_id': call_id,
                'name': name,
                'content': summary,
            })

    # Ran out of rounds. The final round had tools disabled, so this only
    # happens if the model still emitted a tool call — return what we have.
    logger.warning('Tool loop hit the %d-round cap without a final answer.', max_rounds)
    return AgentTurn(
        text='',
        products=_dedupe_by_id(products),
        shops=_dedupe_by_id(shops),
        tool_calls=executed,
        rounds=max_rounds,
        credential=credential,
        attempts=attempts,
        latency_ms=total_latency,
        subject=record_subject(session, executed),
    )
