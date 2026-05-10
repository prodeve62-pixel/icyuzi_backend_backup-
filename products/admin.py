from django.contrib import admin
from .models import Category, Product, ProductImage

class ProductImageInline(admin.TabularInline):
    model = ProductImage
    extra = 1

@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    inlines = [ProductImageInline]
    list_display = ('name_en', 'vendor', 'price', 'stock', 'is_active')
    list_filter = ('is_active', 'category')
    search_fields = ('name_en', 'name_rw', 'description_en', 'description_rw')

@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ('name_en', 'name_rw', 'slug')
    search_fields = ('name_en', 'name_rw')
