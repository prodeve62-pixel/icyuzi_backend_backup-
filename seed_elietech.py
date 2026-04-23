# seed_elietech.py
# Usage:  python manage.py shell < seed_elietech.py
#   OR:   python manage.py shell  then  exec(open('seed_elietech.py').read())

from datetime import date, timedelta
from django.contrib.auth import get_user_model

User = get_user_model()

# ── 1. Vendor user ──────────────────────────────────────────────────────────
user, user_created = User.objects.get_or_create(
    username='elietech',
    defaults={
        'email': 'elietech@example.com',
        'role': 'VENDOR',
        'is_verified': True,
        'phone_number': '+250788000000',
    },
)
if user_created:
    user.set_password('elietech123!')
    user.save()
    print(f'[+] Created user: {user.username}  (password: elietech123!)')
else:
    if not user.is_verified:
        user.is_verified = True
        user.save(update_fields=['is_verified'])
    print(f'[~] User already exists: {user.username}')

# ── 2. Shop (VendorProfile) ─────────────────────────────────────────────────
from users.models import VendorProfile

future_expiry = date.today() + timedelta(days=365)

shop, shop_created = VendorProfile.objects.get_or_create(
    user=user,
    defaults={
        'shop_name': 'Elietech Store',
        'payment_phone': '+250788000000',
        'address': 'Kigali, Rwanda',
        'description_en': 'Your one-stop electronics & tech accessories shop in Rwanda.',
        'description_rw': "Iduka ry'ikoranabuhanga mu Rwanda.",
        'is_approved': True,
        'subscription_expiry': future_expiry,
        'handle': 'elietech-store',
    },
)
if shop_created:
    print(f'[+] Created shop: {shop.shop_name}  (id={shop.id})')
else:
    shop.shop_name = 'Elietech Store'
    shop.is_approved = True
    shop.subscription_expiry = future_expiry
    shop.save(update_fields=['shop_name', 'is_approved', 'subscription_expiry'])
    print(f'[~] Shop already exists, updated: {shop.shop_name}  (id={shop.id})')

# ── 3. Category ─────────────────────────────────────────────────────────────
from products.models import Category, Product, ProductImage

category, _ = Category.objects.get_or_create(
    slug='electronics',
    defaults={
        'name_en': 'Electronics',
        'name_rw': 'Ikoranabuhanga',
    },
)
print(f'[~] Using category: {category.name_en}  (id={category.id})')

# ── 4. Sample products ───────────────────────────────────────────────────────
SAMPLE_PRODUCTS = [
    {
        'name_en': 'Wireless Bluetooth Headphones',
        'name_rw': 'Amajwi ya Bluetooth',
        'description_en': 'High-quality wireless headphones with noise cancellation.',
        'description_rw': 'Amajwi meza ya wireless afite ubushobozi bwo guhagarika urusaku.',
        'price': '25000.00',
        'stock': 10,
    },
    {
        'name_en': 'USB-C Fast-Charging Cable (2 m)',
        'name_rw': 'Igikoresho cyo Gushaja USB-C (2 m)',
        'description_en': '2-metre USB-C cable supporting fast charging up to 65 W.',
        'description_rw': 'Igikoresho cyo gushaja vuba USB-C, uburebure bw\'imetero 2.',
        'price': '3500.00',
        'stock': 50,
    },
    {
        'name_en': 'Portable Power Bank 10 000 mAh',
        'name_rw': 'Bateri igendanwa 10 000 mAh',
        'description_en': 'Compact 10 000 mAh power bank with dual USB-A ports.',
        'description_rw': 'Bateri igendanwa ya 10 000 mAh ifite ibyombi bibiri bya USB.',
        'price': '18000.00',
        'stock': 20,
    },
    {
        'name_en': 'Tempered Glass Screen Protector',
        'name_rw': "Inzitizi y'Ikirahure (Tempered Glass)",
        'description_en': 'Universal tempered glass screen protector, 9H hardness rating.',
        'description_rw': "Inzitizi y'ikirahure ifite uburemere bwa 9H.",
        'price': '2500.00',
        'stock': 100,
    },
    {
        'name_en': 'Mini Bluetooth Speaker',
        'name_rw': 'Isangurira Rinini rya Bluetooth',
        'description_en': 'Portable IPX5 waterproof Bluetooth speaker with rich bass.',
        'description_rw': 'Isangurira rinini rya Bluetooth rifite amajwi meza.',
        'price': '15000.00',
        'stock': 15,
    },
]

created_count = 0
for data in SAMPLE_PRODUCTS:
    product, p_created = Product.objects.get_or_create(
        vendor=user,
        name_en=data['name_en'],
        defaults={
            'name_rw': data['name_rw'],
            'description_en': data['description_en'],
            'description_rw': data['description_rw'],
            'price': data['price'],
            'stock': data['stock'],
            'category': category,
            'is_active': True,
        },
    )
    status_tag = '[+]' if p_created else '[~]'
    print(f'  {status_tag} {product.name_en}  —  {product.price} RWF  (id={product.id})')
    if p_created:
        created_count += 1

# ── Summary ──────────────────────────────────────────────────────────────────
print()
print(f'Done. {created_count} new product(s) seeded for "{shop.shop_name}" (shop id={shop.id}, vendor id={user.id}).')
print(f'  Shop detail:    GET /api/shops/{shop.id}/')
print(f'  Shop products:  GET /api/shops/by-shop/?shop_id={shop.id}')
print(f'  All products:   GET /api/products/?vendor={user.id}')
