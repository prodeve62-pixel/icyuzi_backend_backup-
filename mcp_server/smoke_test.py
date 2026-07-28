"""
Direct smoke test for every MCP tool against real marketplace data.

Exercises each tool through an in-memory MCP client — the same path a real
client takes, minus the network hop — and includes deliberate empty-result and
bad-ID cases to prove the tools degrade into readable messages instead of
raising.

    DJANGO_API_BASE_URL=http://localhost:8000/api \
    DJANGO_API_TOKEN=<INTERNAL_API_TOKEN> \
    python smoke_test.py

Exit code is 0 when every tool returned a well-formed result, 1 otherwise.
A tool that reports the backend is unreachable counts as a FAILURE here (the
point is to test against real data), while a tool that correctly reports
"no results" counts as a PASS.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

from fastmcp import Client

import server

GREEN, RED, YELLOW, DIM, RESET = '\033[92m', '\033[91m', '\033[93m', '\033[2m', '\033[0m'
if not sys.stdout.isatty() or os.getenv('NO_COLOR'):
    GREEN = RED = YELLOW = DIM = RESET = ''


def _unwrap(result) -> dict:
    """Pull the dict payload out of an MCP CallToolResult."""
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


class Runner:
    def __init__(self, client):
        self.client = client
        self.passed = 0
        self.failed = 0
        self.discovered = {}

    async def check(self, label, tool, args, *, expect_empty=False):
        print(f'\n{DIM}── {label}{RESET}')
        print(f'   {tool}({json.dumps(args, ensure_ascii=False)})')
        try:
            payload = _unwrap(await self.client.call_tool(tool, args))
        except Exception as exc:
            self.failed += 1
            print(f'   {RED}FAIL{RESET} raised {type(exc).__name__}: {exc}')
            return {}

        message = payload.get('message', '')
        found = payload.get('found')

        if payload.get('error'):
            # Backend unreachable — a graceful message, but not real data.
            self.failed += 1
            print(f'   {RED}FAIL{RESET} backend unreachable: {message}')
            return payload

        if not message:
            self.failed += 1
            print(f'   {RED}FAIL{RESET} no message field in result')
            return payload

        empty = not found
        if expect_empty and not empty:
            self.failed += 1
            print(f'   {RED}FAIL{RESET} expected an empty result, got found={found}')
            return payload

        self.passed += 1
        state = f'{YELLOW}empty (expected){RESET}' if empty and expect_empty else f'found={found}'
        print(f'   {GREEN}PASS{RESET} {state}')
        print(f'   {DIM}{message[:160]}{RESET}')
        return payload


async def main() -> int:
    if not os.environ.get('DJANGO_API_BASE_URL') or not os.environ.get('DJANGO_API_TOKEN'):
        print(f'{RED}DJANGO_API_BASE_URL and DJANGO_API_TOKEN must both be set.{RESET}')
        return 1

    print(f'Icyuzi MCP smoke test → {os.environ["DJANGO_API_BASE_URL"]}')

    async with Client(server.mcp) as client:
        r = Runner(client)

        # ── Discovery: real ids to feed the later tools ──────────────── #
        cats = await r.check('list_categories', 'list_categories', {})
        categories = cats.get('categories') or []

        # Walk categories (and a few common terms) until something returns
        # products — otherwise an alphabetically-first but empty category
        # would silently skip the id-driven tools below, which are exactly the
        # ones worth testing against real rows.
        product_ids: list[int] = []
        category = categories[0] if categories else None
        for term in [*categories, 'phone', 'a', 'e']:
            search = await r.check(
                f'search_products — discovery ({term})', 'search_products',
                {'query': term, 'limit': 5},
            )
            ids = [p['id'] for p in (search.get('products') or []) if p.get('id')]
            if ids:
                product_ids = ids
                if term in categories:
                    category = term
                break

        shops = await r.check('find_shops', 'find_shops', {'query': 'shop'})
        shop_ids = [s['id'] for s in (shops.get('shops') or []) if s.get('id')]

        # ── Budget filter — the brief's example question ─────────────── #
        await r.check(
            'search_products — budget filter', 'search_products',
            {'query': 'phone', 'max_price': 200000, 'limit': 5},
        )

        await r.check(
            'get_recommendations', 'get_recommendations',
            {'category': category, 'max_price': 100000, 'limit': 5},
        )

        await r.check('get_platform_info', 'get_platform_info', {'question': 'how do I pay?'})

        # ── Id-driven tools ─────────────────────────────────────────── #
        if product_ids:
            await r.check(
                'get_product_details', 'get_product_details',
                {'product_id': product_ids[0]},
            )
        else:
            print(f'\n{YELLOW}SKIP get_product_details — no products in the catalogue{RESET}')

        if len(product_ids) >= 2:
            await r.check(
                'compare_products', 'compare_products',
                {'product_ids': product_ids[:2]},
            )
        else:
            print(f'\n{YELLOW}SKIP compare_products — need 2+ products{RESET}')

        if shop_ids:
            await r.check(
                'get_vendor_profile', 'get_vendor_profile', {'vendor_id': shop_ids[0]},
            )
        else:
            print(f'\n{YELLOW}SKIP get_vendor_profile — no visible shops{RESET}')

        # ── Graceful degradation ────────────────────────────────────── #
        print(f'\n{DIM}══ Empty-result and bad-ID handling ══{RESET}')
        await r.check(
            'search_products — no such product', 'search_products',
            {'query': 'zzzqqqxxx-not-a-real-product'}, expect_empty=True,
        )
        await r.check(
            'get_product_details — missing id', 'get_product_details',
            {'product_id': 999999999}, expect_empty=True,
        )
        await r.check(
            'get_vendor_profile — missing id', 'get_vendor_profile',
            {'vendor_id': 999999999}, expect_empty=True,
        )
        await r.check(
            'compare_products — too few ids', 'compare_products',
            {'product_ids': [1]}, expect_empty=True,
        )

        total = r.passed + r.failed
        colour = GREEN if r.failed == 0 else RED
        print(f'\n{colour}{r.passed}/{total} checks passed{RESET}')
        return 0 if r.failed == 0 else 1


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
