from django.core.management.base import BaseCommand
from django.utils.text import slugify
from products.models import Category  # Ensure this matches your App name

class Command(BaseCommand):
    help = 'Seeds the database with 11 optimized, scalable business categories.'

    def handle(self, *args, **kwargs):
        # The 11 Major Categories (Broad, Scalable, Rwanda-focused)
        categories = [
            "Electronics & Technology",
            "Fashion & Apparel",
            "Real Estate (Land, Houses, Rentals)",
            "Agriculture & Farming",
            "Kitchen & Home Essentials",
            "Construction & Building Materials",
            "Vehicles & Transportation",
            "Furniture & Home Decor",
            "Health & Beauty",
            "Supermarket & Daily Needs",
            "Services"
        ]

        self.stdout.write("Seeding Optimized Categories...")
        
        count = 0
        for name in categories:
            # We use get_or_create to avoid duplicates
            # If your model has a 'slug' field, we generate it automatically
            try:
                obj, created = Category.objects.get_or_create(name=name)
                if created:
                    # If you have a slug field, save it here (optional safety)
                    if hasattr(obj, 'slug') and not obj.slug:
                        obj.slug = slugify(name)
                        obj.save()
                    count += 1
            except Exception as e:
                self.stdout.write(self.style.WARNING(f"Skipped {name}: {e}"))

        self.stdout.write(self.style.SUCCESS(f"✅ Successfully added {count} new categories! (Total: {len(categories)})"))
