"""
Rate-limit-aware router over the credential pool.

One job: given a chat request, keep trying credentials until one answers.

    result = router.run_completion(messages, tools=tools)
    result.text, result.tool_calls, result.credential

Design notes
------------
*Reactive, not predictive.* We do not model a requests-per-minute budget. The
free tiers we run on publish no guaranteed number, community figures vary by
model and account, and providers change them without notice. So a credential is
only ever taken out of rotation because it actually returned 429. That can't go
stale.

*Model rotation is the first line of defence.* Different models under one
account normally get independent rate buckets, so cycling 3–4 models on a single
key already multiplies throughput. Extra keys are a second layer on top, not the
mechanism.

*No read-modify-write.* Every state change is a queryset `.update()` with `F()`
expressions, so the gunicorn workers can't clobber each other's counters. That's
also why this needs no Redis: the pool is small, the writes are atomic, and the
project already runs a DatabaseCache on the same MySQL.

Nothing in this module's return value identifies the provider or model to an end
user. `AttemptResult.credential` exists for logging and the trace command; the
view must not put it in an HTTP response.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Optional

from django.db.models import F
from django.utils import timezone

from .models import AIProviderCredential, AIRequestLog

logger = logging.getLogger('assistant.router')


# How long a credential sits out after each failure class. Rate limits are
# usually per-minute windows, so 60s is the natural cooldown; transient network
# and 5xx errors deserve a much shorter rest.
RATE_LIMIT_COOLDOWN_SECONDS = 60
TRANSIENT_COOLDOWN_SECONDS = 15
# After this many consecutive non-429 failures a credential is parked for
# longer — it's probably a bad model id rather than a blip.
FAILURE_STREAK_FOR_LONG_COOLDOWN = 3
LONG_COOLDOWN_SECONDS = 600

# Rolling window used only for the operator-facing request_count.
COUNTER_WINDOW_SECONDS = 3600

# Kept tight on purpose: failing over to another model is cheaper than waiting
# out a stalled one. A model that hasn't started responding in 30s is worse for
# the shopper than the next credential in the queue.
DEFAULT_TIMEOUT_SECONDS = 30


class AllCredentialsBusy(Exception):
    """Every credential is cooling down, disabled, or failed this pass.

    The caller is expected to degrade gracefully — never to surface this.
    """


@dataclass
class AttemptResult:
    """Outcome of a successful completion call."""

    text: str
    tool_calls: list = field(default_factory=list)
    raw_message: Any = None
    credential: Optional[AIProviderCredential] = None
    attempt: int = 1
    latency_ms: int = 0
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None


# ─── Error classification ──────────────────────────────────────────────── #

def _status_code(exc: Exception) -> Optional[int]:
    """Best-effort HTTP status from an SDK exception."""
    for attr in ('status_code', 'code', 'http_status'):
        value = getattr(exc, attr, None)
        try:
            return int(value)
        except (TypeError, ValueError):
            continue
    response = getattr(exc, 'response', None)
    try:
        return int(getattr(response, 'status_code', None))
    except (TypeError, ValueError):
        return None


# Internal marker, not an AIRequestLog outcome: the model will never work on
# this key (retired, or not entitled to this account), so retrying is pointless.
PERMANENT_MODEL_FAILURE = 'model_unavailable'


def classify_error(exc: Exception) -> str:
    """Map a provider exception to an AIRequestLog outcome (or the permanent
    model-failure marker).

    Checks the SDK's typed exceptions first, then the HTTP status, then the
    message text — providers behind an OpenAI-compatible shim don't all raise
    the SDK's own classes, and some report a rate limit as a 400 with 'rate
    limit' in the body.
    """
    try:
        import openai
        if isinstance(exc, getattr(openai, 'RateLimitError', ())):
            return AIRequestLog.OUTCOME_RATE_LIMITED
        if isinstance(exc, (getattr(openai, 'AuthenticationError', ()),
                            getattr(openai, 'PermissionDeniedError', ()))):
            return AIRequestLog.OUTCOME_AUTH_ERROR
    except Exception:  # pragma: no cover — SDK absent
        pass

    status = _status_code(exc)
    if status == 429:
        return AIRequestLog.OUTCOME_RATE_LIMITED
    if status in (401, 403):
        return AIRequestLog.OUTCOME_AUTH_ERROR
    # 404 = model id not available to this account; 410 = model retired. Both
    # are permanent for this credential — providers do retire models (we hit a
    # 410 in testing the day after end-of-life), so cooling down and retrying
    # would burn a slot on every request forever.
    if status in (404, 410):
        return PERMANENT_MODEL_FAILURE

    text = str(exc).lower()
    if '429' in text or 'rate limit' in text or 'too many requests' in text or 'quota' in text:
        return AIRequestLog.OUTCOME_RATE_LIMITED
    if 'unauthorized' in text or 'invalid api key' in text or 'invalid_api_key' in text:
        return AIRequestLog.OUTCOME_AUTH_ERROR
    if 'end of life' in text or 'no longer available' in text or 'model not found' in text:
        return PERMANENT_MODEL_FAILURE
    return AIRequestLog.OUTCOME_ERROR


# ─── Credential state transitions (all atomic) ─────────────────────────── #

def _rows(credential: AIProviderCredential):
    return AIProviderCredential.objects.filter(pk=credential.pk)


def mark_rate_limited(credential, seconds: int = RATE_LIMIT_COOLDOWN_SECONDS) -> None:
    """Park a credential after a real 429 and count the hit."""
    until = timezone.now() + timedelta(seconds=seconds)
    _rows(credential).update(
        cooldown_until=until,
        rate_limit_hits=F('rate_limit_hits') + 1,
        last_error='Rate limited (429)',
    )
    credential.cooldown_until = until
    logger.warning(
        'RATE LIMITED %s — cooling down %ss. Sustained hits here mean the pool '
        'needs another model or key.', credential.label, seconds,
    )


def mark_auth_error(credential, message: str) -> None:
    """A bad key can't fix itself — take it out of rotation entirely."""
    _rows(credential).update(is_active=False, last_error=message[:500])
    credential.is_active = False
    logger.error(
        'AUTH ERROR %s — credential DEACTIVATED. Fix or replace the key in admin: %s',
        credential.label, message[:200],
    )


def mark_model_unavailable(credential, message: str) -> None:
    """The model id is retired or not entitled to this key — deactivate it.

    Kept (not deleted) so the row stays visible in admin with its `last_error`
    explaining why. Re-enable after fixing the model name.
    """
    _rows(credential).update(is_active=False, last_error=message[:500])
    credential.is_active = False
    logger.error(
        'MODEL UNAVAILABLE %s — credential DEACTIVATED (retired or not entitled '
        'to this key). Fix the model name in admin: %s',
        credential.label, message[:200],
    )


def mark_transient_error(credential, message: str) -> None:
    """Timeout / 5xx / anything else: short rest, longer if it keeps happening."""
    streak = (credential.consecutive_failures or 0) + 1
    seconds = (
        LONG_COOLDOWN_SECONDS if streak >= FAILURE_STREAK_FOR_LONG_COOLDOWN
        else TRANSIENT_COOLDOWN_SECONDS
    )
    until = timezone.now() + timedelta(seconds=seconds)
    _rows(credential).update(
        cooldown_until=until,
        consecutive_failures=F('consecutive_failures') + 1,
        last_error=message[:500],
    )
    credential.cooldown_until = until
    logger.warning(
        'ERROR %s (failure #%s) — cooling down %ss: %s',
        credential.label, streak, seconds, message[:200],
    )


def mark_success(credential) -> None:
    """Clear the failure streak and advance the rolling request counter."""
    now = timezone.now()
    window_start = credential.window_started_at
    window_expired = (
        window_start is None
        or (now - window_start).total_seconds() > COUNTER_WINDOW_SECONDS
    )
    updates = {
        'last_used_at': now,
        'consecutive_failures': 0,
        'cooldown_until': None,
        'last_error': '',
    }
    if window_expired:
        updates['window_started_at'] = now
        updates['request_count'] = 1
    else:
        updates['request_count'] = F('request_count') + 1
    _rows(credential).update(**updates)
    credential.last_used_at = now


# ─── Client construction ───────────────────────────────────────────────── #

def build_client(credential: AIProviderCredential, *, timeout: float = DEFAULT_TIMEOUT_SECONDS):
    """OpenAI SDK client pointed at this credential's provider.

    Every provider in the pool exposes an OpenAI-compatible Chat Completions
    endpoint (Gemini via its compatibility shim), so one client covers them all
    and tool calling works identically across the pool. A fresh client per call
    keeps this thread-safe with no shared mutable state.
    """
    from openai import OpenAI

    return OpenAI(
        api_key=credential.api_key,
        base_url=credential.resolved_base_url(),
        timeout=timeout,
        max_retries=0,  # failing over to the next credential beats retrying a limited one
    )


def _extract(completion) -> tuple[str, list, Any, Optional[int], Optional[int]]:
    """Pull text, tool calls and token counts out of a completion response."""
    message = completion.choices[0].message
    text = (getattr(message, 'content', None) or '').strip()
    tool_calls = list(getattr(message, 'tool_calls', None) or [])

    prompt_tokens = completion_tokens = None
    usage = getattr(completion, 'usage', None)
    if usage is not None:
        prompt_tokens = getattr(usage, 'prompt_tokens', None)
        completion_tokens = getattr(usage, 'completion_tokens', None)

    return text, tool_calls, message, prompt_tokens, completion_tokens


# ─── Public entry point ────────────────────────────────────────────────── #

def get_candidates(
    *, require_tools: bool = False, prefer: Optional[AIProviderCredential] = None,
) -> list[AIProviderCredential]:
    """Credentials available right now, in the order they should be tried.

    `prefer` moves one credential to the front. Used to pin a multi-round
    conversation to the credential that already answered its first round:
    round-robin is right for spreading load across independent rate buckets,
    but *within* one turn it would send round 2 back to the end of the queue
    and re-try every slow or broken model before returning to the one just
    known to work.
    """
    candidates = list(
        AIProviderCredential.objects
        .usable(require_tools=require_tools)
        .in_try_order()
    )
    if prefer is not None:
        pinned = [c for c in candidates if c.pk == prefer.pk]
        if pinned:
            candidates = pinned + [c for c in candidates if c.pk != prefer.pk]
    return candidates


def pool_status() -> dict:
    """Snapshot for health checks and the trace command. Operator-facing only."""
    qs = AIProviderCredential.objects.all()
    return {
        'total': qs.count(),
        'active': qs.filter(is_active=True).count(),
        'available_now': len(get_candidates()),
        'tool_capable_now': len(get_candidates(require_tools=True)),
    }


def run_completion(
    messages: list,
    *,
    tools: Optional[list] = None,
    temperature: float = 0.4,
    max_tokens: int = 900,
    chat_session=None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    on_attempt=None,
    prefer=None,
) -> AttemptResult:
    """Run one chat completion, failing over across the pool.

    Tries each available credential in priority/round-robin order. A 429 parks
    that credential and moves to the next; an auth error deactivates it; any
    other error gives it a short rest. Every attempt writes an AIRequestLog row,
    so the failover path is visible after the fact.

    `prefer` pins a credential to the front of the queue — pass the one that
    served the previous round of the same conversation turn.

    `on_attempt(credential, attempt, outcome, error)` is an optional hook used
    by the trace command to narrate attempts live.

    Raises
    ------
    AllCredentialsBusy
        Nothing in the pool answered. Callers must degrade, never propagate.
    """
    require_tools = bool(tools)
    candidates = get_candidates(require_tools=require_tools, prefer=prefer)

    if not candidates:
        # Distinguish "pool is empty" (a setup problem) from "everything is
        # cooling down" (a capacity problem) — they need different fixes.
        if not AIProviderCredential.objects.filter(is_active=True).exists():
            logger.error(
                'Credential pool is EMPTY or fully disabled. Add a credential in admin, '
                'or run `manage.py seed_ai_credentials`.'
            )
        else:
            logger.warning('All credentials are cooling down — assistant is busy.')
        raise AllCredentialsBusy('No credential is available right now.')

    last_error: Optional[Exception] = None

    for attempt, credential in enumerate(candidates, start=1):
        started = time.monotonic()
        request_kwargs = {
            'model': credential.model_name,
            'messages': messages,
            'temperature': temperature,
            'max_tokens': max_tokens,
        }
        if tools:
            request_kwargs['tools'] = tools
            request_kwargs['tool_choice'] = 'auto'

        try:
            client = build_client(credential, timeout=timeout)
            completion = client.chat.completions.create(**request_kwargs)
            text, tool_calls, raw_message, p_tokens, c_tokens = _extract(completion)
        except Exception as exc:
            latency_ms = int((time.monotonic() - started) * 1000)
            outcome = classify_error(exc)
            last_error = exc

            if outcome == AIRequestLog.OUTCOME_RATE_LIMITED:
                mark_rate_limited(credential)
            elif outcome == AIRequestLog.OUTCOME_AUTH_ERROR:
                mark_auth_error(credential, str(exc))
            elif outcome == PERMANENT_MODEL_FAILURE:
                mark_model_unavailable(credential, str(exc))
                # Not a distinct log outcome — it's still an error, just a
                # terminal one for this credential.
                outcome = AIRequestLog.OUTCOME_ERROR
            else:
                mark_transient_error(credential, str(exc))

            _log_attempt(
                credential, chat_session, attempt, outcome, latency_ms,
                error_message=str(exc)[:1000],
            )
            if on_attempt:
                on_attempt(credential, attempt, outcome, exc)
            continue  # ← the failover

        latency_ms = int((time.monotonic() - started) * 1000)

        # A completion with neither text nor tool calls is useless; treat it
        # like a transient failure so the next credential gets a turn rather
        # than the user getting an empty bubble.
        if not text and not tool_calls:
            mark_transient_error(credential, 'Empty response from provider')
            _log_attempt(
                credential, chat_session, attempt, AIRequestLog.OUTCOME_ERROR,
                latency_ms, error_message='Empty response',
            )
            if on_attempt:
                on_attempt(credential, attempt, AIRequestLog.OUTCOME_ERROR, None)
            last_error = RuntimeError('Empty response from provider')
            continue

        mark_success(credential)
        tool_names = [
            getattr(getattr(tc, 'function', None), 'name', '?') for tc in tool_calls
        ]
        _log_attempt(
            credential, chat_session, attempt, AIRequestLog.OUTCOME_OK, latency_ms,
            tool_calls=tool_names, prompt_tokens=p_tokens, completion_tokens=c_tokens,
        )
        logger.info(
            'SERVED by %s in %sms (attempt %s/%s)%s',
            credential.label, latency_ms, attempt, len(candidates),
            f' → tools: {", ".join(tool_names)}' if tool_names else '',
        )
        if on_attempt:
            on_attempt(credential, attempt, AIRequestLog.OUTCOME_OK, None)

        return AttemptResult(
            text=text,
            tool_calls=tool_calls,
            raw_message=raw_message,
            credential=credential,
            attempt=attempt,
            latency_ms=latency_ms,
            prompt_tokens=p_tokens,
            completion_tokens=c_tokens,
        )

    logger.warning(
        'Exhausted all %s credential(s) without a reply. Last error: %s',
        len(candidates), last_error,
    )
    raise AllCredentialsBusy(
        f'All {len(candidates)} credential(s) failed. Last error: {last_error}'
    )


def _log_attempt(
    credential, chat_session, attempt, outcome, latency_ms,
    *, tool_calls=None, prompt_tokens=None, completion_tokens=None, error_message='',
):
    """Persist one attempt. Never let logging break a request."""
    try:
        AIRequestLog.objects.create(
            credential=credential,
            chat_session=chat_session,
            attempt=attempt,
            outcome=outcome,
            latency_ms=latency_ms,
            tool_calls=tool_calls or [],
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            error_message=error_message,
        )
    except Exception as exc:  # pragma: no cover
        logger.warning('AIRequestLog write failed: %s', exc)
