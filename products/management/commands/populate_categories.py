from django.core.management.base import BaseCommand
from django.utils.text import slugify
from products.models import Category


class Command(BaseCommand):
    help = 'Populate comprehensive product categories for Icyuzi Market - Rwanda-appropriate master list'

    def handle(self, *args, **options):
        # Clear existing categories
        Category.objects.all().delete()

        # Master category list - Rwanda-appropriate, bilingual
        categories_data = [
            # REAL ESTATE (Ubutaka, Inzu, Amacumbi)
            ('Land', 'Ubutaka', 'land'),
            ('Houses', 'Inzu', 'houses'),
            ('Rentals', 'Amacumbi', 'rentals'),
            ('Shops & Offices', 'Amaduka n\'Ibiro', 'shops-offices'),
            
            # VEHICLES & TRANSPORT
            ('Cars', 'Imodoka', 'cars'),
            ('Motorcycles', 'Moto', 'motorcycles'),
            ('Bicycles', 'Amagare', 'bicycles'),
            ('Vehicle Parts', 'Ibyuma by\'Imodoka', 'vehicle-parts'),
            
            # TECHNOLOGY - ALL UNDER "IBIKORWA BY'IKORANABUHANGA"
            ('Phones', 'Telefoni', 'phones'),
            ('Computers', 'Mudasobwa', 'computers'),
            ('Electronics', 'Ibikoresho by\'Ikoranabuhanga', 'electronics'),
            ('Accessories', "Ibikoresho by'Ikoranabuhanga", 'tech-accessories'),
            ('Networking & Internet', 'Ikoranabuhanga rya Murandasi', 'networking-internet'),
            ('Solar & Power', 'Ikoranabuhanga ry\'Amashanyarazi', 'solar-power'),
            
            # HOME & LIVING
            ('Furniture', 'Ibikoresho byo mu Nzu', 'furniture'),
            ('Home Appliances', 'Ibikoresho byo mu Rugo', 'home-appliances'),
            ('Kitchen Items', 'Ibikoresho byo mu Gikoni', 'kitchen-items'),
            
            # MARKET & AGRICULTURE
            ('Food & Drinks', 'Ibiribwa n\'Ibinyobwa', 'food-drinks'),
            ('Farm Products', 'Umusaruro w\'Ubuhinzi', 'farm-products'),
            ('Livestock', 'Amatungo', 'livestock'),
            
            # FASHION & PERSONAL
            ('Clothing', 'Imyenda', 'clothing'),
            ('Shoes & Bags', 'Inkweto n\'Inyabikoresho', 'shoes-bags'),
            ('Beauty & Cosmetics', 'Ubwiza n\'Ubwitonzi', 'beauty-cosmetics'),
            
            # CONSTRUCTION & WORK
            ('Construction Materials', 'Ibikoresho by\'Ubwubatsi', 'construction-materials'),
            ('Hardware & Tools', 'Ibikoresho by\'Akazi', 'hardware-tools'),
            
            # SERVICES & EDUCATION & HEALTH
            ('Services', 'Serivisi', 'services'),
            ('Education', 'Uburezi', 'education'),
            ('Health Products', 'Ibikoresho by\'Ubuzima', 'health-products'),
            ('Repairs & Maintenance', 'Serivisi zo Gusana', 'repairs-maintenance'),
            
            # OTHER
            ('Other Items', 'Ibindi', 'other-items'),
        ]

        created_count = 0
        for en_name, rw_name, slug in categories_data:
            Category.objects.create(
                name_en=en_name,
                name_rw=rw_name,
                slug=slug
            )
            created_count += 1
            self.stdout.write(f'✓ {en_name} → {rw_name}')

        self.stdout.write(self.style.SUCCESS(
            f'\n✅ Successfully populated {created_count} categories\n'
            f'   - Real Estate (4)\n'
            f'   - Vehicles & Transport (4)\n'
            f'   - Technology/Electronics (6) [All under Ibikorwa by\'Ikoranabuhanga]\n'
            f'   - Home & Living (3)\n'
            f'   - Market & Agriculture (3)\n'
            f'   - Fashion & Personal (3)\n'
            f'   - Construction & Work (2)\n'
            f'   - Services & Education & Health (4)\n'
            f'   - Other (1)\n'
        ))
