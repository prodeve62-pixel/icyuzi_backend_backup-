from django.db import migrations


def make_vendorprofile_social_url_nullable(apps, schema_editor):
    """
    Heal the live `users_vendorprofile.social_url` column.

    A pre-rewrite version of migration 0036_vendorprofile_business_links added
    a NOT NULL `social_url` column with empty-string default to
    `users_vendorprofile`. That migration was later rewritten to drop the
    AddField + add the new VendorSocialLink table instead — but production
    databases that ran the old 0036 still carry the column.

    The current VendorProfile model has NO `social_url` field at all, so the
    Django ORM never sends a value for it on INSERT. MySQL then refuses with:

        (1364, "Field 'social_url' doesn't have a default value")

    on every new vendor registration, blocking `POST /api/users/register/`.

    Three live-database states this migration handles:
      A) Column does not exist        → no-op (matches current model)
      B) Column exists as NOT NULL    → MODIFY to NULL DEFAULT NULL
      C) Column already nullable      → no-op (already idempotent)

    We do not register `social_url` on the VendorProfile model state — the
    field genuinely isn't part of the model anymore; we just need MySQL to
    stop complaining about its NOT NULL constraint.
    """
    db = schema_editor.connection
    with db.cursor() as cursor:
        cursor.execute(
            """
            SELECT IS_NULLABLE, COLUMN_DEFAULT
            FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE()
              AND TABLE_NAME   = 'users_vendorprofile'
              AND COLUMN_NAME  = 'social_url'
            """
        )
        row = cursor.fetchone()

    if row is None:
        # State A: column doesn't exist. Current model doesn't reference it,
        # so nothing to do.
        return

    is_nullable, _column_default = row
    # information_schema returns 'YES' / 'NO' (text), depending on MySQL version.
    already_nullable = str(is_nullable).upper() == 'YES'
    if already_nullable:
        # State C: already nullable — idempotent re-run, no-op.
        return

    # State B: column is NOT NULL → relax to allow NULL with default NULL so
    # the ORM's INSERT (which omits the column entirely) no longer trips
    # error 1364.
    schema_editor.execute(
        "ALTER TABLE users_vendorprofile "
        "MODIFY COLUMN social_url VARCHAR(500) NULL DEFAULT NULL"
    )


def reverse_vendorprofile_social_url_nullable(apps, schema_editor):
    """Best-effort reverse: try to restore NOT NULL with empty-string default.

    Skipped silently when the column doesn't exist (forward path was a no-op)
    or when the data already contains NULLs that would violate NOT NULL.
    """
    db = schema_editor.connection
    with db.cursor() as cursor:
        cursor.execute(
            """
            SELECT COUNT(*)
            FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE()
              AND TABLE_NAME   = 'users_vendorprofile'
              AND COLUMN_NAME  = 'social_url'
            """
        )
        col_exists = cursor.fetchone()[0] > 0

    if not col_exists:
        return

    try:
        schema_editor.execute(
            "UPDATE users_vendorprofile SET social_url = '' WHERE social_url IS NULL"
        )
        schema_editor.execute(
            "ALTER TABLE users_vendorprofile "
            "MODIFY COLUMN social_url VARCHAR(500) NOT NULL DEFAULT ''"
        )
    except Exception:
        # Reverse migrations are best-effort — never block.
        pass


class Migration(migrations.Migration):
    """Fix MySQL error 1364 on POST /api/users/register/ vendor signups.

    See `make_vendorprofile_social_url_nullable` for the full background.
    Sibling of 0039_vendorsociallink_social_url_nullable, which addressed
    the same drift on the *other* table (users_vendorsociallink).

    Pure RunPython — no Django-side model changes are needed because the
    VendorProfile model itself has already dropped the `social_url` field.
    """

    atomic = False

    dependencies = [
        ('users', '0039_vendorsociallink_social_url_nullable'),
    ]

    operations = [
        migrations.RunPython(
            make_vendorprofile_social_url_nullable,
            reverse_code=reverse_vendorprofile_social_url_nullable,
        ),
    ]
