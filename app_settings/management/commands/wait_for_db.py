"""
Block until the database answers, so container start isn't a race.

Railway's private network (`*.railway.internal`) is not guaranteed to resolve
the instant a container starts — the DNS name comes up shortly after the
process does. Our start command runs `migrate` immediately, so a cold start
that wins that race dies with:

    pymysql.err.OperationalError: (2003, "Can't connect to MySQL server on
    'mysql.railway.internal' ([Errno -2] Name or service not known)")

The container then restarts, up to `restartPolicyMaxRetries`, and once those
are spent the deploy is dead and Railway's edge answers "Application not
found" for the whole API — a total outage caused by starting a few hundred
milliseconds too early.

Waiting here turns that race into a pause. It is not a cure for a database
that is genuinely stopped or deleted: after --timeout seconds this exits
non-zero with the last error, which is the honest outcome.
"""
import time

from django.core.management.base import BaseCommand, CommandError
from django.db import connections
from django.db.utils import Error as DatabaseError


class Command(BaseCommand):
    help = 'Wait for the default database to accept connections.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--timeout', type=float, default=90.0,
            help='Give up after this many seconds (default: 90).',
        )
        parser.add_argument(
            '--interval', type=float, default=2.0,
            help='Seconds between attempts (default: 2).',
        )
        parser.add_argument(
            '--database', default='default',
            help='Which DATABASES alias to check (default: default).',
        )

    def handle(self, *args, **options):
        timeout = options['timeout']
        interval = options['interval']
        alias = options['database']

        started = time.monotonic()
        deadline = started + timeout
        attempt = 0
        last_error = None

        while True:
            attempt += 1
            connection = connections[alias]
            try:
                # close() first: a failed attempt can leave a half-open handle
                # that ensure_connection() would consider good enough.
                connection.close()
                connection.ensure_connection()
            except DatabaseError as exc:
                last_error = exc
            else:
                waited = time.monotonic() - started
                self.stdout.write(self.style.SUCCESS(
                    f'Database "{alias}" reachable after {waited:.1f}s '
                    f'({attempt} attempt{"s" if attempt > 1 else ""}).'
                ))
                return

            if time.monotonic() + interval >= deadline:
                raise CommandError(
                    f'Database "{alias}" unreachable after {timeout:.0f}s '
                    f'({attempt} attempts). Last error: {last_error}'
                )

            self.stderr.write(
                f'Database "{alias}" not ready (attempt {attempt}): {last_error}'
            )
            time.sleep(interval)
