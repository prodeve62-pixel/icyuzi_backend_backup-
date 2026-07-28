"""
Run one assistant turn and print a full trace.

This is the operator's window into a request: which credential served it, every
failover, every tool the model called with its arguments and result counts, and
the final answer. None of this is ever visible to a shopper — it exists so you
can see the rotation working and know when the pool needs another key.

    python manage.py assistant_trace "find me a phone under 200,000 RWF"
    python manage.py assistant_trace "compare these two blenders" --language en
    python manage.py assistant_trace "pool"        # just show pool state

Options:
    --language en|rw    Force the reply language (default: auto-detect)
    --no-color          Plain output
"""
from __future__ import annotations

import json
import sys
import time

from django.core.management.base import BaseCommand

from assistant import router
from assistant.models import AIProviderCredential, AIRequestLog


class Style:
    def __init__(self, enabled: bool):
        self.on = enabled

    def _wrap(self, code, text):
        return f'\033[{code}m{text}\033[0m' if self.on else text

    def bold(self, t): return self._wrap('1', t)
    def dim(self, t): return self._wrap('2', t)
    def green(self, t): return self._wrap('92', t)
    def red(self, t): return self._wrap('91', t)
    def yellow(self, t): return self._wrap('93', t)
    def cyan(self, t): return self._wrap('96', t)


class Command(BaseCommand):
    help = 'Run one assistant turn and print which credential and tools handled it.'

    def add_arguments(self, parser):
        parser.add_argument('message', nargs='?', default='',
                            help='The shopper message to send.')
        parser.add_argument('--language', choices=['en', 'rw'], default=None)
        # --no-color is supplied by Django's BaseCommand.

    def handle(self, *args, **options):
        s = Style(sys.stdout.isatty() and not options.get('no_color'))
        message = (options['message'] or '').strip()

        self._print_pool(s)
        if not message or message.lower() == 'pool':
            return

        # Imported here so `assistant_trace pool` still works if chat imports fail.
        from chat import agent, mcp_client
        from chat.preprocess import detect_language

        language = options['language'] or detect_language(message)

        self.stdout.write(s.bold('\n━━ MCP ━━'))
        if not mcp_client.is_configured():
            self.stdout.write(s.yellow(
                '  MCP_SERVER_URL is not set — the assistant will use its '
                'rule-based fallback.'
            ))
        else:
            self.stdout.write(f'  endpoint  {mcp_client._endpoint()}')

        self.stdout.write(s.bold('\n━━ REQUEST ━━'))
        self.stdout.write(f'  message   {message!r}')
        self.stdout.write(f'  language  {language}')

        self.stdout.write(s.bold('\n━━ TRACE ━━'))
        started = time.monotonic()
        events = []

        def on_event(kind, payload):
            events.append(kind)
            if kind == 'tools':
                self.stdout.write(s.dim(f'  tools offered   {", ".join(payload)}'))
            elif kind == 'subject':
                self.stdout.write(
                    f'  {s.cyan("CONTEXT")} carried subject: {s.bold(payload)}'
                )
            elif kind == 'llm':
                cred = payload.credential
                marker = s.green('served') if payload.attempt == 1 else s.yellow(
                    f'served after {payload.attempt - 1} failover(s)'
                )
                self.stdout.write(
                    f'  {s.cyan("LLM")}  {marker} by {s.bold(cred.label)} '
                    f'in {payload.latency_ms}ms'
                )
                if payload.tool_calls:
                    self.stdout.write(s.dim(f'       → requested {len(payload.tool_calls)} tool call(s)'))
            elif kind == 'tool_call':
                name, arguments, result = payload
                found = result.get('found') if isinstance(result, dict) else None
                failed = isinstance(result, dict) and result.get('error')
                status = s.red('ERROR') if failed else s.green(f'found={found}')
                self.stdout.write(
                    f'  {s.cyan("TOOL")} {name}('
                    f'{json.dumps(arguments, ensure_ascii=False)}) → {status}'
                )
                if isinstance(result, dict) and result.get('message'):
                    self.stdout.write(s.dim(f'       {result["message"][:140]}'))
            elif kind == 'final':
                self.stdout.write(s.dim('  final answer produced (no further tools)'))

        try:
            turn = agent.run_turn(
                message, session=None, language=language, history=None, on_event=on_event,
            )
        except agent.AgentUnavailable as exc:
            self.stdout.write(s.yellow(f'\n  Tool-calling path unavailable: {exc}'))
            self.stdout.write(s.dim('  The chat endpoint would fall back to the rule-based pipeline.'))
            self._print_recent_logs(s)
            return
        except router.AllCredentialsBusy as exc:
            self.stdout.write(s.red(f'\n  All credentials busy: {exc}'))
            self.stdout.write(s.dim(
                '  The chat endpoint would return assistant_busy=true with a '
                'friendly message, never a raw error.'
            ))
            self._print_recent_logs(s)
            return

        elapsed = int((time.monotonic() - started) * 1000)

        self.stdout.write(s.bold('\n━━ RESULT ━━'))
        self.stdout.write(f'  rounds      {turn.rounds}')
        self.stdout.write(f'  subject     {turn.subject or "(none recorded)"}')
        self.stdout.write(f'  tool calls  {len(turn.tool_calls)}')
        self.stdout.write(f'  products    {len(turn.products)}')
        self.stdout.write(f'  shops       {len(turn.shops)}')
        self.stdout.write(f'  wall time   {elapsed}ms (LLM {turn.latency_ms}ms)')
        if turn.credential:
            self.stdout.write(
                f'  credential  {s.bold(turn.credential.label)} '
                f'{s.dim("(operator-facing only — never in the API response)")}'
            )

        self.stdout.write(s.bold('\n━━ ANSWER (what the shopper sees) ━━'))
        self.stdout.write('  ' + (turn.text or s.yellow('(empty — endpoint would substitute a busy message)')).replace('\n', '\n  '))

        if turn.products:
            self.stdout.write(s.bold('\n━━ PRODUCT CARDS ━━'))
            for p in turn.products[:8]:
                badge = f' [{p["comparison_label"]}]' if p.get('comparison_label') else ''
                self.stdout.write(
                    f'  #{p.get("id")}  {p.get("name")} — {p.get("price_formatted")} '
                    f'({p.get("shop_name") or "unknown shop"}){badge}'
                )
        if turn.shops:
            self.stdout.write(s.bold('\n━━ SHOP CARDS ━━'))
            for sh in turn.shops[:6]:
                self.stdout.write(
                    f'  #{sh.get("id")}  {sh.get("shop_name")} '
                    f'({sh.get("category") or "general"}, {sh.get("district") or "Rwanda"})'
                )

        self._print_recent_logs(s)

    # ── Helpers ───────────────────────────────────────────────────────── #

    def _print_pool(self, s):
        self.stdout.write(s.bold('━━ CREDENTIAL POOL ━━'))
        status = router.pool_status()
        if not status['total']:
            self.stdout.write(s.red(
                '  Pool is EMPTY. Add credentials in Django admin '
                '(AI Assistant → AI provider credentials) or run '
                '`manage.py seed_ai_credentials`.'
            ))
            return
        self.stdout.write(
            f'  {status["total"]} total · {status["active"]} active · '
            f'{status["available_now"]} available now · '
            f'{status["tool_capable_now"]} tool-capable now'
        )
        for cred in AIProviderCredential.objects.all():
            if not cred.is_active:
                state = s.dim('disabled')
            elif cred.is_cooling_down():
                state = s.red(f'cooling down until {cred.cooldown_until:%H:%M:%S}')
            else:
                state = s.green('ready')
            tools_flag = '' if cred.supports_tools else s.dim(' [no tools]')
            self.stdout.write(
                f'    p{cred.priority:<4} {cred.provider}/{cred.model_name:<38} '
                f'{cred.masked_key:<16} {state}{tools_flag} '
                f'{s.dim(f"reqs={cred.request_count} 429s={cred.rate_limit_hits}")}'
            )

    def _print_recent_logs(self, s):
        logs = list(AIRequestLog.objects.select_related('credential')[:8])
        if not logs:
            return
        self.stdout.write(s.bold('\n━━ RECENT ATTEMPTS (AIRequestLog) ━━'))
        for log in logs:
            colour = s.green if log.outcome == AIRequestLog.OUTCOME_OK else s.red
            cred = log.credential.label if log.credential else '(deleted)'
            tools = f' tools={",".join(log.tool_calls)}' if log.tool_calls else ''
            self.stdout.write(
                f'  {log.created_at:%H:%M:%S}  attempt {log.attempt}  '
                f'{colour(log.outcome):<24} {cred}  {log.latency_ms}ms{tools}'
            )
