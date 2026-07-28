"""
Seed the credential pool from environment variables.

Purpose: a fresh deploy shouldn't have a dead assistant while someone logs into
admin. This creates pool rows from whatever keys are already in the environment,
once. Every credential added later goes in through Django admin — no redeploy.

Idempotent: existing rows are left alone (including any priority or is_active
you changed in admin). Nothing is ever overwritten or deleted.

    python manage.py seed_ai_credentials
    python manage.py seed_ai_credentials --dry-run

Environment read:
    NVIDIA_API_KEY   → the NVIDIA models below, priority 10
    GROQ_API_KEY     → priority 50   (existing provider, kept as overflow)
    GEMINI_API_KEY   → priority 60
    DEEPSEEK_API_KEY → priority 70
"""
import os

from django.core.management.base import BaseCommand

from assistant.models import (
    PROVIDER_DEEPSEEK,
    PROVIDER_GEMINI,
    PROVIDER_GROQ,
    PROVIDER_NVIDIA,
    AIProviderCredential,
)

# Several models on ONE NVIDIA key. Different models under the same account
# normally get independent rate buckets, so this alone multiplies throughput —
# the reason model rotation is the first line of defence and extra keys are a
# second layer rather than the mechanism.
#
# Every model here was verified to (a) exist on the free tier and (b) actually
# emit tool calls, in July 2026. NVIDIA retires models — we hit a 410 "end of
# life" on one candidate the day after its EOL date — so treat this list as a
# starting point, not a permanent truth. When a model dies the router
# deactivates that credential automatically and logs why; add a replacement in
# admin, no redeploy needed.
#
# `supports_tools` is a claim about the model. Several NVIDIA-hosted models
# accept a `tools` argument and simply never call one — those are marked False
# so the router keeps them for plain replies but skips them for tool-calling
# turns rather than wasting an attempt.
NVIDIA_MODELS = [
    ('z-ai/glm-5.2', True),
    ('openai/gpt-oss-20b', True),
    ('meta/llama-3.1-70b-instruct', True),
    ('mistralai/mistral-nemotron', True),
    ('stepfun-ai/step-3.7-flash', True),
    ('meta/llama-3.1-8b-instruct', True),
]

# Additional NVIDIA keys, if you have them. Each key gets the full model list,
# so two keys means twice the independent rate buckets. Entirely optional —
# model rotation on one key is the primary mechanism.
EXTRA_NVIDIA_KEY_VARS = ['NVIDIA_API_KEY_2', 'NVIDIA_API_KEY_3']

# Existing providers already wired into services/ai_service.py, kept in the pool
# as lower-priority overflow so their free tiers aren't wasted.
FALLBACK_PROVIDERS = [
    (PROVIDER_GROQ, 'GROQ_API_KEY', 'llama-3.3-70b-versatile', 50, True),
    (PROVIDER_GEMINI, 'GEMINI_API_KEY', 'gemini-2.5-flash-lite', 60, True),
    (PROVIDER_DEEPSEEK, 'DEEPSEEK_API_KEY', 'deepseek-chat', 70, True),
]


class Command(BaseCommand):
    help = 'Create AI credential pool entries from environment variables (idempotent).'

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run', action='store_true',
            help='Show what would be created without writing anything.',
        )

    def handle(self, *args, **options):
        dry_run = options['dry_run']
        planned = []

        # Primary key at priority 10, each extra key one tier lower so the
        # first key's buckets are exhausted before a second key is touched.
        nvidia_keys = []
        for index, var in enumerate(['NVIDIA_API_KEY', *EXTRA_NVIDIA_KEY_VARS]):
            key = (os.environ.get(var) or '').strip()
            if key and key not in [k for k, _ in nvidia_keys]:
                nvidia_keys.append((key, 10 + index))

        if nvidia_keys:
            for key, priority in nvidia_keys:
                for model_name, supports_tools in NVIDIA_MODELS:
                    planned.append((PROVIDER_NVIDIA, model_name, key, priority, supports_tools))
        else:
            self.stdout.write(self.style.WARNING(
                'NVIDIA_API_KEY not set — skipping NVIDIA models. '
                'Add them in admin instead (no redeploy needed).'
            ))

        for provider, env_var, model_name, priority, supports_tools in FALLBACK_PROVIDERS:
            key = (os.environ.get(env_var) or '').strip()
            if key:
                planned.append((provider, model_name, key, priority, supports_tools))

        if not planned:
            self.stdout.write(self.style.ERROR(
                'No provider keys found in the environment. Add credentials via '
                'Django admin → AI Assistant → AI provider credentials.'
            ))
            return

        created = skipped = 0
        for provider, model_name, api_key, priority, supports_tools in planned:
            exists = AIProviderCredential.objects.filter(
                provider=provider, model_name=model_name, api_key=api_key,
            ).exists()
            if exists:
                skipped += 1
                self.stdout.write(f'  = exists  {provider}/{model_name}')
                continue

            if dry_run:
                created += 1
                self.stdout.write(self.style.SUCCESS(f'  + would create  {provider}/{model_name}'))
                continue

            cred = AIProviderCredential.objects.create(
                provider=provider,
                model_name=model_name,
                api_key=api_key,
                priority=priority,
                supports_tools=supports_tools,
            )
            created += 1
            self.stdout.write(self.style.SUCCESS(f'  + created  {cred.label}'))

        verb = 'would create' if dry_run else 'created'
        self.stdout.write(self.style.SUCCESS(
            f'\nDone — {verb} {created}, skipped {skipped} existing.'
        ))
