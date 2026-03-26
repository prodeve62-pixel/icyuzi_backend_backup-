"""
Views for PlatformSettings.

  GET        /api/settings/app-download/ — public, returns current URL + version
  POST / PUT /api/settings/app-download/ — admin-only, saves a JSON payload
                                           {"url": "...", "version": "..."}

No file uploads. No Cloudinary. The admin pastes a URL (e.g. Google Drive)
into the frontend dashboard, which sends it here as plain JSON.
"""
from rest_framework import status
from rest_framework.parsers import JSONParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from users.permissions import IsAdminRole
from .models import PlatformSettings


class AppDownloadView(APIView):
    parser_classes = [JSONParser]

    def get_permissions(self):
        if self.request.method in ('POST', 'PUT'):
            return [IsAuthenticated(), IsAdminRole()]
        return [AllowAny()]

    def get(self, request):
        obj = PlatformSettings.get_solo()
        return Response({
            'url': obj.android_apk_url,
            'version': obj.app_version,
        })

    def post(self, request):
        return self._save(request)

    def put(self, request):
        return self._save(request)

    def _save(self, request):
        url = (request.data.get('url') or '').strip()
        version = (request.data.get('version') or '').strip()

        if not url:
            return Response(
                {'error': '"url" is required.'},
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
