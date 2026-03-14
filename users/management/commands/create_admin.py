from django.core.management.base import BaseCommand
from django.contrib.auth import get_user_model
import os

class Command(BaseCommand):
    help = 'Creates a superuser non-interactively if it does not exist'

    def handle(self, *args, **kwargs):
        User = get_user_model()
        username = os.environ.get('DJANGO_SUPERUSER_USERNAME', 'admin')
        email = os.environ.get('DJANGO_SUPERUSER_EMAIL', 'admin@icyuzi.com')
        password = os.environ.get('DJANGO_SUPERUSER_PASSWORD', 'Password123!')

        user = User.objects.filter(username=username).first()
        if not user:
            self.stdout.write(f"Creating superuser '{username}'...")
            user = User.objects.create_superuser(username=username, email=email, password=password)
            user.role = 'ADMIN'
            user.save(update_fields=['role'])
            self.stdout.write(self.style.SUCCESS(f"✅ Superuser created! Login with: {username} / {password}"))
        else:
            # Ensure existing user has ADMIN role and is_superuser
            updated = []
            if not user.is_superuser:
                user.is_superuser = True
                updated.append('is_superuser')
            if user.role != 'ADMIN':
                user.role = 'ADMIN'
                updated.append('role')
            if updated:
                user.save(update_fields=updated)
                self.stdout.write(self.style.SUCCESS(f"✅ Updated '{username}': set {', '.join(updated)}"))
            else:
                self.stdout.write(self.style.WARNING(f"⚠️ Superuser '{username}' already exists with correct permissions. Skipping."))
