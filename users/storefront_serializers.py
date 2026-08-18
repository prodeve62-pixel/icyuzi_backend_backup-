"""Serializers for the vendor storefront content models.

These back the premium shop-details page. They live in their own module so
``users/serializers.py`` stays focused on auth / profile / subscription
concerns, and so ``products/storefront.py`` can import them without pulling
in the whole auth serializer graph.

Every collection here is optional by design: the storefront endpoint returns
an empty list when a vendor has not configured a section, and the frontend
skips rendering that section entirely.
"""

from rest_framework import serializers

from config.image_utils import safe_image_url

from .models import (
    VendorBusinessHour,
    VendorFaq,
    VendorGalleryImage,
    VendorHighlight,
    VendorPolicy,
    VendorPromotion,
)


class VendorGalleryImageSerializer(serializers.ModelSerializer):
    image = serializers.SerializerMethodField()

    class Meta:
        model = VendorGalleryImage
        fields = ['id', 'image', 'caption_en', 'caption_rw', 'order']
        read_only_fields = ['id']

    def get_image(self, obj):
        return safe_image_url(obj.image, self.context.get('request'))


class VendorFaqSerializer(serializers.ModelSerializer):
    class Meta:
        model = VendorFaq
        fields = ['id', 'question_en', 'answer_en', 'question_rw', 'answer_rw', 'order']
        read_only_fields = ['id']


class VendorHighlightSerializer(serializers.ModelSerializer):
    class Meta:
        model = VendorHighlight
        fields = [
            'id', 'icon',
            'title_en', 'title_rw',
            'subtitle_en', 'subtitle_rw',
            'order',
        ]
        read_only_fields = ['id']


class VendorBusinessHourSerializer(serializers.ModelSerializer):
    day_name = serializers.CharField(source='get_day_display', read_only=True)

    class Meta:
        model = VendorBusinessHour
        fields = ['id', 'day', 'day_name', 'opens_at', 'closes_at', 'is_closed']
        read_only_fields = ['id', 'day_name']


class VendorPolicySerializer(serializers.ModelSerializer):
    kind_label = serializers.CharField(source='get_kind_display', read_only=True)

    class Meta:
        model = VendorPolicy
        fields = [
            'id', 'kind', 'kind_label',
            'title_en', 'title_rw',
            'body_en', 'body_rw',
            'order',
        ]
        read_only_fields = ['id', 'kind_label']


class VendorPromotionSerializer(serializers.ModelSerializer):
    image = serializers.SerializerMethodField()

    class Meta:
        model = VendorPromotion
        fields = [
            'id', 'placement',
            'badge_en', 'badge_rw',
            'title_en', 'title_rw',
            'subtitle_en', 'subtitle_rw',
            'image',
            'cta_label_en', 'cta_label_rw', 'cta_url',
            'perk_1_icon', 'perk_1_label_en', 'perk_1_label_rw',
            'perk_2_icon', 'perk_2_label_en', 'perk_2_label_rw',
            'starts_at', 'ends_at',
            'is_active', 'order',
        ]
        read_only_fields = ['id']

    def get_image(self, obj):
        return safe_image_url(obj.image, self.context.get('request')) if obj.image else None
