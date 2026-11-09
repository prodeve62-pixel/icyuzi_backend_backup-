from django.core.management.base import BaseCommand

from store_templates.catalog import seed_store_templates
from store_templates.models import StoreTemplate


class Command(BaseCommand):
    help = ('Create any built-in store templates missing from the database and refresh '
            'their names/descriptions. Never changes is_active or is_default.')

    def handle(self, *args, **options):
        created = seed_store_templates(StoreTemplate)
        self.stdout.write(self.style.SUCCESS(
            f'{created} template(s) created; {StoreTemplate.objects.count()} registered.'))
