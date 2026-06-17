from django.contrib import admin
from .models import (
    Category, Product, ProductImage,
    ProductSpec, ProductHighlight, ProductLanguage, ProductVariant,
    ServicePackage, ServicePackageFeature,
    ServiceFaq, ServicePortfolioItem,
)


class ProductImageInline(admin.TabularInline):
    model = ProductImage
    extra = 1


class ProductVariantInline(admin.TabularInline):
    model = ProductVariant
    extra = 0


class ProductSpecInline(admin.TabularInline):
    model = ProductSpec
    extra = 0


class ProductHighlightInline(admin.TabularInline):
    model = ProductHighlight
    extra = 0


class ProductLanguageInline(admin.TabularInline):
    model = ProductLanguage
    extra = 0


class ServicePackageInline(admin.TabularInline):
    model = ServicePackage
    extra = 0
    show_change_link = True  # follow into Package admin to edit features


class ServiceFaqInline(admin.TabularInline):
    model = ServiceFaq
    extra = 0


class ServicePortfolioItemInline(admin.TabularInline):
    model = ServicePortfolioItem
    extra = 0


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    inlines = [
        ProductImageInline,
        ProductVariantInline,
        ProductSpecInline, ProductHighlightInline,
        ProductLanguageInline,
        ServicePackageInline,
        ServiceFaqInline, ServicePortfolioItemInline,
    ]
    list_display = ('name_en', 'kind', 'vendor', 'price', 'stock', 'minimum_order_quantity', 'is_wholesale_display', 'is_active')
    list_filter = ('kind', 'is_active', 'category', 'vendor__vendor_profile__shop_type')
    list_editable = ('minimum_order_quantity',)
    search_fields = ('name_en', 'name_rw', 'description_en', 'description_rw')

    def is_wholesale_display(self, obj):
        try:
            return obj.vendor.vendor_profile.shop_type == 'WHOLESALE'
        except Exception:
            return False
    is_wholesale_display.boolean = True
    is_wholesale_display.short_description = 'Wholesale'


class ServicePackageFeatureInline(admin.TabularInline):
    model = ServicePackageFeature
    extra = 0


@admin.register(ServicePackage)
class ServicePackageAdmin(admin.ModelAdmin):
    inlines = [ServicePackageFeatureInline]
    list_display = ('name', 'product', 'price', 'delivery_days', 'revisions')
    list_filter = ('name',)
    search_fields = ('product__name_en', 'name')


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ('name_en', 'name_rw', 'slug')
    search_fields = ('name_en', 'name_rw')
