from django.contrib import admin
from .models import Province, District, Sector

@admin.register(Province)
class ProvinceAdmin(admin.ModelAdmin):
    list_display = ('name_en', 'code')
    search_fields = ('name_en', 'code')

@admin.register(District)
class DistrictAdmin(admin.ModelAdmin):
    list_display = ('name_en', 'province', 'code')
    list_filter = ('province',)
    search_fields = ('name_en', 'code')

@admin.register(Sector)
class SectorAdmin(admin.ModelAdmin):
    list_display = ('name_en', 'district', 'code')
    list_filter = ('district__province', 'district')
    search_fields = ('name_en', 'code')
