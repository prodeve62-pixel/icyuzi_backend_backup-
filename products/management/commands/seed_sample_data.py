from django.core.management.base import BaseCommand
from django.contrib.auth import get_user_model
from users.models import VendorProfile, VendorSubscription
from products.models import Product, Category
from orders.models import Order, OrderItem
from decimal import Decimal
import random

User = get_user_model()


class Command(BaseCommand):
    help = 'Seed the database with sample data for testing'

    def handle(self, *args, **options):
        self.stdout.write('Seeding database with sample data...')

        # Create categories if they don't exist
        categories_data = [
            {'name': 'Electronics', 'name_rw': 'Ibyuma bya elegitoronike'},
            {'name': 'Fashion', 'name_rw': 'Imyambaro'},
            {'name': 'Home & Garden', 'name_rw': 'Urugo n\'ubusitani'},
            {'name': 'Sports', 'name_rw': 'Siporo'},
            {'name': 'Food & Beverages', 'name_rw': 'Ibyokurya n\'ibinyobwa'},
        ]
        
        categories = []
        for cat_data in categories_data:
            cat, created = Category.objects.get_or_create(
                name=cat_data['name'],
                defaults={'name_rw': cat_data['name_rw']}
            )
            categories.append(cat)
            if created:
                self.stdout.write(f'  Created category: {cat.name}')

        # Create sample vendors
        vendors_data = [
            {'name': 'Tech Store Rwanda', 'email': 'techstore@example.com'},
            {'name': 'Fashion Hub Kigali', 'email': 'fashionhub@example.com'},
            {'name': 'Home Essentials', 'email': 'homeessentials@example.com'},
            {'name': 'Sports World', 'email': 'sportsworld@example.com'},
            {'name': 'Fresh Foods Market', 'email': 'freshfoods@example.com'},
        ]
        
        vendor_profiles = []
        for v_data in vendors_data:
            # Create user
            user, user_created = User.objects.get_or_create(
                email=v_data['email'],
                defaults={
                    'first_name': v_data['name'].split()[0],
                    'last_name': v_data['name'].split()[-1],
                    'is_vendor': True
                }
            )
            if user_created:
                user.set_password('vendor123')
                user.save()
                self.stdout.write(f'  Created vendor user: {v_data["email"]}')
            
            # Create vendor profile
            profile, profile_created = VendorProfile.objects.get_or_create(
                user=user,
                defaults={
                    'business_name': v_data['name'],
                    'description': f'{v_data["name"]} - Quality products at great prices',
                    'phone': f'+2507{random.randint(80000000, 99999999)}',
                    'address': 'Kigali, Rwanda',
                    'is_approved': True
                }
            )
            vendor_profiles.append(profile)
            if profile_created:
                self.stdout.write(f'  Created vendor profile: {v_data["name"]}')
            
            # Create subscription
            sub, sub_created = VendorSubscription.objects.get_or_create(
                vendor=profile,
                defaults={
                    'plan': 'PREMIUM',
                    'status': 'APPROVED',
                    'is_active': True
                }
            )
            if sub_created:
                self.stdout.write(f'  Created subscription for: {v_data["name"]}')

        # Create sample products
        products_data = [
            {'name': 'Smartphone Pro', 'price': 250000, 'category': 0},
            {'name': 'Wireless Earbuds', 'price': 35000, 'category': 0},
            {'name': 'Laptop Stand', 'price': 45000, 'category': 0},
            {'name': 'African Print Dress', 'price': 28000, 'category': 1},
            {'name': 'Men\'s Casual Shirt', 'price': 15000, 'category': 1},
            {'name': 'Designer Handbag', 'price': 55000, 'category': 1},
            {'name': 'Modern Table Lamp', 'price': 22000, 'category': 2},
            {'name': 'Decorative Cushions Set', 'price': 18000, 'category': 2},
            {'name': 'Yoga Mat Premium', 'price': 12000, 'category': 3},
            {'name': 'Running Shoes', 'price': 48000, 'category': 3},
            {'name': 'Organic Coffee Beans', 'price': 8500, 'category': 4},
            {'name': 'Local Honey Jar', 'price': 6000, 'category': 4},
        ]
        
        products = []
        for p_data in products_data:
            vendor = random.choice(vendor_profiles)
            product, created = Product.objects.get_or_create(
                name=p_data['name'],
                vendor=vendor,
                defaults={
                    'description': f'High quality {p_data["name"]} available now',
                    'price': Decimal(p_data['price']),
                    'stock': random.randint(10, 100),
                    'category': categories[p_data['category']],
                    'is_available': True
                }
            )
            products.append(product)
            if created:
                self.stdout.write(f'  Created product: {p_data["name"]}')

        # Create sample customers
        customers_data = [
            {'email': 'customer1@example.com', 'first_name': 'Jean', 'last_name': 'Mugabo'},
            {'email': 'customer2@example.com', 'first_name': 'Marie', 'last_name': 'Uwimana'},
            {'email': 'customer3@example.com', 'first_name': 'Eric', 'last_name': 'Habimana'},
        ]
        
        customers = []
        for c_data in customers_data:
            customer, created = User.objects.get_or_create(
                email=c_data['email'],
                defaults={
                    'first_name': c_data['first_name'],
                    'last_name': c_data['last_name']
                }
            )
            if created:
                customer.set_password('customer123')
                customer.save()
                self.stdout.write(f'  Created customer: {c_data["email"]}')
            customers.append(customer)

        # Create sample orders
        if products:
            for i in range(5):
                customer = random.choice(customers)
                product = random.choice(products)
                
                order = Order.objects.create(
                    user=customer,
                    total_amount=product.price * random.randint(1, 3),
                    status=random.choice(['pending', 'processing', 'completed']),
                    shipping_address='Kigali, Rwanda',
                    phone=f'+2507{random.randint(80000000, 99999999)}'
                )
                
                OrderItem.objects.create(
                    order=order,
                    product=product,
                    quantity=random.randint(1, 3),
                    price=product.price
                )
                
                self.stdout.write(f'  Created order #{order.id} for {customer.email}')

        # Summary
        self.stdout.write(self.style.SUCCESS('\n✅ Sample data seeded successfully!'))
        self.stdout.write(f'  - Categories: {Category.objects.count()}')
        self.stdout.write(f'  - Vendors: {VendorProfile.objects.count()}')
        self.stdout.write(f'  - Products: {Product.objects.count()}')
        self.stdout.write(f'  - Orders: {Order.objects.count()}')
        self.stdout.write(f'  - Users: {User.objects.count()}')
