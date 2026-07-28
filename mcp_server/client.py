"""
HTTP client for the Icyuzi Django backend.

Deliberately the only place this service knows about Django. Every tool in
server.py goes through `call()`, so error handling, timeouts and the shared
secret are defined once.

Design rule: this never raises at the tool boundary. An LLM handles
`{"found": 0, "message": "..."}` gracefully and a stack trace not at all, so
network failures, 404s and empty results all become structured, readable
results.
"""
from __future__ import annotations

import logging
import os

import httpx

logger = logging.getLogger('mcp.client')

# Base URL of the Django API, e.g.
# https://icyuzi-backend-production.up.railway.app/api
DJANGO_API_BASE_URL = os.environ.get('DJANGO_API_BASE_URL', '').strip().rstrip('/')

# Shared secret. Must equal INTERNAL_API_TOKEN on the Django service.
DJANGO_API_TOKEN = os.environ.get('DJANGO_API_TOKEN', '').strip()

REQUEST_TIMEOUT = float(os.environ.get('DJANGO_API_TIMEOUT', '20'))

INTERNAL_PREFIX = '/internal/assistant'


class BackendUnavailable(Exception):
    """The Django API could not be reached or refused the call."""


def _base() -> str:
    if not DJANGO_API_BASE_URL:
        raise BackendUnavailable(
            'DJANGO_API_BASE_URL is not set on the MCP service.'
        )
    return DJANGO_API_BASE_URL


def _headers() -> dict:
    if not DJANGO_API_TOKEN:
        raise BackendUnavailable(
            'DJANGO_API_TOKEN is not set on the MCP service.'
        )
    return {
        'X-Internal-Token': DJANGO_API_TOKEN,
        'Accept': 'application/json',
    }


def call(path: str, *, method: str = 'POST', payload: dict | None = None) -> dict:
    """Call an internal assistant endpoint and return its JSON.

    `path` is relative to /api/internal/assistant/, e.g. 'search-products/'.
    Raises BackendUnavailable — callers convert that into a tool-readable
    message rather than letting it escape.
    """
    url = f'{_base()}{INTERNAL_PREFIX}/{path.lstrip("/")}'
    try:
        with httpx.Client(timeout=REQUEST_TIMEOUT) as client:
            if method.upper() == 'GET':
                response = client.get(url, headers=_headers(), params=payload or {})
            else:
                response = client.post(url, headers=_headers(), json=payload or {})
    except httpx.TimeoutException as exc:
        logger.warning('Timeout calling %s: %s', url, exc)
        raise BackendUnavailable('The marketplace API timed out.') from exc
    except httpx.HTTPError as exc:
        logger.warning('Transport error calling %s: %s', url, exc)
        raise BackendUnavailable('Could not reach the marketplace API.') from exc

    if response.status_code == 403:
        logger.error('Internal token rejected by Django for %s', url)
        raise BackendUnavailable(
            'The marketplace API rejected this service\'s credentials.'
        )
    if response.status_code == 404:
        # A genuinely missing route, not a missing record — the views return
        # 200 with found=false for those.
        raise BackendUnavailable(f'Endpoint not found: {path}')
    if response.status_code >= 500:
        raise BackendUnavailable('The marketplace API returned a server error.')

    try:
        return response.json()
    except ValueError as exc:
        raise BackendUnavailable('The marketplace API returned an invalid response.') from exc


def safe_call(path: str, *, method: str = 'POST', payload: dict | None = None,
              empty_key: str = 'results') -> dict:
    """`call()` with backend failures folded into a tool-readable result.

    This is what tools use: it always returns a dict, never raises, so a model
    mid-tool-loop gets a sentence it can relay to the shopper instead of the
    loop dying.
    """
    try:
        return call(path, method=method, payload=payload)
    except BackendUnavailable as exc:
        return {
            'found': 0,
            empty_key: [],
            'error': True,
            'message': (
                f'The Icyuzi marketplace data is temporarily unreachable ({exc}). '
                'Tell the shopper you cannot look this up right now and suggest '
                'trying again shortly.'
            ),
        }
