# fix_missing_columns.py
#
# Emergency script: adds the columns that migration 0022 introduces, then
# marks the migration as applied so Django doesn't try to run it again.
#
# Usage (from the project root on Railway or locally):
#
#   python manage.py shell < fix_missing_columns.py
#
# Safe to run multiple times — every step checks before acting.

from django.db import connection

def column_exists(table, column):
    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT COUNT(*)
            FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE()
              AND TABLE_NAME   = %s
              AND COLUMN_NAME  = %s
            """,
            [table, column],
        )
        return cur.fetchone()[0] > 0


def index_exists(table, index_name):
    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT COUNT(*)
            FROM information_schema.STATISTICS
            WHERE TABLE_SCHEMA = DATABASE()
              AND TABLE_NAME   = %s
              AND INDEX_NAME   = %s
            """,
            [table, index_name],
        )
        return cur.fetchone()[0] > 0


def migration_applied(app, name):
    with connection.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) FROM django_migrations WHERE app = %s AND name = %s",
            [app, name],
        )
        return cur.fetchone()[0] > 0


with connection.cursor() as cur:

    # ── 1. created_at ────────────────────────────────────────────────────────
    if not column_exists('users_vendorprofile', 'created_at'):
        cur.execute(
            """
            ALTER TABLE users_vendorprofile
            ADD COLUMN created_at DATETIME(6) NOT NULL
            DEFAULT CURRENT_TIMESTAMP(6)
            """
        )
        print('[+] Added column: users_vendorprofile.created_at')
    else:
        print('[~] Column already exists: users_vendorprofile.created_at')

    # ── 2. has_accepted_kinyarwanda_terms ────────────────────────────────────
    if not column_exists('users_vendorprofile', 'has_accepted_kinyarwanda_terms'):
        cur.execute(
            """
            ALTER TABLE users_vendorprofile
            ADD COLUMN has_accepted_kinyarwanda_terms TINYINT(1) NOT NULL DEFAULT 0
            """
        )
        print('[+] Added column: users_vendorprofile.has_accepted_kinyarwanda_terms')
    else:
        print('[~] Column already exists: users_vendorprofile.has_accepted_kinyarwanda_terms')

    # ── 3. Index on created_at ───────────────────────────────────────────────
    if not index_exists('users_vendorprofile', 'vendor_created_at_idx'):
        cur.execute(
            """
            CREATE INDEX vendor_created_at_idx
            ON users_vendorprofile (created_at)
            """
        )
        print('[+] Created index: vendor_created_at_idx')
    else:
        print('[~] Index already exists: vendor_created_at_idx')

    # ── 4. Mark migration as applied ────────────────────────────────────────
    if not migration_applied('users', '0022_vendorprofile_kinyarwanda_fields'):
        cur.execute(
            """
            INSERT INTO django_migrations (app, name, applied)
            VALUES ('users', '0022_vendorprofile_kinyarwanda_fields', NOW())
            """
        )
        print('[+] Marked migration 0022 as applied in django_migrations')
    else:
        print('[~] Migration 0022 already recorded')

print()
print('Done. Verify with: python manage.py showmigrations users')
