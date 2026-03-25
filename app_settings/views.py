"""
Views for PlatformSettings.

  POST /api/settings/app-download/  — admin-only, upload APK to Cloudinary
  GET  /api/settings/app-download/  — public, returns apk URL + version

  POST /api/settings/upload-apk/    — same upload, kept for compatibility
"""
import cloudinary.uploader
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes, parser_classes
from rest_framework.parsers import MultiPartParser, FormParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from users.permissions import IsAdminRole
from .models import PlatformSettings


class AppDownloadView(APIView):
    """
    GET  — public, no auth required.
    POST — admin only, uploads APK to Cloudinary and stores the URL.

    Form fields (POST):
        file        (required) — the .apk binary
        version     (optional) — human-readable version string, e.g. "1.0.3"
    """

    parser_classes = [MultiPartParser, FormParser]

    def get_permissions(self):
        if self.request.method == 'POST':
            return [IsAuthenticated(), IsAdminRole()]
        return [AllowAny()]

    def get(self, request):
        obj = PlatformSettings.get_solo()
        return Response({
            'url': obj.android_apk_url or None,
            'version': obj.app_version or None,
        })

    def post(self, request):
        file = request.FILES.get('file')
        if not file:
            return Response({'error': 'No file provided.'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            upload_data = cloudinary.uploader.upload(
                file,
                resource_type='raw',
                folder='icyuzi/apk',
                use_filename=True,
                unique_filename=True,
                overwrite=False,
            )
            secure_url = upload_data.get('secure_url', '')

            obj, _ = PlatformSettings.objects.get_or_create(id=1)
            obj.android_apk_url = secure_url
            version = (request.data.get('version') or '').strip()
            if version:
                obj.app_version = version
            obj.save()

            return Response({'url': secure_url, 'message': 'Upload successful'}, status=status.HTTP_200_OK)
        except Exception as e:
            return Response({'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


# ---------------------------------------------------------------------------
# Legacy function-based upload endpoint — kept so existing integrations
# hitting /api/settings/upload-apk/ continue to work.
# ---------------------------------------------------------------------------

@api_view(['POST', 'PUT', 'OPTIONS'])
@permission_classes([IsAuthenticated, IsAdminRole])
@parser_classes([MultiPartParser, FormParser])
def upload_apk(request):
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
