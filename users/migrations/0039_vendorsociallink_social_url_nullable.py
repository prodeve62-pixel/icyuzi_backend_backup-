from django.db import migrations, models


def make_social_url_nullable(apps, schema_editor):
    """
    Ensure the users_vendorsociallink.social_url column is nullable.

    Three possible states on the live database:
      A) Column does not exist at all  -> ADD it as nullable (fresh install).
      B) Column exists as NOT NULL     -> MODIFY to NULL DEFAULT NULL (the
         broken production state that causes error 1364).
      C) Column already nullable       -> no-op.
    """
    db = schema_editor.connection
    with db.cursor() as cursor:
        cursor.execute(
            """
            SELECT COUNT(*)
            FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE()
              AND TABLE_NAME   = 'users_vendorsociallink'
              AND COLUMN_NAME  = 'social_url'
            """
        )
        col_exists = cursor.fetchone()[0] > 0

    if col_exists:
        # MODIFY the column in-place to allow NULL.
        schema_editor.execute(
            "ALTER TABLE users_vendorsociallink "
            "MODIFY COLUMN social_url VARCHAR(500) NULL DEFAULT NULL"
        )
    else:
        # Column was never created — add it as nullable so the model matches.
        schema_editor.execute(
            "ALTER TABLE users_vendorsociallink "
            "ADD COLUMN social_url VARCHAR(500) NULL DEFAULT NULL"
        )


def reverse_social_url_nullable(apps, schema_editor):
    """Best-effort reverse: restore NOT NULL.  May fail if rows have NULLs."""
    schema_editor.execute(
        "ALTER TABLE users_vendorsociallink "
        "MODIFY COLUMN social_url VARCHAR(500) NOT NULL DEFAULT ''"
    )


class Migration(migrations.Migration):
    """Fix MySQL error 1364: "Field 'social_url' doesn't have a default value".

    An earlier version of the VendorSocialLink table creation migration
    included a NOT NULL `social_url` column with no default.  That migration
    was later replaced by 0037_vendorsociallink (which omits the column), but
    production databases that ran the old migration still carry the column as
    NOT NULL -- causing every INSERT into users_vendorsociallink to fail with:

        (1364, "Field 'social_url' doesn't have a default value")

    This migration reconciles the model and the database in two steps:

    1. RunPython -- inspects the live schema and either MODIFYs the existing
       NOT NULL column to NULL, or ADDs it as nullable if absent.

    2. AddField -- registers the field in Django's migration state so
       `manage.py makemigrations` stays clean and the ORM knows about it.
    """

    atomic = False

    dependencies = [
        ('users', '0038_merge_0037_migrations'),
    ]

    operations = [
        # Step 1: fix the live database column (handles all three states:
        # column missing → ADD; column NOT NULL → MODIFY to NULL; already
        # nullable → no-op).
        migrations.RunPython(
            make_social_url_nullable,
            reverse_code=reverse_social_url_nullable,
        ),
        # Step 2: register the field in Django's migration state ONLY.
        #
        # Why SeparateDatabaseAndState with empty database_operations:
        # RunPython above has already ensured the column exists on the live
        # DB. A plain `migrations.AddField` would *also* emit an
        # `ALTER TABLE ... ADD COLUMN social_url` SQL statement — which
        # blows up with "(1060, Duplicate column name 'social_url')" on
        # databases where Step 1 just created it (the brand-new staging
        # MySQL volume hit exactly this).
        #
        # SeparateDatabaseAndState lets us update Django's migration state
        # graph (so the ORM knows about the field) without re-issuing the
        # DDL that already ran.
        migrations.SeparateDatabaseAndState(
            database_operations=[],
            state_operations=[
                migrations.AddField(
                    model_name='vendorsociallink',
                    name='social_url',
                    field=models.CharField(
                        blank=True,
                        null=True,
                        max_length=500,
                    ),
                    preserve_default=True,
                ),
            ],
        ),
    ]
