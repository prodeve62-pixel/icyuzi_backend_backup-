from rest_framework import viewsets
from rest_framework.permissions import AllowAny, IsAuthenticated
from .models import Province, District, Sector
from .serializers import ProvinceSerializer, DistrictSerializer, SectorSerializer


class ProvinceViewSet(viewsets.ReadOnlyModelViewSet):
    """
    List and retrieve provinces. Read-only for public.
    """
    queryset = Province.objects.prefetch_related('districts__sectors').order_by('id')
    serializer_class = ProvinceSerializer
    permission_classes = [AllowAny]

    def get_authenticators(self):
        if self.request.method == 'GET':
            return []
        return super().get_authenticators()

    def get_permissions(self):
        if self.request.method == 'GET':
            return [AllowAny()]
        return [IsAuthenticated()]


class DistrictViewSet(viewsets.ReadOnlyModelViewSet):
    """
    List and retrieve districts.
    """
    queryset = District.objects.prefetch_related('sectors').order_by('id')
    serializer_class = DistrictSerializer
    permission_classes = [AllowAny]

    def get_authenticators(self):
        if self.request.method == 'GET':
            return []
        return super().get_authenticators()

    def get_permissions(self):
        if self.request.method == 'GET':
            return [AllowAny()]
        return [IsAuthenticated()]

    def get_queryset(self):
        queryset = District.objects.prefetch_related('sectors').order_by('id')
        province_id = self.request.query_params.get('province')
        if province_id:
            queryset = queryset.filter(province_id=province_id)
        return queryset


class SectorViewSet(viewsets.ReadOnlyModelViewSet):
    """
    List and retrieve sectors.
    """
    queryset = Sector.objects.order_by('id')
    serializer_class = SectorSerializer
    permission_classes = [AllowAny]

    def get_authenticators(self):
        if self.request.method == 'GET':
            return []
        return super().get_authenticators()

    def get_permissions(self):
        if self.request.method == 'GET':
            return [AllowAny()]
        return [IsAuthenticated()]

    def get_queryset(self):
        queryset = Sector.objects.order_by('id')
        district_id = self.request.query_params.get('district')
        if district_id:
            queryset = queryset.filter(district_id=district_id)
        return queryset
