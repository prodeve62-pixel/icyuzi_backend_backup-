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
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from users.permissions import IsAdminRole
from .models import PlatformSettings, TeamMember
from .serializers import TeamMemberSerializer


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


# ── Team members (public About page + admin management) ─────────────────────
#
# GET    /api/settings/team/           public — active members, ordered
# POST   /api/settings/team/           admin  — add a member (JSON or multipart)
# PATCH  /api/settings/team/<pk>/      admin  — edit one
# DELETE /api/settings/team/<pk>/      admin  — remove one
#
# The public GET is unauthenticated on purpose: the About page is a marketing
# page served to anonymous visitors. It returns only active members so hiding
# someone is a tick-box rather than a delete.

class TeamMemberListView(APIView):
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    def get_permissions(self):
        if self.request.method == 'POST':
            return [IsAuthenticated(), IsAdminRole()]
        return [AllowAny()]

    def get(self, request):
        qs = TeamMember.objects.all()
        # Admins managing the page need to see hidden members too; the public
        # page must never receive them.
        user = getattr(request, 'user', None)
        wants_all = str(request.query_params.get('all', '')).lower() in ('1', 'true', 'yes')
        is_admin = bool(
            user and user.is_authenticated
            and (user.is_superuser or getattr(user, 'role', '') == 'ADMIN')
        )
        if not (wants_all and is_admin):
            qs = qs.filter(is_active=True)
        return Response(TeamMemberSerializer(qs, many=True).data)

    def post(self, request):
        serializer = TeamMemberSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data, status=status.HTTP_201_CREATED)


class TeamMemberDetailView(APIView):
    parser_classes = [JSONParser, MultiPartParser, FormParser]
    permission_classes = [IsAuthenticated, IsAdminRole]

    def _get_object(self, pk):
        try:
            return TeamMember.objects.get(pk=pk)
        except TeamMember.DoesNotExist:
            return None

    def patch(self, request, pk):
        member = self._get_object(pk)
        if member is None:
            return Response({'error': 'No such team member.'}, status=status.HTTP_404_NOT_FOUND)
        serializer = TeamMemberSerializer(member, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    def put(self, request, pk):
        return self.patch(request, pk)

    def delete(self, request, pk):
        member = self._get_object(pk)
        if member is None:
            return Response({'error': 'No such team member.'}, status=status.HTTP_404_NOT_FOUND)
        member.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
