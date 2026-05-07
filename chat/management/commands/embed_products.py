"""
Backfill / refresh Gemini embeddings for active products.

Strategy:
  * Pick rows whose `embedding` is NULL OR whose `embedding_updated_at` is
    older than `updated_at` (i.e. name/description has changed).
  * Embed in batches; persist `embedding` + `embedding_updated_at`.
  * Polite to the API: small batches with sleep, abort on consecutive
    failures.

Usage:
    python manage.py embed_products                # backfill missing
    python manage.py embed_products --limit 200    # cap rows per run
    python manage.py embed_products --refresh-all  # re-embed every product
    python manage.py embed_products --dry-run      # preview only

Wire to a daily Railway cron job:
    python manage.py embed_products --limit 500
"""
import os
import time

from django.core.management.base import BaseCommand
from django.db.models import F, Q
from django.utils import timezone

from products.models import Product


SLEEP_BETWEEN_BATCHES = 0.5  # seconds — Gemini free-tier RPM caution
MAX_CONSECUTIVE_FAILS = 5


class Command(BaseCommand):
    help = 'Generate / refresh Gemini text-embedding-004 vectors for active products.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--limit',
            type=int,
            default=None,
            help='Maximum number of products to (re)embed in this run.',
        )
        parser.add_argument(
            '--batch-size',
            type=int,
            default=20,
            help='How many embeddings to request per inner batch.',
        )
        parser.add_argument(
            '--refresh-all',
            action='store_true',
            help='Re-embed every active product, ignoring updated_at.',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='List rows that WOULD be embedded; do not call the API.',
        )

    # -- helpers --------------------------------------------------------- #

    def _gemini_embed_one(self, text):
        try:
            import google.generativeai as genai
            api_key = os.environ.get('GEMINI_API_KEY')
            if not api_key:
                return None
            # Same env-override as chat.search — override via GEMINI_EMBED_MODEL
            # when Google retires the default. Default is the current GA
            # embedding model on v1beta.
            model_name = os.environ.get('GEMINI_EMBED_MODEL', 'models/gemini-embedding-001')
            genai.configure(api_key=api_key)
            resp = genai.embed_content(
                model=model_name,
                content=(text or '')[:2000],
                task_type='retrieval_document',
            )
            emb = resp.get('embedding') if isinstance(resp, dict) else None
            if emb and isinstance(emb, list):
                return [float(x) for x in emb]
        except Exception as exc:
            self.stderr.write(self.style.WARNING(f'embedding error: {exc}'))
        return None

    @staticmethod
    def _doc_text(p):
        # Concatenate the fields most useful for retrieval. Trim to keep
        # token usage predictable.
        bits = [
            p.name_en or '',
            p.name_rw or '',
            (p.description_en or '')[:1000],
            (p.description_rw or '')[:600],
            p.category.name_en if p.category_id else '',
        ]
        return '\n'.join(b for b in bits if b).strip()

    # -- entry point ----------------------------------------------------- #

    def handle(self, *args, **options):
        if not os.environ.get('GEMINI_API_KEY'):
            self.stderr.write(self.style.ERROR(
                'GEMINI_API_KEY is not set — refusing to run.'
            ))
            return

        if options['refresh_all']:
            qs = Product.objects.filter(is_active=True)
        else:
            qs = Product.objects.filter(
                is_active=True,
            ).filter(
                Q(embedding__isnull=True)
                | Q(embedding_updated_at__isnull=True)
                | Q(embedding_updated_at__lt=F('updated_at'))
            )

        if options['limit']:
            qs = qs[:options['limit']]

        total = qs.count()
        self.stdout.write(f'{total} product(s) queued for embedding.')

        if options['dry_run'] or total == 0:
            return

        processed = 0
        succeeded = 0
        consecutive_fails = 0
        batch_size = max(1, options['batch_size'])

        # Iterate via PK chunks to avoid keeping a giant queryset in memory
        # while we mutate the table.
        ids = list(qs.values_list('id', flat=True))

        for start in range(0, len(ids), batch_size):
            chunk_ids = ids[start:start + batch_size]
            chunk = list(Product.objects.filter(id__in=chunk_ids).select_related('category'))
            for p in chunk:
                text = self._doc_text(p)
                if not text:
                    processed += 1
                    continue
                emb = self._gemini_embed_one(text)
                if emb is None:
                    consecutive_fails += 1
                    if consecutive_fails >= MAX_CONSECUTIVE_FAILS:
                        self.stderr.write(self.style.ERROR(
                            'Too many consecutive failures — aborting run.'
                        ))
                        self.stdout.write(
                            f'Processed {processed} / {total}, embedded {succeeded}.'
                        )
                        return
                    continue
                p.embedding = emb
                p.embedding_updated_at = timezone.now()
                p.save(update_fields=['embedding', 'embedding_updated_at'])
                succeeded += 1
                consecutive_fails = 0
                processed += 1

            time.sleep(SLEEP_BETWEEN_BATCHES)

        self.stdout.write(self.style.SUCCESS(
            f'Done — processed {processed}, embedded {succeeded} / {total}.'
        ))
