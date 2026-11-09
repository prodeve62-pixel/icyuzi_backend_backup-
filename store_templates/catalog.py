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
        'slug': 'premium-brand', 'sort_order': 40,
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
        'slug': 'beauty-glow', 'sort_order': 90,
        'name': 'Beauty Glow',
        'description': 'Soft blush tones and round shapes: story-style category bubbles, a '
                       'dreamy arch-framed hero and gentle rounded product cards with round add-to-bag buttons.',
        'best_for': 'Cosmetics, skincare, salons, perfume, hair and nails',
    },
    {
        'slug': 'imigongo-artisan', 'sort_order': 100,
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
]


def seed_store_templates(StoreTemplate):
    """Create missing templates and refresh their text. Idempotent.

    Takes the model class so the data migration can pass its historical model.
    `is_default` is applied only when no template is the default yet.
    """
    has_default = StoreTemplate.objects.filter(is_default=True).exists()
    created = 0
    for row in TEMPLATES:
        text = {k: row[k] for k in ('name', 'description', 'best_for', 'sort_order')}
        obj, was_created = StoreTemplate.objects.get_or_create(slug=row['slug'], defaults=text)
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
