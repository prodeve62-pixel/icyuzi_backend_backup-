from django.core.management.base import BaseCommand
from products.models import Category

class Command(BaseCommand):
    help = 'Seeds the 11 major business categories.'

    def handle(self, *args, **kwargs):
        categories = [
            "Electronics & Technology", "Fashion & Apparel", "Real Estate (Land, Houses)",
            "Agriculture & Farming", "Kitchen & Home Essentials", "Construction Materials",
            "Vehicles & Transportation", "Furniture & Home Decor", "Health & Beauty",
            "Supermarket & Daily Needs", "Services"
        ]
        
        for name in categories:
            Category.objects.get_or_create(name=name)

        self.stdout.write(self.style.SUCCESS(f"✅ Categories Created: {Category.objects.count()}"))
