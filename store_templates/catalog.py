"""The built-in website templates.

Each slug must match a key in the frontend registry
(src/components/shop-templates/registry.js). Adding a template = a frontend
folder + a registry entry + a row here (then `manage.py sync_store_templates`,
or create it in Django admin). Rows are only ever created or have their text
refreshed: an admin's is_active / is_default choices are never overwritten.
"""

TEMPLATES = [
    {
        'slug': 'default', 'sort_order': 0, 'is_default': True,
        'name': 'Icyuzi Standard',
        'description': 'The original Icyuzi shop design: rich storefront with hero, '
                       'featured products, reviews, gallery, FAQs and business hours.',
        'best_for': 'Every kind of business',
    },
    {
        'slug': 'classic-marketplace', 'sort_order': 10,
        'name': 'Classic Marketplace',
        'description': 'A clean, familiar online-shop layout: top navigation bar with search, '
                       'a large promotional banner, horizontal categories and a product grid.',
        'best_for': 'General stores, electronics, hardware, any business',
    },
    {
        'slug': 'modern-minimal', 'sort_order': 20,
        'name': 'Modern Minimal',
        'description': 'Quiet, premium and spacious: large typography, neutral backgrounds '
                       'and generous product cards that let each item breathe.',
        'best_for': 'Boutiques, electronics, lifestyle and design brands',
    },
    {
        'slug': 'fashion-boutique', 'sort_order': 30,
        'name': 'Fashion Boutique',
        'description': 'Image-first and editorial: a magazine-style hero, collection '
                       'sections by category and tall product photography.',
        'best_for': 'Fashion, clothing, shoes, beauty and cosmetics',
    },
    {
        'slug': 'premium-brand', 'is_premium': True, 'sort_order': 40,
        'name': 'Premium Brand Store',
        'description': 'Dark, luxurious and confident: full-width cinematic hero, serif '
                       'typography, curated collections and a refined footer.',
        'best_for': 'Established brands, furniture, premium electronics, jewellery',
    },
    {
        'slug': 'supermarket-wholesale', 'sort_order': 50,
        'name': 'Supermarket & Wholesale',
        'description': 'Built for big catalogues: prominent search, category sidebar, a '
                       'dense product grid with clear prices, stock and quantities, and deals.',
        'best_for': 'Supermarkets, wholesalers, pharmacies, general merchandise',
    },
    {
        'slug': 'restaurant-cafe', 'sort_order': 60,
        'name': 'Restaurant & Café',
        'description': 'A printed-menu look: warm dark header, today\'s opening status up front, '
                       'the catalogue laid out as menu sections with dotted price lines, and '
                       'one-tap ordering on WhatsApp.',
        'best_for': 'Restaurants, cafés, bakeries, juice bars, caterers',
    },
    {
        'slug': 'pharmacy-health', 'sort_order': 70,
        'name': 'Pharmacy & Health',
        'description': 'Clean, calm and trustworthy: a search-first teal header, clear stock and '
                       'availability on every item, category pills and a "talk to us" consultation '
                       'panel.',
        'best_for': 'Pharmacies, clinics, health shops, opticians, medical supplies',
    },
    {
        'slug': 'tech-gadgets', 'sort_order': 80,
        'name': 'Tech & Gadgets',
        'description': 'Dark and electric: a neon-accented hero, horizontal product rails per '
                       'category and spec-style cards with sharp prices.',
        'best_for': 'Phones, computers, accessories, electronics repair',
    },
    {
        'slug': 'beauty-glow', 'is_premium': True, 'sort_order': 90,
        'name': 'Beauty Glow',
        'description': 'Soft blush tones and round shapes: story-style category bubbles, a '
                       'dreamy arch-framed hero and gentle rounded product cards with round add-to-bag buttons.',
        'best_for': 'Cosmetics, skincare, salons, perfume, hair and nails',
    },
    {
        'slug': 'imigongo-artisan', 'is_premium': True, 'sort_order': 100,
        'name': 'Imigongo Artisan',
        'description': 'Inspired by Rwanda\'s Imigongo art: earthy terracotta and black with '
                       'geometric zigzag bands, a story-first layout and a gallery-like product wall.',
        'best_for': 'Handmade crafts, art, décor, tailoring, agaseke baskets, local brands',
    },
    {
        'slug': 'street-bold', 'sort_order': 110,
        'name': 'Street Bold',
        'description': 'Loud and confident neo-brutalist design: thick black borders, bright '
                       'yellow, giant uppercase type, sticker labels and offset shadows.',
        'best_for': 'Streetwear, sneakers, youth brands, music and events',
    },
    {
        'slug': 'farm-fresh', 'sort_order': 120,
        'name': 'Farm Fresh',
        'description': 'Earthy greens and harvest tones: a market-stall hero, produce shelves by category, clear prices per unit with quantity steppers for bulk buyers, and weekly ordering on WhatsApp.',
        'best_for': 'Farms, fresh produce, butchers, dairies, cooperatives, agro-dealers',
    },
    {
        'slug': 'electro-showroom', 'is_premium': True, 'sort_order': 130,
        'name': 'Electronics Showroom',
        'description': 'A bright, clean showroom: one spotlight product with its full description, brand-style category tabs and comparison-friendly cards with key details, stock and price side by side.',
        'best_for': 'Electronics, appliances, phones, solar and computer stores',
    },
    {
        'slug': 'service-pro', 'sort_order': 140,
        'name': 'Service Pro',
        'description': 'Built for people who sell their time: a trust-first hero with hours and phone, services listed with starting prices and "Request this service" buttons, a three-step how-it-works and FAQs.',
        'best_for': 'Cleaners, plumbers, salons, mechanics, consultants, photographers, tutors',
    },
    {
        'slug': 'hotel-stay', 'is_premium': True, 'sort_order': 150,
        'name': 'Hotel & Lodge',
        'description': 'Calm and welcoming: a full-screen hero with a booking request bar (dates and guests), rooms and packages as elegant cards with per-night prices, amenities, gallery and location.',
        'best_for': 'Hotels, lodges, guesthouses, apartments, event venues',
    },
    {
        'slug': 'tour-safari', 'is_premium': True, 'sort_order': 160,
        'name': 'Tours & Safari',
        'description': 'Adventurous and photo-led: a sunset-toned hero, trips as postcard cards with per-person prices and "Enquire" buttons, a photo gallery, FAQs and a planning call-to-action.',
        'best_for': 'Tour operators, safari and gorilla trekking, travel agents, transport, experiences',
    },
    {
        'slug': 'auto-hardware', 'sort_order': 170,
        'name': 'Auto & Hardware',
        'description': 'Industrial and practical: a parts-counter search, category quick-links, a dense list view with prices and stock for fast scanning, and a "send us the part you need" WhatsApp panel.',
        'best_for': 'Spare parts, garages, hardware, building materials, tools',
    },
    {
        'slug': 'home-living', 'sort_order': 180,
        'name': 'Home & Living',
        'description': 'Light, warm and Scandinavian: room-style hero, room-by-room categories, airy product cards on soft linen tones and a "styled for you" inspiration strip.',
        'best_for': 'Furniture, décor, kitchenware, bedding, interior design',
    },
    {
        'slug': 'kids-play', 'sort_order': 190,
        'name': 'Kids & School',
        'description': 'Playful and friendly: bright rounded shapes, colourful category blobs, chunky product cards and big friendly buttons that are easy on a phone.',
        'best_for': 'Toys, baby shops, school supplies, kids fashion, bookshops',
    },
    {
        'slug': 'christmas-market', 'sort_order': 200,
        'name': 'Christmas Market',
        'description': 'A shop window wrapped for Christmas: cream paper, pine green and cranberry ribbon. '
                       'The cover photo is tied like a parcel with a tag counting the days to Christmas, '
                       'and every product hangs as a gift tag. Outside December it reads as a gift shop.',
        'best_for': 'Gift shops, toys, fashion, cakes and bakeries, decorations, any shop selling for Christmas',
    },
    {
        'slug': 'new-year-gala', 'sort_order': 210,
        'name': 'New Year Celebration',
        'description': 'An evening invitation: warm black, cream and champagne-gold hairlines. The new year '
                       'is set large with a countdown to midnight, and products sit in a quiet grid like a '
                       'printed menu. Outside the season it reads as an elegant evening store.',
        'best_for': 'Party and event shops, drinks, fashion and beauty, jewellery, restaurants, celebration gifts',
    },
]


def seed_store_templates(StoreTemplate):
    """Create missing templates and refresh their text. Idempotent.

    Takes the model class so the data migration can pass its historical model.
    `is_default` is applied only when no template is the default yet.
    """
    has_default = StoreTemplate.objects.filter(is_default=True).exists()
    has_premium_field = any(f.name == 'is_premium' for f in StoreTemplate._meta.get_fields())
    created = 0
    for row in TEMPLATES:
        text = {k: row[k] for k in ('name', 'description', 'best_for', 'sort_order')}
        create = dict(text)
        # Premium is set when a template is first created only — afterwards
        # it is the admin's call, like is_active. Older migrations pass a
        # historical model that has no is_premium column yet.
        if has_premium_field:
            create['is_premium'] = bool(row.get('is_premium'))
        obj, was_created = StoreTemplate.objects.get_or_create(slug=row['slug'], defaults=create)
        if was_created:
            created += 1
        else:
            for key, value in text.items():
                setattr(obj, key, value)
        if row.get('is_default') and not has_default:
            obj.is_default = True
            has_default = True
        obj.save()
    return created
