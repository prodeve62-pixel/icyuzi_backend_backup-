"""
Synchronous client for the Icyuzi MCP server, for use from Django views.

The MCP SDK is async and Django's request path here is sync, so each call opens
a short-lived session inside `asyncio.run()`. Deliberately *not* run inside a
worker thread: the router writes AIRequestLog rows and credential state through
the ORM, and keeping every DB touch on the request thread avoids leaking
per-thread connections under `CONN_MAX_AGE=600`.

The tool list is cached (`MCP_TOOLS_CACHE_SECONDS`) so a normal turn costs one
extra round trip at most.

Everything here fails soft. If the MCP server is unset, down, or slow, the
caller gets an empty tool list or an error-shaped tool result and degrades to
the rule-based assistant — the chat endpoint never 500s because MCP is having
a bad day.
"""
from __future__ import annotations

import asyncio
import json
import logging

from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger('assistant.mcp')

MCP_TOOLS_CACHE_KEY = 'assistant:mcp:tool_specs:v1'
MCP_TOOLS_CACHE_SECONDS = 300
MCP_CALL_TIMEOUT = 25


class MCPUnavailable(Exception):
    """The MCP server is not configured or could not be reached."""


def is_configured() -> bool:
    return bool((getattr(settings, 'MCP_SERVER_URL', '') or '').strip())


def _endpoint() -> str:
    """Full URL of the MCP endpoint.

    FastMCP's Streamable HTTP transport mounts at `/mcp/`; accept either form
    in the env var so `MCP_SERVER_URL` can be the bare service URL.
    """
    base = (getattr(settings, 'MCP_SERVER_URL', '') or '').strip().rstrip('/')
    if not base:
        raise MCPUnavailable('MCP_SERVER_URL is not set.')
    if base.endswith('/mcp'):
        return base + '/'
    return base + '/mcp/'


def _run(coro):
    """Run a coroutine from sync Django code."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    # Already inside an event loop (ASGI). Use a dedicated loop in a thread so
    # we never try to nest asyncio.run().
    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


# ─── Tool discovery ────────────────────────────────────────────────────── #

def _to_openai_spec(tool) -> dict:
    """Convert an MCP tool definition into an OpenAI tool schema."""
    schema = getattr(tool, 'inputSchema', None) or {'type': 'object', 'properties': {}}
    if 'type' not in schema:
        schema = {**schema, 'type': 'object'}
    schema.setdefault('properties', {})
    return {
        'type': 'function',
        'function': {
            'name': tool.name,
            'description': (getattr(tool, 'description', '') or '').strip(),
            'parameters': schema,
        },
    }


async def _alist_tools() -> list[dict]:
    from fastmcp import Client

    async with Client(_endpoint(), timeout=MCP_CALL_TIMEOUT) as client:
        return [_to_openai_spec(t) for t in await client.list_tools()]


def get_tool_specs(*, use_cache: bool = True) -> list[dict]:
    """OpenAI-format tool schemas for every MCP tool.

    Returns `[]` when MCP is unavailable — the caller treats that as "no tool
    calling this turn" and falls back.
    """
    if not is_configured():
        return []

    if use_cache:
        cached = cache.get(MCP_TOOLS_CACHE_KEY)
        if cached is not None:
            return cached

    try:
        specs = _run(_alist_tools())
    except Exception as exc:
        logger.warning('Could not fetch MCP tool list: %s', exc)
        return []

    logger.info('MCP exposes %d tool(s): %s',
                len(specs), ', '.join(s['function']['name'] for s in specs))
    if use_cache:
        cache.set(MCP_TOOLS_CACHE_KEY, specs, MCP_TOOLS_CACHE_SECONDS)
    return specs


# ─── Tool execution ────────────────────────────────────────────────────── #

# ─── Argument coercion ─────────────────────────────────────────────────── #

def _coerce_value(value, spec: dict):
    """Best-effort coercion of one argument to the type its schema declares.

    Models routinely emit `"200000"` for an integer or `"[5, 4]"` for an array —
    strictly wrong, and enough for the MCP server's validation to reject the
    call. Since we have the tool schema, fixing it here is cheaper than burning
    another round trip on the model to correct itself.
    """
    # Optional parameters arrive as {'anyOf': [{'type': 'integer'}, {'type': 'null'}]}.
    types = []
    if 'type' in spec:
        types = [spec['type']]
    elif 'anyOf' in spec:
        types = [opt.get('type') for opt in spec['anyOf'] if isinstance(opt, dict)]
    types = [t for t in types if t and t != 'null']
    if not types or value is None:
        return value

    if 'array' in types and isinstance(value, str):
        text = value.strip()
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                value, types = parsed, ['array']
            else:
                value, types = [parsed], ['array']
        except ValueError:
            value = [part.strip() for part in text.strip('[]').split(',') if part.strip()]
            types = ['array']

    if 'array' in types and isinstance(value, list):
        item_spec = spec.get('items') if isinstance(spec.get('items'), dict) else None
        if item_spec:
            return [_coerce_value(v, item_spec) for v in value]
        return value

    if isinstance(value, str):
        text = value.strip()
        if 'integer' in types:
            try:
                return int(float(text))
            except ValueError:
                return value
        if 'number' in types:
            try:
                return float(text)
            except ValueError:
                return value
        if 'boolean' in types:
            if text.lower() in ('true', 'yes', '1'):
                return True
            if text.lower() in ('false', 'no', '0'):
                return False
    return value


def _coerce_arguments(tool_name: str, arguments: dict, specs: list[dict]) -> dict:
    """Coerce a tool call's arguments against that tool's declared schema.

    Also drops arguments the tool doesn't declare. MCP validates strictly, so
    one invented keyword fails the entire call — a model adding a plausible
    `sort_by` would lose the whole search rather than just that preference.
    Dropping it costs nothing and keeps the lookup.
    """
    schema = next(
        (s['function'].get('parameters') or {} for s in specs
         if s['function']['name'] == tool_name),
        None,
    )
    if not schema:
        return arguments
    properties = schema.get('properties') or {}
    if not properties:
        return arguments

    cleaned, dropped = {}, []
    for key, value in (arguments or {}).items():
        if key in properties:
            cleaned[key] = _coerce_value(value, properties[key])
        else:
            dropped.append(key)
    if dropped:
        logger.info('Dropped unsupported argument(s) %s from %s', dropped, tool_name)
    return cleaned


def _unwrap(result) -> dict:
    """Extract the dict payload from an MCP CallToolResult."""
    data = getattr(result, 'data', None)
    if isinstance(data, dict):
        return data
    structured = getattr(result, 'structured_content', None)
    if isinstance(structured, dict):
        return structured
    for block in getattr(result, 'content', None) or []:
        text = getattr(block, 'text', None)
        if text:
            try:
                return json.loads(text)
            except ValueError:
                return {'message': text}
    return {}


async def _acall_many(calls: list[tuple[str, dict]]) -> list[dict]:
    """Execute several tool calls over one MCP session, in order."""
    from fastmcp import Client

    results: list[dict] = []
    async with Client(_endpoint(), timeout=MCP_CALL_TIMEOUT) as client:
        for name, arguments in calls:
            try:
                results.append(_unwrap(await client.call_tool(name, arguments)))
            except Exception as exc:
                logger.warning('MCP tool %s failed: %s', name, exc)
                results.append({
                    'found': 0,
                    'error': True,
                    'message': (
                        f'The {name} lookup failed. Tell the shopper you could not '
                        'check that right now.'
                    ),
                })
    return results


def call_tools(calls: list[tuple[str, dict]]) -> list[dict]:
    """Run a batch of tool calls, returning one result dict per call.

    Always returns exactly `len(calls)` results — a transport failure yields
    error-shaped results rather than raising, so the model's tool-result
    messages always line up with its tool-call ids.
    """
    if not calls:
        return []
    if not is_configured():
        return [{'found': 0, 'error': True,
                 'message': 'Marketplace lookup is unavailable.'} for _ in calls]

    specs = get_tool_specs()
    calls = [(name, _coerce_arguments(name, args, specs)) for name, args in calls]

    try:
        return _run(_acall_many(calls))
    except Exception as exc:
        logger.warning('MCP session failed for %d call(s): %s', len(calls), exc)
        return [{
            'found': 0,
            'error': True,
            'message': (
                'The marketplace data service is temporarily unreachable. Tell the '
                'shopper you cannot look this up right now.'
            ),
        } for _ in calls]


def ping() -> bool:
    """True when the MCP server answers a tool-list request. Used by the trace
    command and health reporting."""
    return bool(get_tool_specs(use_cache=False))
