from django.core.management.base import BaseCommand
from django.utils.text import slugify
from django.contrib.auth import get_user_model

from products.models import Category, Product
from users.models import VendorProfile


class Command(BaseCommand):
    help = "Create 18 products across different categories for the shop named 'kim shop'"

    def handle(self, *args, **options):
        # Find vendor profile for 'kim shop'
        vp = VendorProfile.objects.filter(shop_name__iexact='kim shop').first()
        if not vp:
            self.stderr.write(self.style.ERROR("Vendor shop 'kim shop' not found. Create the vendor profile first."))
            return

        vendor = vp.user

        category_names = [
            ("Electronics", "Ibikoresho by'ikoranabuhanga"),
            ("Fashion", "Imyambaro"),
            ("Groceries", "Ibiryamirwa"),
            ("Beauty", "Ubwiza"),
            ("Home Appliances", "Ibikoresho byo mu rugo"),
            ("Sports", "Siporo"),
            ("Books", "Ibitabo"),
            ("Toys", "Ibikinisho"),
            ("Jewelry", "Imyenda y'imitero"),
            ("Automotive", "Ibinyabiziga"),
            ("Furniture", "Intebe n'ameza"),
            ("Garden", "Ubusitani"),
            ("Office Supplies", "Ibikoresho by'office"),
            ("Pet Supplies", "Ibikoresho by'amatungo"),
            ("Health", "Ubuzima"),
            ("Music", "Umuziki"),
            ("Baby", "Abana"),
            ("Tools", "Ibikoresho by'ubwubatsi"),
        ]

        created_categories = []
        for en, rw in category_names:
            slug = slugify(en)
            cat, _ = Category.objects.get_or_create(
                slug=slug,
                defaults={
                    'name_en': en,
                    'name_rw': rw,
                }
            )
            created_categories.append(cat)

        # Prepare 18 products
        product_specs = [
            ("Smartphone A10", "Telefoni igezweho A10", 120000, 15),
            ("Men's T-Shirt", "Umupira w'abagabo", 8000, 40),
            ("Rice 25kg", "Umuceri 25kg", 28000, 20),
            ("Face Cream", "Amavuta yo mu maso", 5000, 50),
            ("Blender 1.5L", "Blender 1.5L", 35000, 12),
            ("Football Size 5", "Umupira wa ruhago", 12000, 25),
            ("English Dictionary", "Inkoranyamagambo y'Icyongereza", 9000, 18),
            ("Toy Car", "Imodoka y'igikinisho", 7000, 30),
            ("Silver Necklace", "Umukandara w'ifeza", 25000, 10),
            ("Engine Oil 4L", "Amafuta ya moteri 4L", 38000, 14),
            ("Office Chair", "Intebe y'office", 85000, 8),
            ("Garden Hose 20m", "Umugozi wo gucira 20m", 18000, 16),
            ("A4 Paper Ream", "Impapuro A4", 6000, 60),
            ("Dog Food 10kg", "Ibiryo by'imbwa 10kg", 30000, 9),
            ("Vitamin C", "Vitamine C", 4000, 50),
            ("Guitar", "Gitari", 95000, 6),
            ("Baby Diapers", "Amapampers y'abana", 22000, 22),
            ("Hammer", "Umwambi", 5000, 35),
        ]

        created_products = 0
        for idx, spec in enumerate(product_specs):
            name_en, name_rw, price, stock = spec
            category = created_categories[idx % len(created_categories)]

            prod, created = Product.objects.get_or_create(
                vendor=vendor,
                name_en=name_en,
                defaults={
                    'name_rw': name_rw,
                    'description_en': f"{name_en} from Kim Shop",
                    'description_rw': f"{name_rw} muri Kim Shop",
                    'price': price,
                    'stock': stock,
                    'category': category,
                    'is_active': True,
                }
            )
            if created:
                created_products += 1

        self.stdout.write(self.style.SUCCESS(
            f"✓ Added {created_products} products for 'kim shop' (vendor: {vendor.username})."
        ))
