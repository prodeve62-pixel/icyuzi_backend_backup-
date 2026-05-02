from django.core.management.base import BaseCommand, CommandError
from django.contrib.auth import get_user_model
import os


class Command(BaseCommand):
    help = (
        'Creates a superuser non-interactively if it does not exist. '
        'Requires DJANGO_SUPERUSER_USERNAME, DJANGO_SUPERUSER_EMAIL, and '
        'DJANGO_SUPERUSER_PASSWORD environment variables. The command refuses '
        'to run with any default fallbacks.'
    )

    def handle(self, *args, **kwargs):
        User = get_user_model()
        username = os.environ.get('DJANGO_SUPERUSER_USERNAME')
        email = os.environ.get('DJANGO_SUPERUSER_EMAIL')
        password = os.environ.get('DJANGO_SUPERUSER_PASSWORD')

        missing = [
            name for name, value in (
                ('DJANGO_SUPERUSER_USERNAME', username),
                ('DJANGO_SUPERUSER_EMAIL', email),
                ('DJANGO_SUPERUSER_PASSWORD', password),
            ) if not value
        ]
        if missing:
            raise CommandError(
                'Refusing to create superuser. Missing required environment '
                f'variable(s): {", ".join(missing)}.'
            )

        user = User.objects.filter(username=username).first()
        if not user:
            self.stdout.write(f"Creating superuser '{username}'...")
            user = User.objects.create_superuser(username=username, email=email, password=password)
            user.role = 'ADMIN'
            user.save(update_fields=['role'])
            self.stdout.write(self.style.SUCCESS(f"Superuser '{username}' created."))
        else:
            updated = []
            if not user.is_superuser:
                user.is_superuser = True
                updated.append('is_superuser')
            if user.role != 'ADMIN':
                user.role = 'ADMIN'
                updated.append('role')
            if updated:
                user.save(update_fields=updated)
                self.stdout.write(self.style.SUCCESS(f"Updated '{username}': set {', '.join(updated)}"))
            else:
                self.stdout.write(self.style.WARNING(f"Superuser '{username}' already exists with correct permissions. Skipping."))
