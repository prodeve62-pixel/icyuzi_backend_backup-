"""
Views for PlatformSettings – "Direct Upload" architecture.

The frontend uploads the APK directly to Cloudinary (bypassing Django),
then sends the resulting URL to Django for storage.

Endpoints:
  GET  /api/settings/generate-signature/  — admin-only, returns Cloudinary
       signature + timestamp + api_key for a client-side upload.
  GET  /api/settings/app-download/        — public, returns current APK URL
       and version.
  POST /api/settings/app-download/        — admin-only, accepts JSON
       {"url": "...", "version": "..."} and saves to PlatformSettings.
"""
import time

import cloudinary
import cloudinary.utils
from rest_framework import status
from rest_framework.parsers import JSONParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from users.permissions import IsAdminRole
from .models import PlatformSettings


class CloudinarySignatureView(APIView):
    """
    GET — admin-only.
    Returns a signature the frontend needs to upload directly to Cloudinary.
    """
    permission_classes = [IsAuthenticated, IsAdminRole]

    def get(self, request):
        ts = int(time.time())
        params_to_sign = {
            'timestamp': ts,
            'folder': 'icyuzi/apk',
            'source': 'uw',
        }
        signature = cloudinary.utils.api_sign_request(
            params_to_sign,
            cloudinary.config().api_secret,
        )
        return Response({
            'signature': signature,
            'timestamp': ts,
            'api_key': cloudinary.config().api_key,
            'cloud_name': cloudinary.config().cloud_name,
            'folder': 'icyuzi/apk',
        })


class AppDownloadView(APIView):
    """
    GET  — public, returns the current APK download URL and version.
    POST — admin-only, accepts JSON {"url": "...", "version": "..."} and
           saves the Cloudinary URL that the frontend already uploaded to.
    """
    parser_classes = [JSONParser]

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
        url = (request.data.get('url') or '').strip()
        version = (request.data.get('version') or '').strip()

        if not url:
            return Response(
                {'error': 'A "url" field is required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        obj = PlatformSettings.get_solo()
        obj.android_apk_url = url
        if version:
            obj.app_version = version
        obj.save()

        return Response({
            'url': obj.android_apk_url,
            'version': obj.app_version,
            'message': 'Saved successfully.',
        })
