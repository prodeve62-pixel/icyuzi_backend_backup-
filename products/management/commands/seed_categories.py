from django.core.management.base import BaseCommand
from django.utils.text import slugify
from products.models import Category

class Command(BaseCommand):
    help = 'Seeds categories using the correct name_en field'

    def handle(self, *args, **kwargs):
        categories = [
            "Electronics & Technology", "Fashion & Apparel", "Real Estate (Land, Houses)",
            "Agriculture & Farming", "Kitchen & Home Essentials", "Construction Materials",
            "Vehicles & Transportation", "Furniture & Home Decor", "Health & Beauty",
            "Supermarket & Daily Needs", "Services"
        ]
        
        for name in categories:
            Category.objects.get_or_create(
                name_en=name, 
                defaults={'slug': slugify(name)}
            )

        self.stdout.write(self.style.SUCCESS(f"✅ Categories Created: {Category.objects.count()}"))
