from rest_framework import serializers
from .models import Province, District, Sector


class SectorSerializer(serializers.ModelSerializer):
    name = serializers.SerializerMethodField()

    class Meta:
        model = Sector
        fields = ['id', 'name', 'name_en', 'name_rw', 'code', 'district']

    def get_name(self, obj):
        # Return English name by default, can be customized based on language
        return obj.name_en


class DistrictSerializer(serializers.ModelSerializer):
    name = serializers.SerializerMethodField()
    sectors = SectorSerializer(many=True, read_only=True)

    class Meta:
        model = District
        fields = ['id', 'name', 'name_en', 'name_rw', 'code', 'province', 'sectors']

    def get_name(self, obj):
        # Return English name by default
        return obj.name_en


class ProvinceSerializer(serializers.ModelSerializer):
    name = serializers.SerializerMethodField()
    districts = DistrictSerializer(many=True, read_only=True)

    class Meta:
        model = Province
        fields = ['id', 'name', 'name_en', 'name_rw', 'code', 'districts']

    def get_name(self, obj):
        # Return English name by default
        return obj.name_en
