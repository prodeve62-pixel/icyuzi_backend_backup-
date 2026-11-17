"""
Store website template APIs.

Public
  GET  /api/store-templates/                    active templates
  GET  /api/shops/handle/<handle>/template/     the design a shop website renders with

Vendor (own shop only — resolved from the signed-in user, never from a URL id)
  GET  /api/vendor/store-template/              current template, lock, choices
  PUT  /api/vendor/store-template/              {"template": "<slug>"} — apply
                                                403 code=subscription_required: not on a paid plan
                                                403 code=premium_required: premium design, not VIP/Enterprise

Admin (IsAdminRole)
  GET   /api/admin/store-templates/                     all templates + usage
  PATCH /api/admin/store-templates/<slug>/              is_active / is_default / text
  GET   /api/admin/store-templates/shops/               shops + their templates
  PUT   /api/admin/store-templates/shops/<shop_pk>/     {"template"?, "is_locked"?}

Previewing never calls the API: the frontend renders any template with the
shop's real storefront payload and only an Apply saves.
"""

from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from products.pagination import AdminPagination
from products.storefront_cache import invalidate_storefront
from users.models import VendorProfile
from users.permissions import IsAdminRole

from .models import LEGACY_SLUG, ShopTemplateAssignment, StoreTemplate
from .serializers import (
    AdminShopTemplateSerializer, AdminStoreTemplateSerializer,
    StoreTemplateSerializer, shop_template_state,
)
from .services import (
    assign_template, effective_template_slug, set_lock, template_access, template_blocker,
)


def _active_templates():
    return StoreTemplate.objects.filter(is_active=True)


def _parse_bool(value):
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {'true', '1', 'yes', 'on'}:
        return True
    if text in {'false', '0', 'no', 'off'}:
        return False
    return None


# ── Public ──────────────────────────────────────────────────────────────────

@api_view(['GET'])
@permission_classes([AllowAny])
def template_list(request):
    return Response(StoreTemplateSerializer(_active_templates(), many=True).data)


@api_view(['GET'])
@permission_classes([AllowAny])
def shop_template_by_handle(request, handle):
    """Which design the shop's website renders with. Cheap on purpose: the
    website's server render calls it before drawing anything."""
    shop = get_object_or_404(
        VendorProfile.objects.select_related('template_assignment__template'),
        handle__iexact=(handle or '').lstrip('@'))
    return Response({'template': effective_template_slug(shop)})


# ── Vendor ──────────────────────────────────────────────────────────────────

def _own_shop(request):
    return VendorProfile.objects.select_related('template_assignment__template') \
        .filter(user=request.user).first()


@api_view(['GET', 'PUT'])
@permission_classes([IsAuthenticated])
def vendor_store_template(request):
    shop = _own_shop(request)
    if shop is None:
        return Response({'detail': 'You do not have a shop.'}, status=status.HTTP_404_NOT_FOUND)

    if request.method == 'PUT':
        state = shop_template_state(shop)
        if state['is_locked']:
            return Response(
                {'detail': 'Your store design has been set by Icyuzi and is locked. '
                           'Contact support to change it.',
                 'code': 'template_locked'},
                status=status.HTTP_403_FORBIDDEN)
        slug = (request.data.get('template') or '').strip()
        template = _active_templates().filter(slug=slug).first()
        if template is None:
            return Response({'template': 'This template is not available.'},
                            status=status.HTTP_400_BAD_REQUEST)
        blocker = template_blocker(shop, template)
        if blocker == 'premium_required':
            return Response(
                {'detail': f'"{template.name}" is a premium design. Upgrade to the VIP or '
                           'Enterprise plan to use it on your website.',
                 'code': 'premium_required'},
                status=status.HTTP_403_FORBIDDEN)
        if blocker == 'subscription_required':
            return Response(
                {'detail': 'Changing your website design is part of a paid plan. '
                           'Subscribe to apply this design — you can keep previewing any of them.',
                 'code': 'subscription_required'},
                status=status.HTTP_403_FORBIDDEN)
        assign_template(shop, template, by=request.user)
        invalidate_storefront(shop.pk)

    data = shop_template_state(shop)
    data['access'] = template_access(shop)
    data['templates'] = StoreTemplateSerializer(_active_templates(), many=True).data
    return Response(data)


# ── Admin ───────────────────────────────────────────────────────────────────

@api_view(['GET'])
@permission_classes([IsAuthenticated, IsAdminRole])
def admin_template_list(request):
    templates = list(StoreTemplate.objects.annotate(shop_count=Count('assignments')))
    # Shops with no assignment render the existing design: count them there.
    unassigned = VendorProfile.objects.filter(template_assignment__isnull=True).count()
    # Shops on a disabled template fall back to it too.
    fallen_back = ShopTemplateAssignment.objects.filter(template__is_active=False).count()
    for template in templates:
        if template.slug == LEGACY_SLUG:
            template.shop_count += unassigned + fallen_back
    return Response(AdminStoreTemplateSerializer(templates, many=True).data)


@api_view(['PATCH'])
@permission_classes([IsAuthenticated, IsAdminRole])
def admin_template_detail(request, slug):
    template = get_object_or_404(StoreTemplate, slug=slug)
    data = request.data

    if 'is_active' in data:
        active = _parse_bool(data['is_active'])
        if active is None:
            return Response({'is_active': 'Must be true or false.'}, status=status.HTTP_400_BAD_REQUEST)
        if not active and template.is_legacy:
            return Response({'is_active': 'The standard design is the fallback and cannot be disabled.'},
                            status=status.HTTP_400_BAD_REQUEST)
        if not active and template.is_default:
            return Response({'is_active': 'Choose another default template before disabling this one.'},
                            status=status.HTTP_400_BAD_REQUEST)
        template.is_active = active

    if 'is_default' in data:
        make_default = _parse_bool(data['is_default'])
        if make_default is None:
            return Response({'is_default': 'Must be true or false.'}, status=status.HTTP_400_BAD_REQUEST)
        if not make_default:
            return Response({'is_default': 'Pick another template as the default instead.'},
                            status=status.HTTP_400_BAD_REQUEST)
        if not template.is_active:
            return Response({'is_default': 'Enable this template before making it the default.'},
                            status=status.HTTP_400_BAD_REQUEST)
        if template.is_premium and not ('is_premium' in data and _parse_bool(data['is_premium']) is False):
            return Response({'is_default': 'New shops start on the default design for free, so it cannot be '
                                           'premium. Turn premium off first.'},
                            status=status.HTTP_400_BAD_REQUEST)
        template.is_default = True

    if 'is_premium' in data:
        premium = _parse_bool(data['is_premium'])
        if premium is None:
            return Response({'is_premium': 'Must be true or false.'}, status=status.HTTP_400_BAD_REQUEST)
        if premium and (template.is_legacy or template.is_default):
            return Response({'is_premium': 'The free default design cannot be premium.'},
                            status=status.HTTP_400_BAD_REQUEST)
        template.is_premium = premium

    for field in ('name', 'description', 'best_for', 'preview_image'):
        if field in data:
            setattr(template, field, (data.get(field) or '').strip())
    if 'sort_order' in data:
        try:
            template.sort_order = max(0, int(data['sort_order']))
        except (TypeError, ValueError):
            return Response({'sort_order': 'Must be a number.'}, status=status.HTTP_400_BAD_REQUEST)

    template.full_clean()
    template.save()
    # Shops on this template change design when it is switched on or off.
    for shop_id in template.assignments.values_list('shop_id', flat=True):
        invalidate_storefront(shop_id)
    template.shop_count = template.assignments.count()
    return Response(AdminStoreTemplateSerializer(template).data)


@api_view(['GET'])
@permission_classes([IsAuthenticated, IsAdminRole])
def admin_shop_list(request):
    qs = VendorProfile.objects.select_related('user', 'template_assignment__template') \
        .order_by('shop_name')

    search = (request.query_params.get('search') or '').strip()
    if search:
        qs = qs.filter(Q(shop_name__icontains=search) | Q(handle__icontains=search)
                       | Q(user__email__icontains=search))

    slug = (request.query_params.get('template') or '').strip()
    if slug == LEGACY_SLUG:
        qs = qs.filter(Q(template_assignment__isnull=True)
                       | Q(template_assignment__template__slug=LEGACY_SLUG)
                       | Q(template_assignment__template__is_active=False))
    elif slug:
        qs = qs.filter(template_assignment__template__slug=slug,
                       template_assignment__template__is_active=True)

    locked = _parse_bool(request.query_params.get('locked', ''))
    if locked is True:
        qs = qs.filter(template_assignment__is_locked=True)
    elif locked is False:
        qs = qs.exclude(template_assignment__is_locked=True)

    paginator = AdminPagination()
    paginator.page_size = 25
    page = paginator.paginate_queryset(qs, request)
    return paginator.get_paginated_response(AdminShopTemplateSerializer(page, many=True).data)


@api_view(['PUT', 'PATCH'])
@permission_classes([IsAuthenticated, IsAdminRole])
def admin_shop_template(request, pk):
    shop = get_object_or_404(
        VendorProfile.objects.select_related('user', 'template_assignment__template'), pk=pk)

    locked = None
    if 'is_locked' in request.data:
        locked = _parse_bool(request.data.get('is_locked'))
        if locked is None:
            return Response({'is_locked': 'Must be true or false.'}, status=status.HTTP_400_BAD_REQUEST)

    slug = (request.data.get('template') or '').strip()
    if slug:
        # Admins may assign a disabled template (e.g. before enabling it for
        # everyone); the shop shows the standard design until it is enabled.
        template = StoreTemplate.objects.filter(slug=slug).first()
        if template is None:
            return Response({'template': 'Unknown template.'}, status=status.HTTP_400_BAD_REQUEST)
        assign_template(shop, template, by=request.user, locked=locked)
    elif locked is not None:
        set_lock(shop, locked, by=request.user)
    else:
        return Response({'detail': 'Send "template" and/or "is_locked".'},
                        status=status.HTTP_400_BAD_REQUEST)

    invalidate_storefront(shop.pk)
    shop.refresh_from_db()
    return Response(AdminShopTemplateSerializer(
        VendorProfile.objects.select_related('user', 'template_assignment__template').get(pk=shop.pk)
    ).data)
