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
import socket
import time

from django.core.management.base import BaseCommand, CommandError
from django.db import connections
from django.db.utils import Error as DatabaseError


def _dns_status(host, port):
    """
    Say whether the hostname resolves at all.

    This is the whole diagnosis in one line. `Name or service not known` on a
    `*.railway.internal` host means the private network isn't up *or* the name
    is wrong — a database that is merely slow to accept connections resolves
    fine and fails later, at the TCP stage. Printing which of the two we're
    looking at turns "it failed again" into a decidable question.
    """
    if not host:
        return 'no host in DATABASE_URL (using the sqlite fallback?)'
    try:
        infos = socket.getaddrinfo(host, port or None, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        return f'DNS lookup of {host} FAILED ({exc}) — the name does not resolve'
    addresses = sorted({info[4][0] for info in infos})
    return f'DNS lookup of {host} OK -> {", ".join(addresses)}'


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

        # Announce the target before the first attempt. Two reasons: the line
        # proves this command is in the running start command at all (if it is
        # missing from the logs, a dashboard Custom Start Command is
        # overriding railway.toml and the Procfile), and it shows which host
        # DATABASE_URL actually points at — a stale hostname from a recreated
        # database service looks exactly like a network outage otherwise.
        settings_dict = connections[alias].settings_dict
        host = settings_dict.get('HOST') or ''
        port = settings_dict.get('PORT') or ''
        self.stdout.write(
            f'wait_for_db: waiting up to {timeout:.0f}s for database "{alias}" '
            f'at {host or "(no host)"}:{port or "(default port)"}'
        )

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
                    f'({attempt} attempts). {_dns_status(host, port)}. '
                    f'Last error: {last_error}'
                )

            self.stderr.write(
                f'Database "{alias}" not ready (attempt {attempt}): {last_error}'
            )
            # Only on the first failure — enough to diagnose, not enough to
            # bury the real error under repeated lookups.
            if attempt == 1:
                self.stderr.write(f'  {_dns_status(host, port)}')
            time.sleep(interval)
