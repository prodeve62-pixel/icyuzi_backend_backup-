from rest_framework import serializers
from django.contrib.auth import get_user_model
from .models import VendorProfile

User = get_user_model()

class VendorProfileSerializer(serializers.ModelSerializer):
    province_name_en = serializers.CharField(source='province.name_en', read_only=True)
    province_name_rw = serializers.CharField(source='province.name_rw', read_only=True)
    district_name_en = serializers.CharField(source='district.name_en', read_only=True)
    district_name_rw = serializers.CharField(source='district.name_rw', read_only=True)
    sector_name_en = serializers.CharField(source='sector.name_en', read_only=True)
    sector_name_rw = serializers.CharField(source='sector.name_rw', read_only=True)
    category_name_en = serializers.CharField(source='category.name_en', read_only=True)
    category_name_rw = serializers.CharField(source='category.name_rw', read_only=True)

    class Meta:
        model = VendorProfile
        fields = [
            'id', 'user_id',
            'shop_name', 'profile_image', 'cover_image', 'payment_phone', 'whatsapp_number',
            'address', 'tin_number', 'description_en', 'description_rw',
            'is_approved', 'subscription_expiry',
            'category', 'category_name_en', 'category_name_rw',
            'province', 'district', 'sector',
            'province_name_en', 'province_name_rw',
            'district_name_en', 'district_name_rw',
            'sector_name_en', 'sector_name_rw'
        ]
        read_only_fields = ['id', 'user_id', 'is_approved', 'subscription_expiry']

class UserSerializer(serializers.ModelSerializer):
    vendor_profile = VendorProfileSerializer(read_only=True)
    
    class Meta:
        model = User
        fields = ['id', 'username', 'email', 'role', 'phone_number', 'is_verified', 'vendor_profile']
        read_only_fields = ['role', 'is_verified', 'username', 'email']

class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True)
    vendor_details = serializers.DictField(write_only=True, required=False)

    class Meta:
        model = User
        fields = ['username', 'email', 'password', 'role', 'phone_number', 'vendor_details']

    def create(self, validated_data):
        vendor_details = validated_data.pop('vendor_details', None)
        role = validated_data.get('role', 'CUSTOMER')
        
        user = User.objects.create_user(
            username=validated_data['username'],
            email=validated_data.get('email'),
            password=validated_data['password'],
            role=role,
            phone_number=validated_data.get('phone_number')
        )

        if role == 'VENDOR' and vendor_details:
            VendorProfile.objects.create(user=user, **vendor_details)
            
        return user
