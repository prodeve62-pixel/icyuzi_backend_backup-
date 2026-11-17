from rest_framework import serializers

from users.handles import shop_url

from .models import StoreTemplate
from .services import effective_template_slug, get_assignment


class StoreTemplateSerializer(serializers.ModelSerializer):
    class Meta:
        model = StoreTemplate
        fields = ['slug', 'name', 'description', 'best_for', 'preview_image',
                  'is_active', 'is_default', 'is_premium', 'sort_order']


class AdminStoreTemplateSerializer(StoreTemplateSerializer):
    shop_count = serializers.IntegerField(read_only=True, default=0)
    is_legacy = serializers.BooleanField(read_only=True)

    class Meta(StoreTemplateSerializer.Meta):
        fields = StoreTemplateSerializer.Meta.fields + ['shop_count', 'is_legacy',
                                                        'created_at', 'updated_at']


def shop_template_state(shop):
    """What the dashboard needs to know about one shop's template."""
    assignment = get_assignment(shop)
    return {
        'shop_id': shop.pk,
        'shop_name': shop.shop_name,
        'handle': shop.handle,
        'shop_url': shop_url(shop.handle) if shop.handle else None,
        'template': effective_template_slug(shop),
        'assigned_template': assignment.template.slug if assignment else None,
        'is_locked': bool(assignment and assignment.is_locked),
        'updated_at': assignment.updated_at if assignment else None,
    }


class AdminShopTemplateSerializer(serializers.Serializer):
    def to_representation(self, shop):
        data = shop_template_state(shop)
        data['owner_email'] = getattr(shop.user, 'email', '')
        data['profile_image'] = shop.profile_image.url if shop.profile_image else None
        data['is_visible'] = shop.can_shop_be_visible()
        return data
