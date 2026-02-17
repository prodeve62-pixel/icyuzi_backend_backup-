from django.core.management.base import BaseCommand
from products.models import Category

class Command(BaseCommand):
    help = 'Updates Kinyarwanda translations for Categories'

    def handle(self, *args, **kwargs):
        # Map English Name -> Kinyarwanda Name
        translations = {
            "Fashion & Apparel": "Imyambaro n'Imideri",
            "Electronics & Technology": "Ibikoresho by'Ikoranabuhanga",
            "Real Estate (Land, Houses)": "Ubutaka n'Amazu",
            "Agriculture & Farming": "Ubuhinzi n'Ubworozi",
            "Kitchen & Home Essentials": "Ibikoresho byo mu Gikoni n'Urugo",
            "Construction Materials": "Ibikoresho by'Ubwubatsi",
            "Vehicles & Transportation": "Ibinyabiziga n'Ubwikorezi",
            "Furniture & Home Decor": "Ibikoresho n'Imitako byo mu Rugo",
            "Health & Beauty": "Ubuzima n'Ubwiza",
            "Supermarket & Daily Needs": "Ibicuruzwa bya Buri Munsi",
            "Services": "Serivisi"
        }

        self.stdout.write("Updating Category Translations...")

        for en_name, rw_name in translations.items():
            # Find the category by English name
            category = Category.objects.filter(name_en__iexact=en_name).first()
            
            if category:
                category.name_rw = rw_name
                category.save()
                self.stdout.write(self.style.SUCCESS(f"✅ Updated: {en_name} -> {rw_name}"))
            else:
                self.stdout.write(self.style.WARNING(f"⚠️ Not Found: {en_name}"))
