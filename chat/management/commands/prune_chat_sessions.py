"""
Delete ChatSession rows that have been idle longer than --days (default 30).

Usage:
    python manage.py prune_chat_sessions              # 30-day TTL
    python manage.py prune_chat_sessions --days 7     # custom TTL
    python manage.py prune_chat_sessions --dry-run    # preview only

Wire to a Railway scheduled job or daily cron. CASCADE on ChatMessage handles
the message rows; no separate cleanup needed.
"""
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from chat.models import ChatSession


class Command(BaseCommand):
    help = 'Delete chat sessions idle longer than --days (default 30).'

    def add_arguments(self, parser):
        parser.add_argument(
            '--days',
            type=int,
            default=30,
            help='Delete sessions whose last_activity_at is older than this many days.',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Print what would be deleted without touching the DB.',
        )

    def handle(self, *args, **options):
        days = options['days']
        dry = options['dry_run']
        cutoff = timezone.now() - timedelta(days=days)

        qs = ChatSession.objects.filter(last_activity_at__lt=cutoff)
        count = qs.count()

        if dry:
            self.stdout.write(self.style.WARNING(
                f'[dry-run] Would delete {count} session(s) idle since {cutoff.isoformat()}.'
            ))
            return

        deleted, _ = qs.delete()
        self.stdout.write(self.style.SUCCESS(
            f'Deleted {deleted} session(s) idle since {cutoff.isoformat()}.'
        ))
