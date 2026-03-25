"""
Views for PlatformSettings.

  POST /api/settings/upload-apk/   — admin-only, uploads APK to Cloudinary
  GET  /api/settings/app-download/ — public, returns apk URL + version
"""
import cloudinary.uploader
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes, parser_classes
from rest_framework.parsers import MultiPartParser, FormParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from users.permissions import IsAdminRole
from .models import PlatformSettings


@api_view(['POST', 'PUT', 'OPTIONS'])
@permission_classes([IsAuthenticated, IsAdminRole])
@parser_classes([MultiPartParser, FormParser])
def upload_apk(request):
    """
    Upload an APK file to Cloudinary and store the resulting URL.
    Accepts POST or PUT (both behave identically — full replace).

    Form fields:
        file        (required) — the .apk file
        app_version (optional) — version string, e.g. "1.0.3"
    """
    apk_file = request.FILES.get('file')
    if not apk_file:
        return Response({'detail': 'No file provided.'}, status=status.HTTP_400_BAD_REQUEST)

    result = cloudinary.uploader.upload(
        apk_file,
        resource_type='raw',
        folder='icyuzi/apk',
        use_filename=True,
        unique_filename=True,
        overwrite=False,
    )

    secure_url = result.get('secure_url', '')

    settings_obj = PlatformSettings.get_solo()
    settings_obj.android_apk_url = secure_url
    app_version = request.data.get('app_version', '').strip()
    if app_version:
        settings_obj.app_version = app_version
    settings_obj.save()

    return Response({
        'android_apk_url': settings_obj.android_apk_url,
        'app_version': settings_obj.app_version,
        'updated_at': settings_obj.updated_at,
    }, status=status.HTTP_200_OK)


@api_view(['GET'])
@permission_classes([AllowAny])
def app_download(request):
    """
    Public endpoint — returns the latest APK URL and app version.
    Used by the Next.js frontend to build the download button.
    """
    settings_obj = PlatformSettings.get_solo()
    return Response({
        'android_apk_url': settings_obj.android_apk_url,
        'app_version': settings_obj.app_version,
    })
