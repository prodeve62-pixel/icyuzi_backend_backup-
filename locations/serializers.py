from rest_framework import serializers
from .models import Province, District, Sector

class SectorSerializer(serializers.ModelSerializer):
    class Meta:
        model = Sector
        fields = ['id', 'name_en', 'code', 'district']

class DistrictSerializer(serializers.ModelSerializer):
    # Optional: Nested serializer if you want sector data included
    # sectors = SectorSerializer(many=True, read_only=True) 
    
    class Meta:
        model = District
        fields = ['id', 'name_en', 'code', 'province']

class ProvinceSerializer(serializers.ModelSerializer):
    # Optional: Nested serializer if you want district data included
    # districts = DistrictSerializer(many=True, read_only=True)

    class Meta:
        model = Province
        fields = ['id', 'name_en', 'code']
