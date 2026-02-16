from django.core.management.base import BaseCommand
from products.models import Category

class Command(BaseCommand):
    help = 'Update category Kinyarwanda translations and clean duplicates'

    def handle(self, *args, **options):
        # First, remove duplicate accessories (keep oldest)
        accessories = Category.objects.filter(slug='accessories').order_by('id')
        if accessories.count() > 1:
            # Keep first, delete rest
            to_keep = accessories.first()
            duplicates = accessories.exclude(id=to_keep.id)
            count = duplicates.count()
            duplicates.delete()
            self.stdout.write(
                self.style.SUCCESS(f'Deleted {count} duplicate Accessories categories')
            )

        # Map of category slugs to Kinyarwanda names
        translations = {
            'electronics': 'Ibikoresho by\'Ikoranabuhanga',  # Electronics
            'accessories': 'Ibikoresho',  # Accessories
        }

        for slug, name_rw in translations.items():
            try:
                category = Category.objects.get(slug=slug)
                category.name_rw = name_rw
                category.save()
                self.stdout.write(
                    self.style.SUCCESS(
                        f'Updated "{category.name_en}" to Kinyarwanda: "{name_rw}"'
                    )
                )
            except Category.DoesNotExist:
                self.stdout.write(
                    self.style.WARNING(
                        f'Category with slug "{slug}" not found - skipping'
                    )
                )

        # Remove test category
        try:
            test_category = Category.objects.get(slug='test-category')
            test_category.delete()
            self.stdout.write(
                self.style.SUCCESS('Removed "Test Category"')
            )
        except Category.DoesNotExist:
            self.stdout.write(
                self.style.WARNING('Test category not found')
            )

