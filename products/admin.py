from django.contrib import admin
from .models import Category, Product, ProductImage

class ProductImageInline(admin.TabularInline):
    model = ProductImage
    extra = 1

@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    inlines = [ProductImageInline]
    list_display = ('name_en', 'kind', 'vendor', 'price', 'stock', 'is_active')
    list_filter = ('kind', 'is_active', 'category')
    search_fields = ('name_en', 'name_rw', 'description_en', 'description_rw')
    fieldsets = (
        (None, {
            'fields': ('vendor', 'category', 'kind', 'is_active'),
        }),
        ('Content', {
            'fields': ('name_en', 'name_rw', 'description_en', 'description_rw'),
        }),
        ('Pricing & Stock', {
            'fields': ('price', 'original_price', 'stock'),
            'description': 'Stock is ignored for services.',
        }),
        ('Service fields (ignored for physical products)', {
            'classes': ('collapse',),
            'fields': ('delivery_days', 'revisions', 'requires_quote',
                       'packages', 'faqs', 'service_features', 'portfolio_media'),
        }),
    )

@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ('name_en', 'name_rw', 'slug')
    search_fields = ('name_en', 'name_rw')
