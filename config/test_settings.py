"""
Minimal test settings overlay.

Usage:
    python manage.py test --settings=config.test_settings delivery.tests

Key overrides:
  - Plain in-memory SQLite (no MySQL OPTIONS that crash sqlite3.connect)
  - MIGRATION_MODULES disabled — Django builds tables directly from models,
    skipping every MySQL-specific RunSQL/RunPython in the migrations tree.
    This is the standard approach for fast unit tests against an in-memory DB.
"""

from .settings import *   # noqa: F401, F403

# Plain in-memory SQLite, no MySQL-specific socket timeout OPTIONS.
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': ':memory:',
    }
}

# Disable migrations — let Django create tables directly from the ORM models.
# This skips all the MySQL-specific RunSQL / information_schema queries in the
# migration history while still building a correct schema for testing.
class DisableMigrations:
    def __contains__(self, item):
        return True
    def __getitem__(self, item):
        return None

MIGRATION_MODULES = DisableMigrations()

# Disable redirect middleware that breaks test HTTP calls
SECURE_SSL_REDIRECT = False
PREPEND_WWW = False
