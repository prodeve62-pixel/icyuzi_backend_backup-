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


def subscription_status_for(profile):
    """Three-state visibility label for a VendorProfile.

    Mirrors ``products.views._public_shop_q()`` exactly:

      'Active'       — is_approved and subscription_expiry >= today
      'Grace Period' — not approved, still inside the 24-hour trial window
      'Expired'      — everything else

    Lives here rather than on ``VendorProfileSerializer`` because the
    storefront payload needs the same answer for related-store rows, and
    ``products/storefront.py`` cannot import the auth serializer graph. Reads
    only columns already on the row, so it costs no extra query.

    Deliberately not the model's own ``get_subscription_status()``, which
    answers 'no_subscription' for a brand-new vendor and skips the trial check.
    """
    try:
        from datetime import timedelta

        from django.utils import timezone

        today = timezone.now().date()
        if profile.is_approved and profile.subscription_expiry and profile.subscription_expiry >= today:
            return 'Active'
        if (not profile.is_approved) and profile.created_at and profile.created_at >= timezone.now() - timedelta(hours=24):
            return 'Grace Period'
        return 'Expired'
    except Exception:
        return 'Expired'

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


class VendorAnnouncementSerializer(VendorPromotionSerializer):
    """A promotion row with PLACEMENT_ANNOUNCEMENT, plus compatibility aliases.

    An announcement is a VendorPromotion, so its text lives in `title_*` and
    its link in `cta_url`. The mobile client reads `message_en` / `message_rw`
    and `link` instead, and a field it cannot find renders as an empty bar —
    which is what shipped.

    Rather than wait for an app release, the same three values go out under
    both names. Read-only aliases, so the editor still writes one field. This
    is the same reasoning as the maintenance endpoint returning `enabled` and
    `maintenance_mode`: the two sides deploy independently, so the payload
    carries both spellings until they don't need to.

    Kept as a subclass so ordinary promo banners are not padded with keys no
    banner reads.
    """

    message_en = serializers.CharField(source='title_en', read_only=True)
    message_rw = serializers.CharField(source='title_rw', read_only=True)
    link = serializers.CharField(source='cta_url', read_only=True, allow_blank=True)

    class Meta(VendorPromotionSerializer.Meta):
        fields = VendorPromotionSerializer.Meta.fields + ['message_en', 'message_rw', 'link']
