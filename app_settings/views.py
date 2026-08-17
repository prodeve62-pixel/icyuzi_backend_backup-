"""
Views for PlatformSettings.

  GET        /api/settings/app-download/ — public, returns current URL + version
  POST / PUT /api/settings/app-download/ — admin-only, saves a JSON payload
                                           {"url": "...", "version": "..."}

  GET        /api/settings/maintenance/  — public, returns the maintenance flag
  POST / PUT /api/settings/maintenance/  — admin-only, {"enabled": true|false}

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


# Anything an admin can type into a JSON body; everything else is a 400 so a
# typo can never be read as "yes, take the site down".
_TRUE_VALUES = {True, 'true', 'True', 'TRUE', '1', 1, 'on', 'yes'}
_FALSE_VALUES = {False, 'false', 'False', 'FALSE', '0', 0, 'off', 'no'}


class MaintenanceModeView(APIView):
    """
    The runtime maintenance switch.

    GET is public and deliberately cheap: the frontend middleware polls it on
    the edge for every visitor (behind a short cache), so it must never
    require auth and never touch more than the singleton row.
    """
    parser_classes = [JSONParser]

    def get_permissions(self):
        if self.request.method in ('POST', 'PUT', 'PATCH'):
            return [IsAuthenticated(), IsAdminRole()]
        return [AllowAny()]

    @staticmethod
    def _payload(obj):
        return {
            'enabled': obj.maintenance_mode,
            # Same value under the name the live frontend middleware reads
            # (icyuzi-frontend main, PR #750). Both keys ship on purpose: the
            # edge reader and this endpoint deploy independently, so the
            # payload has to satisfy the reader that is already out there.
            'maintenance_mode': obj.maintenance_mode,
            'since': obj.maintenance_started_at,
            'updated_at': obj.updated_at,
            'updated_by': (
                obj.maintenance_updated_by.get_full_name()
                or obj.maintenance_updated_by.username
                if obj.maintenance_updated_by else None
            ),
        }

    def get(self, request):
        return Response(self._payload(PlatformSettings.get_solo()))

    def post(self, request):
        return self._save(request)

    def put(self, request):
        return self._save(request)

    def patch(self, request):
        return self._save(request)

    def _save(self, request):
        raw = request.data.get('enabled', None)

        if raw in _TRUE_VALUES:
            enabled = True
        elif raw in _FALSE_VALUES:
            enabled = False
        else:
            return Response(
                {'error': '"enabled" is required and must be a boolean.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        obj = PlatformSettings.get_solo()
        obj.set_maintenance(enabled, user=request.user)

        payload = self._payload(obj)
        payload['message'] = (
            'Maintenance notice is ON — visitors now see /maintenance.'
            if enabled else
            'Maintenance notice is OFF — the site is live.'
        )
        return Response(payload)
