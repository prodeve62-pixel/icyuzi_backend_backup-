from django.contrib import admin
from .models import Province, District, Sector


@admin.register(Province)
class ProvinceAdmin(admin.ModelAdmin):
    list_display = ['name_en', 'name_rw', 'code']
    search_fields = ['name_en', 'name_rw']


@admin.register(District)
class DistrictAdmin(admin.ModelAdmin):
    list_display = ['name_en', 'name_rw', 'province', 'code']
    search_fields = ['name_en', 'name_rw', 'province__name_en']
    list_filter = ['province']


@admin.register(Sector)
class SectorAdmin(admin.ModelAdmin):
    list_display = ['name_en', 'name_rw', 'district', 'code']
    search_fields = ['name_en', 'name_rw', 'district__name_en']
    list_filter = ['district__province', 'district']
