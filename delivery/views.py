from rest_framework import viewsets, status, views
from rest_framework.decorators import action, api_view, permission_classes, parser_classes
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.parsers import MultiPartParser, FormParser
from rest_framework_simplejwt.tokens import RefreshToken
from django.contrib.auth import get_user_model
from django.db import transaction, IntegrityError
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.db.models import Q
from datetime import timedelta

from .models import DeliveryDriver, Delivery, DriverLocation, DeliveryRating
from notifications.models import Notification
from .serializers import (
    DeliveryDriverSerializer, DeliverySerializer, DeliveryRequestSerializer,
    NearbyDriversSerializer, UpdateDriverLocationSerializer,
    UpdateDeliveryStatusSerializer, DeliveryRatingSerializer,
    DriverProfileSerializer, DriverOrderSerializer, AdminDriverSerializer,
    AdminDriverCreateSerializer,
)
from .permissions import (
    IsVendor, IsDeliveryDriver,
    IsDriverRole, IsDriverUser, IsVendorOrDriverOrAdmin, get_vip_tier, get_search_radius
)
from users.permissions import IsAdminRole
from orders.models import Order
from users.models import VendorProfile

User = get_user_model()


# ---------------------------------------------------------------------------
# Customer-facing delivery lookup
# ---------------------------------------------------------------------------

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def delivery_by_order(request, order_id):
    """
    GET /api/delivery/by-order/<order_id>/

    Returns the Delivery row attached to the given order, scoped to the
    calling user. Used by the customer's order-detail page to show live
    status (REQUESTED / ASSIGNED / PICKED_UP / ON_THE_WAY / DELIVERED)
    plus the assigned driver's name + phone.

    Access is granted to:
      - the order's customer (Order.customer == request.user)
      - the order's vendor   (Delivery.vendor.user == request.user)
      - admins

    Returns 404 when the order doesn't exist, the caller doesn't have
    access, or no Delivery row has been created yet. We use 404 (not
    403) to avoid leaking the existence of other users' orders.
    """
    order = get_object_or_404(Order, pk=order_id)
    user = request.user
    is_admin = user.is_superuser or (getattr(user, 'role', '') or '').upper() == 'ADMIN'
    is_customer = order.customer_id == user.id
    is_vendor = (
        hasattr(user, 'vendor_profile')
        and Delivery.objects.filter(order=order, vendor=user.vendor_profile).exists()
    )
    if not (is_admin or is_customer or is_vendor):
        return Response({'detail': 'Not found.'}, status=status.HTTP_404_NOT_FOUND)

    try:
        delivery = Delivery.objects.select_related('driver__user').get(order=order)
    except Delivery.DoesNotExist:
        return Response({'detail': 'No delivery for this order yet.'},
                        status=status.HTTP_404_NOT_FOUND)

    return Response(DeliverySerializer(delivery, context={'request': request}).data)


# ---------------------------------------------------------------------------
# Logged-in driver self-lookup
# ---------------------------------------------------------------------------

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def my_driver_profile(request):
    """
    GET /api/delivery/my-driver/

    Returns the DeliveryDriver row attached to the calling user, including
    the is_approved flag and document URLs so the driver dashboard can
    decide whether to show the "pending review" banner or the delivery UI.
    """
    try:
        driver = DeliveryDriver.objects.select_related('user').get(user=request.user)
    except DeliveryDriver.DoesNotExist:
        return Response(
            {'error': 'No driver profile attached to this account.'},
            status=status.HTTP_404_NOT_FOUND,
        )
    return Response(DeliveryDriverSerializer(driver, context={'request': request}).data)


# ---------------------------------------------------------------------------
# Admin approval
# ---------------------------------------------------------------------------

@api_view(['POST'])
@permission_classes([IsAuthenticated, IsAdminRole])
def admin_driver_approve(request, pk):
    """
    POST /api/admin/drivers/<id>/approve/

    Toggle (or explicitly set) the driver's is_approved flag. When the flag
    is set to True we also flip is_active=True so the driver can start
    receiving deliveries straight away; when revoking we drop is_active too.
    Body is optional — { "is_approved": true|false }. With no body the flag
    is toggled, matching the existing one-click suspend/activate button.
    """
    driver = get_object_or_404(DeliveryDriver, pk=pk)

    if 'is_approved' in request.data:
        driver.is_approved = bool(request.data['is_approved'])
    else:
        driver.is_approved = not driver.is_approved

    update_fields = ['is_approved', 'updated_at']

    # Approving also activates; revoking suspends so the driver can't receive
    # new dispatches with stale credentials still on file.
    if driver.is_approved and not driver.is_active:
        driver.is_active = True
        update_fields.append('is_active')
    elif not driver.is_approved and driver.is_active:
        driver.is_active = False
        driver.is_online = False
        driver.is_available = False
        driver.current_status = 'OFFLINE'
        update_fields.extend(['is_active', 'is_online', 'is_available', 'current_status'])

    driver.save(update_fields=update_fields)

    return Response({
        'success': True,
        'driver_id': driver.id,
        'is_approved': driver.is_approved,
        'is_active': driver.is_active,
        'message': 'Driver approved.' if driver.is_approved else 'Driver approval revoked.',
    })


# ---------------------------------------------------------------------------
# Public driver registration
# ---------------------------------------------------------------------------

@api_view(['POST'])
@permission_classes([AllowAny])
@parser_classes([MultiPartParser, FormParser])
def register_driver(request):
    """
    Public driver sign-up.

    POST /api/delivery/drivers/register/    (multipart/form-data)

    Required fields:
      email, password, first_name, last_name,
      phone_number, vehicle_type, vehicle_plate, address,
      national_id_image (file), vehicle_paper (file, "carte jaune")

    Creates a User with role=DRIVER plus a DeliveryDriver row in one
    atomic transaction. The driver account is NOT approved by default —
    is_approved=False on DeliveryDriver and the driver cannot accept
    deliveries until an admin reviews the submitted documents and flips
    the flag via the admin drivers page. JWT tokens are returned so the
    driver can log straight into their dashboard and see a pending-review
    state.
    """
    data = request.data
    files = request.FILES

    # ── Field extraction + required-field validation ──────────────────
    email      = (data.get('email') or '').strip().lower()
    password   = data.get('password') or ''
    first_name = (data.get('first_name') or '').strip()
    last_name  = (data.get('last_name') or '').strip()
    phone      = (data.get('phone_number') or '').strip()
    vehicle_t  = (data.get('vehicle_type') or 'Motorcycle').strip()
    plate      = (data.get('vehicle_plate') or '').strip().upper()
    address    = (data.get('address') or '').strip()
    id_image   = files.get('national_id_image')
    paper      = files.get('vehicle_paper')

    missing = []
    if not email:      missing.append('email')
    if not password:   missing.append('password')
    if not first_name: missing.append('first_name')
    if not last_name:  missing.append('last_name')
    if not phone:      missing.append('phone_number')
    if not plate:      missing.append('vehicle_plate')
    if not address:    missing.append('address')
    if not id_image:   missing.append('national_id_image')
    if not paper:      missing.append('vehicle_paper')

    if missing:
        return Response(
            {'error': 'Missing required fields.', 'fields': missing},
            status=status.HTTP_400_BAD_REQUEST,
        )

    if len(password) < 8:
        return Response(
            {'error': 'Password must be at least 8 characters.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    if User.objects.filter(email__iexact=email).exists():
        return Response(
            {'error': 'An account with this email already exists.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    # ── Atomic create: user + driver row ──────────────────────────────
    try:
        with transaction.atomic():
            user = User.objects.create_user(
                username=email,
                email=email,
                password=password,
                first_name=first_name,
                last_name=last_name,
                role='DRIVER',
            )
            # phone_number lives on the User model too — populate so the
            # delivery dashboard and admin views can show it without
            # joining DeliveryDriver every time.
            if hasattr(user, 'phone_number'):
                user.phone_number = phone
                user.save(update_fields=['phone_number'])

            driver = DeliveryDriver.objects.create(
                user=user,
                phone_number=phone,
                vehicle_type=vehicle_t,
                vehicle_plate=plate,
                address=address,
                national_id_image=id_image,
                vehicle_paper=paper,
                is_approved=False,
                is_active=False,
                current_status='OFFLINE',
            )
    except IntegrityError:
        return Response(
            {'error': 'An account with this email already exists.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    refresh = RefreshToken.for_user(user)
    serializer = DeliveryDriverSerializer(driver, context={'request': request})

    return Response(
        {
            'message': 'Driver registration submitted. An admin will review your documents shortly.',
            'driver':  serializer.data,
            'role':    user.role,
            'access':  str(refresh.access_token),
            'refresh': str(refresh),
        },
        status=status.HTTP_201_CREATED,
    )


# ---------------------------------------------------------------------------
# New driver-facing endpoints
# ---------------------------------------------------------------------------

class AvailableDriversView(views.APIView):
    """
    GET /api/delivery/available-drivers/
    Admin/dispatch view — returns all drivers who are online AND available.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        drivers = DeliveryDriver.objects.filter(
            is_online=True,
            is_available=True,
            is_active=True,
        ).select_related('user')
        return Response(DriverProfileSerializer(drivers, many=True).data)


class NearbyDriversView(views.APIView):
    """
    GET /api/delivery/nearby-drivers/?lat=<>&lng=<>&radius=<km>

    Vendor-facing matchmaker. Returns every online + available driver whose
    last reported location is within `radius` km of the caller's coords,
    sorted by ascending distance. Each row carries name, phone number,
    vehicle, rating, and the computed distance so the vendor can pick the
    closest driver and call them directly.

    Why a GET that takes coords as query params:
      - Browsers can hand us coords via the Geolocation API in one call.
      - VendorProfile has no lat/lng column today, so we can't auto-derive
        the vendor's location server-side; the client passes it in.
      - GET keeps the response cacheable per (lat, lng, radius) tuple.

    Falls back gracefully when lat/lng are missing (returns the full online
    roster without distances) so the page never blanks.
    """
    permission_classes = [IsAuthenticated]

    DEFAULT_RADIUS_KM = 10
    MAX_RADIUS_KM = 50

    def get(self, request):
        try:
            lat = float(request.query_params.get('lat'))
            lng = float(request.query_params.get('lng'))
        except (TypeError, ValueError):
            lat = lng = None

        try:
            radius = float(request.query_params.get('radius', self.DEFAULT_RADIUS_KM))
        except (TypeError, ValueError):
            radius = self.DEFAULT_RADIUS_KM
        radius = max(1, min(radius, self.MAX_RADIUS_KM))

        drivers_qs = DeliveryDriver.objects.filter(
            is_online=True,
            is_available=True,
            is_active=True,
            is_approved=True,
        ).select_related('user')

        # No coords supplied — return the full online roster without
        # distance so the vendor still sees who's available.
        if lat is None or lng is None:
            results = list(drivers_qs)
            for d in results:
                d._distance_km = None
            return Response({
                'count': len(results),
                'radius_km': None,
                'vendor_location': None,
                'drivers': DriverProfileSerializer(results, many=True).data,
            })

        nearby = []
        for driver in drivers_qs:
            if driver.latitude is None or driver.longitude is None:
                continue
            distance = driver.get_distance_to(lat, lng)
            if distance is None or distance > radius:
                continue
            driver._distance_km = round(distance, 2)
            nearby.append(driver)

        nearby.sort(key=lambda d: d._distance_km)

        return Response({
            'count': len(nearby),
            'radius_km': radius,
            'vendor_location': {'lat': lat, 'lng': lng},
            'drivers': DriverProfileSerializer(nearby, many=True).data,
        })


class MyTasksView(views.APIView):
    """
    GET /api/delivery/my-tasks/
    Driver-only — returns all Orders currently assigned to the requesting driver.
    """
    permission_classes = [IsAuthenticated, IsDriverRole]

    def get(self, request):
        driver = request.user.delivery_driver
        orders = (
            Order.objects
            .filter(driver=driver)
            .prefetch_related('order_items')
            .order_by('-created_at')
        )
        return Response(DriverOrderSerializer(orders, many=True).data)


class ToggleStatusView(views.APIView):
    """
    PATCH /api/delivery/toggle-status/
    Driver-only — flips is_online on the driver's own profile.
    When going offline, also sets is_available=False so they stop receiving tasks.
    """
    permission_classes = [IsAuthenticated, IsDriverRole]

    def patch(self, request):
        driver = request.user.delivery_driver
        driver.is_online = not driver.is_online
        if not driver.is_online:
            driver.is_available = False
            driver.current_status = 'OFFLINE'
        else:
            driver.is_available = True
            driver.current_status = 'AVAILABLE'
        driver.save(update_fields=['is_online', 'is_available', 'current_status', 'updated_at'])
        return Response({
            'is_online': driver.is_online,
            'is_available': driver.is_available,
            'current_status': driver.current_status,
        })


class DriverMeView(views.APIView):
    """
    GET  /api/delivery/drivers/me/   — driver fetches their own full profile
    PATCH /api/delivery/drivers/me/  — driver updates availability / online status
    Body: { "is_available": bool, "is_online": bool }  (either or both)
    """
    permission_classes = [IsAuthenticated, IsDriverUser]

    def _get_driver(self, user):
        try:
            return DeliveryDriver.objects.select_related('user').get(user=user)
        except DeliveryDriver.DoesNotExist:
            return None

    def get(self, request):
        driver = self._get_driver(request.user)
        if driver is None:
            return Response({'detail': 'No driver profile found.'}, status=status.HTTP_404_NOT_FOUND)
        return Response(DeliveryDriverSerializer(driver, context={'request': request}).data)

    def patch(self, request):
        driver = self._get_driver(request.user)
        if driver is None:
            return Response({'detail': 'No driver profile found.'}, status=status.HTTP_404_NOT_FOUND)

        data = request.data
        driver_fields = ['updated_at']
        user_fields = []

        # ── Availability / online toggle ──────────────────────────────
        if 'is_online' in data:
            driver.is_online = bool(data['is_online'])
            driver_fields.append('is_online')
            if not driver.is_online:
                driver.is_available = False
                driver.current_status = 'OFFLINE'
                driver_fields += ['is_available', 'current_status']
            elif 'is_available' not in data:
                driver.is_available = True
                driver.current_status = 'AVAILABLE'
                driver_fields += ['is_available', 'current_status']

        if 'is_available' in data:
            driver.is_available = bool(data['is_available'])
            if 'is_available' not in driver_fields:
                driver_fields.append('is_available')
            if 'current_status' not in driver_fields:
                if driver.is_available:
                    driver.is_online = True
                    driver.current_status = 'AVAILABLE'
                    driver_fields += ['is_online', 'current_status']
                else:
                    driver.current_status = 'OFFLINE'
                    driver_fields.append('current_status')

        # ── Profile fields ────────────────────────────────────────────
        if 'phone_number' in data:
            driver.phone_number = data['phone_number']
            driver_fields.append('phone_number')

        if 'vehicle_type' in data:
            driver.vehicle_type = data['vehicle_type']
            driver_fields.append('vehicle_type')

        if 'vehicle_plate' in data:
            driver.vehicle_plate = data['vehicle_plate']
            driver_fields.append('vehicle_plate')

        if 'name' in data:
            parts = str(data['name']).strip().split(None, 1)
            driver.user.first_name = parts[0]
            driver.user.last_name = parts[1] if len(parts) > 1 else ''
            user_fields += ['first_name', 'last_name']

        if 'first_name' in data:
            driver.user.first_name = data['first_name']
            if 'first_name' not in user_fields:
                user_fields.append('first_name')

        if 'last_name' in data:
            driver.user.last_name = data['last_name']
            if 'last_name' not in user_fields:
                user_fields.append('last_name')

        driver.save(update_fields=list(set(driver_fields)))
        if user_fields:
            driver.user.save(update_fields=list(set(user_fields)))

        return Response(DeliveryDriverSerializer(driver, context={'request': request}).data)


# ---------------------------------------------------------------------------
# Admin driver management endpoints
# ---------------------------------------------------------------------------

class AdminDriverListView(views.APIView):
    """
    GET  /api/admin/drivers/   — list every DeliveryDriver profile + user
                                  details + completed-order counts.
    POST /api/admin/drivers/   — onboard a new driver in one step. Creates
                                  a User with role=DRIVER and a linked
                                  DeliveryDriver profile. If `password` is
                                  omitted the response includes a generated
                                  one so the admin can share it.

    Both methods are admin-only.
    """
    permission_classes = [IsAuthenticated, IsAdminRole]

    def get(self, request):
        drivers = (
            DeliveryDriver.objects
            .select_related('user')
            .order_by('-is_online', '-is_available', 'user__first_name')
        )
        return Response(AdminDriverSerializer(drivers, many=True, context={'request': request}).data)

    def post(self, request):
        serializer = AdminDriverCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        driver = serializer.save()
        out = AdminDriverSerializer(driver, context={'request': request}).data
        # If the password was generated server-side, surface it ONCE so the
        # admin can hand it to the new driver. Subsequent retrievals never
        # echo it back.
        if getattr(driver, '_generated_password', None):
            out['generated_password'] = driver._generated_password
        return Response(out, status=status.HTTP_201_CREATED)


class VendorDriverRosterView(views.APIView):
    """
    GET /api/delivery/vendor-roster/
    Permissive list of every ACTIVE delivery driver visible to any logged-in
    vendor. Unlike `available-drivers/` (online + available only) and
    `find_nearby_drivers/` (radius + lat/lng required + Standard+ subscription),
    this endpoint shows the full active-driver roster regardless of online
    state or whether the driver has set their location.

    Rationale: vendors on the BASIC tier could not see ANY drivers because
    `find_nearby_drivers` is gated by both subscription AND coordinates. The
    roster view lets every vendor see who's available so they can decide
    whether the delivery system is useful before upgrading.
    """
    permission_classes = [IsAuthenticated]

    def get(self, request):
        drivers = (
            DeliveryDriver.objects
            .filter(is_active=True)
            .select_related('user')
            .order_by('-is_online', '-is_available', 'user__first_name')
        )
        return Response({
            'count': drivers.count(),
            'drivers': DriverProfileSerializer(drivers, many=True).data,
        })


class AdminDriverStatusView(views.APIView):
    """
    POST /api/admin/drivers/<id>/status/   ← admin frontend uses POST + {}
    PATCH /api/admin/drivers/<id>/status/  ← machine-friendly form

    Lets an admin suspend or reinstate a driver. When called with an empty
    body, flips `is_active` to its opposite — matches the existing admin UI
    where the "Suspend / Activate" button passes no payload. When `is_active`
    or `is_available` are explicitly set in the body, those values win.

    The response includes:
        is_active       — new active flag
        current_status  — derived OFFLINE/AVAILABLE for UI sync
        message         — human-readable summary the toast can show
    """
    permission_classes = [IsAuthenticated, IsAdminRole]

    def _apply(self, request, pk):
        driver = get_object_or_404(DeliveryDriver, pk=pk)
        update_fields = []

        if 'is_available' in request.data:
            driver.is_available = bool(request.data['is_available'])
            update_fields.append('is_available')

        if 'is_active' in request.data:
            driver.is_active = bool(request.data['is_active'])
            update_fields.append('is_active')

        # If neither flag was supplied, default to toggling is_active. This
        # keeps the existing admin UI's "Suspend / Activate" button working
        # without changes — it posts {} and expects the active flag to flip.
        if not update_fields:
            driver.is_active = not driver.is_active
            update_fields.append('is_active')

        # Suspending a driver should also drop them out of the dispatch pool
        # so they stop receiving assignments.
        if not driver.is_active:
            if driver.is_available:
                driver.is_available = False
                update_fields.append('is_available')
            if driver.is_online:
                driver.is_online = False
                update_fields.append('is_online')
            if driver.current_status != 'OFFLINE':
                driver.current_status = 'OFFLINE'
                update_fields.append('current_status')

        update_fields.append('updated_at')
        driver.save(update_fields=update_fields)

        return Response({
            **AdminDriverSerializer(driver).data,
            'message': (
                'Driver reactivated.' if driver.is_active else 'Driver suspended.'
            ),
        })

    def patch(self, request, pk):
        return self._apply(request, pk)

    def post(self, request, pk):
        return self._apply(request, pk)


class DeliveryDriverViewSet(viewsets.ModelViewSet):
    """
    ViewSet for managing delivery drivers.

    Permissions by action:
      list / retrieve — any authenticated user (vendors read the roster;
                        drivers see their own profile; admins see all)
      update_location / publish_location / accept_delivery / decline_delivery
                      — IsDeliveryDriver only (driver-role + active profile)
      create / update / partial_update / destroy
                      — IsDeliveryDriver (only drivers manage their own records)
    """
    serializer_class = DeliveryDriverSerializer
    permission_classes = [IsDeliveryDriver]

    def get_permissions(self):
        # Vendors must be able to read the driver roster to pick a driver
        # for assignment. Any authenticated user may list or retrieve.
        if self.action in ('list', 'retrieve'):
            return [IsAuthenticated()]
        return super().get_permissions()

    def get_queryset(self):
        qs = DeliveryDriver.objects.filter(is_active=True).select_related('user')
        params = self.request.query_params
        if 'available' in params:
            flag = params['available'].lower() in ('true', '1', 'yes')
            qs = qs.filter(is_available=flag)
        if 'is_online' in params:
            flag = params['is_online'].lower() in ('true', '1', 'yes')
            qs = qs.filter(is_online=flag)
        return qs

    def get_object(self):
        """Look up drivers by User.id (DriverProfileSerializer exposes user.id as `id`)."""
        queryset = self.get_queryset()
        try:
            user_pk = int(self.kwargs['pk'])
        except (ValueError, KeyError):
            raise Http404
        obj = get_object_or_404(queryset, user_id=user_pk)
        self.check_object_permissions(self.request, obj)
        return obj

    def list(self, request, *args, **kwargs):
        """
        GET /api/delivery/drivers/         — all active drivers
        GET /api/delivery/drivers/?available=true  — only available ones
        Returns DriverProfileSerializer shape so vendors get name/photo/vehicle/rating.
        """
        drivers = self.get_queryset()
        return Response(DriverProfileSerializer(drivers, many=True, context={'request': request}).data)

    def retrieve(self, request, *args, **kwargs):
        driver = self.get_object()
        return Response(DriverProfileSerializer(driver, context={'request': request}).data)

    @action(detail=False, methods=['post'])
    def update_location(self, request):
        """
        Update driver's current location
        POST /api/delivery/drivers/update_location/
        """
        serializer = UpdateDriverLocationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        lat = serializer.validated_data['latitude']
        lng = serializer.validated_data['longitude']
        driver = request.user.delivery_driver
        driver.update_location(latitude=lat, longitude=lng)
        DriverLocation.objects.create(driver=driver, latitude=lat, longitude=lng)
        return Response({
            'message': 'Location updated successfully',
            'latitude': float(lat),
            'longitude': float(lng),
            'last_location_update': driver.last_location_update,
        })

    @action(detail=True, methods=['post'], url_path='location')
    def publish_location(self, request, pk=None):
        """
        POST /api/delivery/drivers/{id}/location/
        {id} is the driver's User.id (consistent with DriverProfileSerializer).
        Body: { "latitude": float, "longitude": float }
        """
        try:
            driver = DeliveryDriver.objects.get(user_id=pk)
        except DeliveryDriver.DoesNotExist:
            return Response({'detail': 'Driver not found.'}, status=status.HTTP_404_NOT_FOUND)
        if driver.user_id != request.user.pk:
            return Response({'detail': 'Not authorized.'}, status=status.HTTP_403_FORBIDDEN)

        serializer = UpdateDriverLocationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        lat = serializer.validated_data['latitude']
        lng = serializer.validated_data['longitude']
        driver.update_location(latitude=lat, longitude=lng)
        DriverLocation.objects.create(driver=driver, latitude=lat, longitude=lng)
        return Response({
            'message': 'Location updated successfully',
            'latitude': float(lat),
            'longitude': float(lng),
            'last_location_update': driver.last_location_update,
        })

    @action(detail=False, methods=['get'])
    def available_drivers(self, request):
        """
        Get nearby available drivers based on coordinates
        Optional params: latitude, longitude, radius_km
        """
        latitude = request.query_params.get('latitude')
        longitude = request.query_params.get('longitude')
        radius_km = float(request.query_params.get('radius_km', 5))

        if not latitude or not longitude:
            return Response(
                {'error': 'latitude and longitude parameters required'},
                status=status.HTTP_400_BAD_REQUEST
            )

        available_drivers = DeliveryDriver.objects.filter(
            current_status='AVAILABLE',
            is_active=True
        )

        nearby_drivers = []
        for driver in available_drivers:
            if driver.latitude and driver.longitude:
                distance = driver.get_distance_to(float(latitude), float(longitude))
                if distance and distance <= radius_km:
                    nearby_drivers.append({
                        'driver': driver,
                        'distance': distance
                    })

        # Sort by distance
        nearby_drivers.sort(key=lambda x: x['distance'])

        # Add distance to driver object for serialization
        for item in nearby_drivers:
            item['driver']._distance = item['distance']

        serializer = DeliveryDriverSerializer(
            [item['driver'] for item in nearby_drivers],
            many=True,
            context={'request': request}
        )

        return Response(serializer.data)

    @action(detail=False, methods=['post'])
    def accept_delivery(self, request):
        """
        Driver accepts a delivery assignment
        """
        delivery_id = request.data.get('delivery_id')
        if not delivery_id:
            return Response(
                {'error': 'delivery_id required'},
                status=status.HTTP_400_BAD_REQUEST
            )

        delivery = get_object_or_404(Delivery, id=delivery_id, status='REQUESTED')
        driver = request.user.delivery_driver

        # Assign driver to delivery
        delivery.assign_driver(driver)

        # Calculate estimated pickup time (10 minutes from now based on distance)
        if delivery.estimated_distance:
            pickup_minutes = max(10, int(float(delivery.estimated_distance) * 2))
        else:
            pickup_minutes = 15

        delivery.estimated_pickup_time = timezone.now() + timedelta(minutes=pickup_minutes)
        delivery.estimated_delivery_time = delivery.estimated_pickup_time + timedelta(minutes=20)
        delivery.save()

        return Response(
            DeliverySerializer(delivery, context={'request': request}).data,
            status=status.HTTP_201_CREATED,
        )

    @action(detail=False, methods=['post'], url_path='decline-delivery')
    def decline_delivery(self, request):
        """
        Driver declines a delivery.

        POST /api/delivery/drivers/decline-delivery/
        Body: { "delivery_id": <int> }

        If the delivery is still REQUESTED, the driver simply walks away (no
        state change needed).  If it was ASSIGNED to this driver, the delivery
        is reset to REQUESTED so another driver can be dispatched, and the
        driver's status returns to AVAILABLE.
        """
        delivery_id = request.data.get('delivery_id')
        if not delivery_id:
            return Response(
                {'error': 'delivery_id required'},
                status=status.HTTP_400_BAD_REQUEST
            )

        delivery = get_object_or_404(
            Delivery, id=delivery_id, status__in=['REQUESTED', 'ASSIGNED']
        )
        driver = request.user.delivery_driver

        if delivery.status == 'ASSIGNED':
            if delivery.driver_id != driver.id:
                return Response(
                    {'error': 'You are not the assigned driver for this delivery'},
                    status=status.HTTP_403_FORBIDDEN
                )
            delivery.driver = None
            delivery.status = 'REQUESTED'
            delivery.assigned_at = None
            delivery.save(update_fields=['driver', 'status', 'assigned_at', 'updated_at'])
            driver.current_status = 'AVAILABLE'
            driver.is_available = True
            driver.save(update_fields=['current_status', 'is_available', 'updated_at'])

        return Response({'message': 'Delivery declined', 'delivery_id': delivery.id})


class DeliveryViewSet(viewsets.ModelViewSet):
    """
    ViewSet for managing deliveries.

    Role routing (permission + queryset):
      DRIVER  → IsVendorOrDriverOrAdmin passes; get_queryset returns only
                deliveries assigned to that driver (200 [] when none)
      VENDOR  → same permission gate; get_queryset returns vendor's deliveries
      ADMIN   → all deliveries
      other   → 403

    Vendor-only write actions (request_delivery, assign_driver, etc.) are
    further gated by IsVendor so drivers can't create or assign deliveries.
    Driver-only actions (accept/decline/pickup/complete) are gated by IsDriverRole.
    """
    serializer_class = DeliverySerializer
    permission_classes = [IsAuthenticated, IsVendorOrDriverOrAdmin]

    # Actions that only vendors may call
    _VENDOR_ONLY_ACTIONS = {'request_delivery', 'find_nearby_drivers', 'assign_driver',
                            'update_status', 'dashboard'}
    # Actions that only drivers may call
    _DRIVER_ONLY_ACTIONS = {'accept', 'decline', 'pickup', 'complete'}
    # Actions that only admins may call
    _ADMIN_ONLY_ACTIONS = {'destroy'}

    def get_permissions(self):
        if self.action in self._ADMIN_ONLY_ACTIONS:
            return [IsAuthenticated(), IsAdminRole()]
        # list/retrieve: open to any authenticated user — get_queryset() scopes by role.
        # Drivers (even unapproved) must be able to see their own delivery list.
        if self.action in ('list', 'retrieve'):
            return [IsAuthenticated()]
        if self.action in ('tracking_details', 'confirm'):
            return [IsAuthenticated()]
        if self.action in self._VENDOR_ONLY_ACTIONS:
            return [IsAuthenticated(), IsVendor()]
        if self.action in self._DRIVER_ONLY_ACTIONS:
            return [IsAuthenticated(), IsDriverRole()]
        return super().get_permissions()

    def get_queryset(self):
        user = self.request.user
        is_admin = user.is_superuser or getattr(user, 'role', '').upper() == 'ADMIN'
        is_driver = getattr(user, 'role', '').upper() == 'DRIVER'

        _base = Delivery.objects.select_related(
            'driver__user', 'vendor__district', 'vendor__sector', 'order', 'order__customer'
        ).prefetch_related(
            'order__order_items__product__images'
        )
        if is_admin:
            qs = _base.all()
        elif is_driver:
            qs = _base.filter(driver__user=user)
        elif hasattr(user, 'vendor_profile'):
            qs = _base.filter(vendor=user.vendor_profile)
        else:
            # Customers see deliveries for their own orders
            qs = _base.filter(order__customer=user)

        order_id = self.request.query_params.get('order')
        if order_id:
            try:
                qs = qs.filter(order_id=int(order_id))
            except (ValueError, TypeError):
                qs = Delivery.objects.none()
        return qs

    @action(detail=False, methods=['post'])
    def request_delivery(self, request):
        """
        Vendor requests delivery for an order
        """
        serializer = DeliveryRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        order = get_object_or_404(Order, id=serializer.validated_data['order_id'])

        try:
            vendor = request.user.vendor_profile
        except Exception:
            return Response(
                {'detail': 'Vendor profile not found. Contact support.'},
                status=status.HTTP_403_FORBIDDEN,
            )

        # Idempotent — return the existing delivery row if one already exists.
        existing = Delivery.objects.select_related('driver__user').filter(order=order).first()
        if existing:
            return Response(
                DeliverySerializer(existing, context={'request': request}).data,
                status=status.HTTP_200_OK,
            )

        vip_tier = get_vip_tier(request.user)
        search_radius = get_search_radius(vip_tier)

        # Pickup (store) coordinates — the point the driver navigates to first.
        # Priority: the vendor's saved shop pin (authoritative) → the live GPS
        # override sent in the request body (fallback when no pin) → None.
        # Stored so both the driver and the customer can plot the store on the
        # live tracking map.
        pickup_lat = (
            getattr(vendor, 'latitude', None)
            or serializer.validated_data.get('pickup_latitude')
        )
        pickup_lng = (
            getattr(vendor, 'longitude', None)
            or serializer.validated_data.get('pickup_longitude')
        )

        delivery = Delivery.objects.create(
            order=order,
            vendor=vendor,
            pickup_address=getattr(vendor, 'address', '') or '',
            delivery_address=getattr(order, 'shipping_address', '') or '',
            delivery_latitude=(
                serializer.validated_data.get('delivery_latitude')
                or getattr(order, 'destination_latitude', None)
                or 0
            ),
            delivery_longitude=(
                serializer.validated_data.get('delivery_longitude')
                or getattr(order, 'destination_longitude', None)
                or 0
            ),
            pickup_latitude=pickup_lat,
            pickup_longitude=pickup_lng,
            status='REQUESTED',
            search_radius_km=search_radius,
            delivery_cost=1000,
        )

        return Response(
            DeliverySerializer(delivery, context={'request': request}).data,
            status=status.HTTP_201_CREATED,
        )

    @action(detail=False, methods=['post'])
    def find_nearby_drivers(self, request):
        """
        Find nearby available drivers for vendor's location
        """
        serializer = NearbyDriversSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        vendor = request.user.vendor_profile
        vip_tier = get_vip_tier(request.user)
        search_radius = get_search_radius(vip_tier)

        # Get nearby available drivers
        available_drivers = DeliveryDriver.objects.filter(
            current_status='AVAILABLE',
            is_active=True
        )

        nearby_drivers = []
        for driver in available_drivers:
            if driver.latitude and driver.longitude:
                distance = driver.get_distance_to(
                    float(serializer.validated_data['latitude']),
                    float(serializer.validated_data['longitude'])
                )
                if distance and distance <= search_radius:
                    nearby_drivers.append({
                        'driver': driver,
                        'distance': round(distance, 2)
                    })

        # Sort by distance
        nearby_drivers.sort(key=lambda x: x['distance'])

        response_data = []
        for item in nearby_drivers:
            driver_data = DeliveryDriverSerializer(item['driver'], context={'request': request}).data
            driver_data['distance'] = item['distance']
            response_data.append(driver_data)

        return Response({
            'count': len(response_data),
            'vip_tier': vip_tier,
            'search_radius_km': search_radius,
            'drivers': response_data
        })

    @action(detail=True, methods=['post'])
    def assign_driver(self, request, pk=None):
        """
        Manually assign a driver to a delivery.

        Open to every approved vendor — the older tier check was removed so
        delivery isn't paywalled behind a VIP / Premium subscription.
        """
        delivery = self.get_object()
        # Accept both 'driver_id' and 'driver' keys (Flutter sends 'driver' = User.id)
        driver_user_id = request.data.get('driver') or request.data.get('driver_id')

        if not driver_user_id:
            return Response(
                {'detail': 'driver (User.id) is required'},
                status=status.HTTP_400_BAD_REQUEST
            )

        # Look up DeliveryDriver by the driver's User.id (consistent with roster `id`)
        driver = get_object_or_404(DeliveryDriver, user_id=driver_user_id, is_active=True)

        # A driver may only hold one active delivery at a time. Reject the
        # assignment if they're already busy on a *different* order that hasn't
        # been delivered/cancelled yet — they stay taken until it completes.
        ACTIVE = ['ASSIGNED', 'PICKED_UP', 'ON_THE_WAY']
        busy_on = (
            Delivery.objects
            .filter(driver=driver, status__in=ACTIVE)
            .exclude(pk=delivery.pk)
            .first()
        )
        if busy_on:
            return Response(
                {'detail': f'{driver.user.get_full_name() or driver.user.username} '
                           f'is already on delivery for order #{busy_on.order_id}. '
                           f'Pick another driver or wait until it is delivered.'},
                status=status.HTTP_409_CONFLICT,
            )

        delivery.assign_driver(driver)

        # Notify driver
        self._notify(
            driver.user,
            'New delivery assigned',
            f'You have been assigned a delivery for order #{delivery.order_id}.',
            f'/driver/deliveries/{delivery.id}',
        )

        return Response(DeliverySerializer(delivery, context={'request': request}).data)

    @action(detail=True, methods=['post'])
    def update_status(self, request, pk=None):
        delivery = self.get_object()
        serializer = UpdateDeliveryStatusSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        delivery.update_status(serializer.validated_data['status'])
        return Response(DeliverySerializer(delivery, context={'request': request}).data)

    def _notify(self, recipient, title, message, link=''):
        if recipient:
            Notification.objects.create(
                recipient=recipient,
                notification_type='ORDER_UPDATE',
                title=title,
                message=message,
                link=link,
            )

    @action(detail=True, methods=['post'])
    def accept(self, request, pk=None):
        """
        POST /api/delivery/deliveries/{id}/accept/ — driver accepts a delivery.

        Handles two cases:
          REQUESTED  → driver self-assigns (normal flow)
          ASSIGNED   → vendor pre-assigned this driver; accept is idempotent
                       (returns 200 with current delivery, no state change)
        """
        delivery = get_object_or_404(Delivery, pk=pk)
        try:
            driver = request.user.delivery_driver
        except Exception:
            return Response({'detail': 'Driver profile not found.'}, status=status.HTTP_403_FORBIDDEN)

        if delivery.status == 'ASSIGNED':
            if delivery.driver_id != driver.id:
                return Response(
                    {'detail': 'This delivery was pre-assigned to a different driver.'},
                    status=status.HTTP_403_FORBIDDEN,
                )
            # Already assigned to this driver — idempotent accept
            return Response(
                DeliverySerializer(delivery, context={'request': request}).data,
                status=status.HTTP_200_OK,
            )

        if delivery.status != 'REQUESTED':
            return Response(
                {'detail': f'Cannot accept a delivery with status {delivery.status}.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        delivery.assign_driver(driver)
        if delivery.estimated_distance:
            pickup_min = max(10, int(float(delivery.estimated_distance) * 2))
        else:
            pickup_min = 15
        delivery.estimated_pickup_time = timezone.now() + timedelta(minutes=pickup_min)
        delivery.estimated_delivery_time = delivery.estimated_pickup_time + timedelta(minutes=20)
        delivery.save(update_fields=['estimated_pickup_time', 'estimated_delivery_time'])
        driver_name = driver.user.get_full_name() or driver.user.username
        self._notify(
            delivery.order.customer,
            'Driver assigned',
            f'{driver_name} is on the way to pick up your order.',
            f'/orders/{delivery.order_id}',
        )
        self._notify(
            delivery.vendor.user if delivery.vendor else None,
            'Driver accepted',
            f'{driver_name} accepted delivery for order #{delivery.order_id}.',
            f'/dashboard/vendor/orders/{delivery.order_id}',
        )
        return Response(
            DeliverySerializer(delivery, context={'request': request}).data,
            status=status.HTTP_200_OK,
        )

    @action(detail=True, methods=['post'])
    def decline(self, request, pk=None):
        """POST /api/delivery/deliveries/{id}/decline/ — driver declines."""
        delivery = get_object_or_404(Delivery, pk=pk, status__in=['REQUESTED', 'ASSIGNED'])
        try:
            driver = request.user.delivery_driver
        except Exception:
            return Response({'detail': 'Driver profile not found.'}, status=status.HTTP_403_FORBIDDEN)
        if delivery.status == 'ASSIGNED':
            if delivery.driver_id != driver.id:
                return Response({'detail': 'You are not the assigned driver.'}, status=status.HTTP_403_FORBIDDEN)
            delivery.driver = None
            delivery.status = 'REQUESTED'
            delivery.assigned_at = None
            delivery.save(update_fields=['driver', 'status', 'assigned_at', 'updated_at'])
            driver.current_status = 'AVAILABLE'
            driver.is_available = True
            driver.save(update_fields=['current_status', 'is_available', 'updated_at'])
        return Response({'message': 'Delivery declined.', 'delivery_id': delivery.id})

    @action(detail=True, methods=['post'])
    def pickup(self, request, pk=None):
        """POST /api/delivery/deliveries/{id}/pickup/ — driver has collected the package."""
        delivery = get_object_or_404(Delivery, pk=pk)
        try:
            driver = request.user.delivery_driver
        except Exception:
            return Response({'detail': 'Driver profile not found.'}, status=status.HTTP_403_FORBIDDEN)
        if delivery.driver_id != driver.id:
            return Response({'detail': 'Not the assigned driver.'}, status=status.HTTP_403_FORBIDDEN)
        if delivery.status != 'ASSIGNED':
            return Response({'detail': f'Cannot transition from {delivery.status} to PICKED_UP.'}, status=status.HTTP_400_BAD_REQUEST)
        delivery.update_status('PICKED_UP')
        customer = delivery.order.customer
        self._notify(
            customer,
            'Package picked up',
            f'Your order is on the way! Driver: {driver.user.get_full_name()}.',
            f'/orders/{delivery.order_id}',
        )
        return Response(DeliverySerializer(delivery, context={'request': request}).data)

    @action(detail=True, methods=['post'])
    def complete(self, request, pk=None):
        """POST /api/delivery/deliveries/{id}/complete/ — driver marks delivered."""
        delivery = get_object_or_404(Delivery, pk=pk)
        try:
            driver = request.user.delivery_driver
        except Exception:
            return Response({'detail': 'Driver profile not found.'}, status=status.HTTP_403_FORBIDDEN)
        if delivery.driver_id != driver.id:
            return Response({'detail': 'Not the assigned driver.'}, status=status.HTTP_403_FORBIDDEN)
        if delivery.status not in ('PICKED_UP', 'ON_THE_WAY', 'ASSIGNED'):
            return Response({'detail': f'Cannot complete a delivery with status {delivery.status}.'}, status=status.HTTP_400_BAD_REQUEST)
        delivery.update_status('DELIVERED')
        customer = delivery.order.customer
        self._notify(
            customer,
            'Order delivered',
            'Your order has been delivered. Thank you for shopping on Icyuzi!',
            f'/orders/{delivery.order_id}',
        )
        return Response(DeliverySerializer(delivery, context={'request': request}).data)

    @action(detail=True, methods=['post'])
    def confirm(self, request, pk=None):
        """
        POST /api/delivery/deliveries/{id}/confirm/

        Customer confirms they received the package.  Access is restricted to
        the customer who placed the order (checked via order__customer lookup —
        not the viewset queryset, which doesn't include customer scope).

        Allowed from any in-progress status (ASSIGNED, PICKED_UP, ON_THE_WAY)
        as well as DELIVERED (idempotent — re-confirming is fine).  Sets status
        to DELIVERED if not already there.

        No `CONFIRMED` status is added to avoid a migration; `DELIVERED` is the
        terminal state for successful deliveries.
        """
        delivery = get_object_or_404(
            Delivery.objects.select_related('order__customer', 'driver__user', 'vendor__user'),
            pk=pk,
            order__customer=request.user,
        )
        confirmable = ('ASSIGNED', 'PICKED_UP', 'ON_THE_WAY', 'DELIVERED')
        if delivery.status not in confirmable:
            return Response(
                {'detail': f'Cannot confirm a delivery with status {delivery.status}.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if delivery.status != 'DELIVERED':
            delivery.update_status('DELIVERED')
        self._notify(
            delivery.vendor.user if delivery.vendor else None,
            'Customer confirmed receipt',
            f'Customer confirmed receipt for order #{delivery.order_id}.',
            f'/dashboard/vendor/orders/{delivery.order_id}',
        )
        return Response(DeliverySerializer(delivery, context={'request': request}).data)

    @action(detail=True, methods=['get'])
    def tracking_details(self, request, pk=None):
        """
        Get detailed tracking information for a delivery.

        Access: the assigned driver, vendor who owns the delivery, customer who
        placed the order, or admin. Customers poll this for the live driver
        location (every 5 s); the assigned driver polls it to keep the store +
        customer pins on their navigation map fresh.
        """
        user = request.user
        is_admin = user.is_superuser or getattr(user, 'role', '').upper() == 'ADMIN'
        is_driver = getattr(user, 'role', '').upper() == 'DRIVER'
        is_vendor = hasattr(user, 'vendor_profile')

        qs = Delivery.objects.select_related('driver__user', 'order__customer', 'vendor__district', 'vendor__sector')
        if is_admin:
            delivery = get_object_or_404(qs, pk=pk)
        elif is_driver:
            # Driver: must be the one assigned to this delivery
            delivery = get_object_or_404(qs, pk=pk, driver__user=user)
        elif is_vendor:
            delivery = get_object_or_404(qs, pk=pk, vendor=user.vendor_profile)
        else:
            # Customer: must own the order
            delivery = get_object_or_404(qs, pk=pk, order__customer=user)

        order = delivery.order
        if order.customer:
            customer_name = order.customer.get_full_name() or order.customer.username
            customer_phone = order.customer.phone_number or ''
        else:
            customer_name = order.guest_name
            customer_phone = order.guest_phone

        from .serializers import DeliveryItemSerializer

        delivery_cost_str = str(delivery.delivery_cost)
        dest_lat = float(delivery.delivery_latitude) if delivery.delivery_latitude else None
        dest_lng = float(delivery.delivery_longitude) if delivery.delivery_longitude else None

        # Pickup (store) point the driver collects items from. Fall back to the
        # vendor's saved shop pin if this delivery row predates the pin being set.
        vendor = delivery.vendor
        pickup_lat = delivery.pickup_latitude or getattr(vendor, 'latitude', None)
        pickup_lng = delivery.pickup_longitude or getattr(vendor, 'longitude', None)
        pickup_lat = float(pickup_lat) if pickup_lat else None
        pickup_lng = float(pickup_lng) if pickup_lng else None

        order_items = order.order_items.select_related('product').prefetch_related('product__images')
        items_data = DeliveryItemSerializer(
            order_items, many=True, context={'request': request}
        ).data

        tracking_data = {
            'id': delivery.id,
            'delivery_id': delivery.id,
            'order': order.id,
            'status': delivery.status,
            'pickup_address': delivery.pickup_address,
            'pickup_name': getattr(vendor, 'shop_name', '') or '',
            'pickup_latitude': pickup_lat,
            'pickup_longitude': pickup_lng,
            'delivery_address': delivery.delivery_address,
            'delivery_latitude': dest_lat,
            'delivery_longitude': dest_lng,
            'destination_latitude': dest_lat,
            'destination_longitude': dest_lng,
            'delivery_cost': delivery_cost_str,
            'fee': delivery_cost_str,
            'delivered_at': delivery.delivered_at,
            'customer_name': customer_name,
            'customer_phone': customer_phone,
            'items': items_data,
            'driver': None,
            'driver_latitude': None,
            'driver_longitude': None,
            'estimated_pickup': delivery.estimated_pickup_time,
            'estimated_delivery': delivery.estimated_delivery_time,
            'current_distance_to_driver': None,
            'location_history': [],
        }

        if delivery.driver:
            drv = delivery.driver
            drv_lat = float(drv.latitude) if drv.latitude else None
            drv_lng = float(drv.longitude) if drv.longitude else None
            tracking_data['driver'] = {
                'id': drv.user_id,      # User.id — consistent with roster
                'name': drv.user.get_full_name(),
                'phone': drv.phone_number,
                'phone_number': drv.phone_number,
                'photo': None,
                'vehicle_type': drv.vehicle_type,
                'vehicle': drv.vehicle_type,
                'vehicle_plate': drv.vehicle_plate,
                'latitude': drv_lat,
                'longitude': drv_lng,
                'rating': float(drv.average_rating),
            }
            tracking_data['driver_latitude'] = drv_lat
            tracking_data['driver_longitude'] = drv_lng
            tracking_data['current_distance_to_driver'] = delivery.get_distance_to_driver()

            history = DriverLocation.objects.filter(
                driver=drv,
                timestamp__gte=timezone.now() - timedelta(minutes=30)
            ).order_by('timestamp')

            tracking_data['location_history'] = [
                {
                    'latitude': float(loc.latitude),
                    'longitude': float(loc.longitude),
                    'timestamp': loc.timestamp.isoformat(),
                }
                for loc in history
            ]

        return Response(tracking_data)


class DeliveryRatingViewSet(viewsets.ModelViewSet):
    """
    ViewSet for rating deliveries and drivers
    """
    serializer_class = DeliveryRatingSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        """
        Return ratings for current user (if they're the customer)
        """
        return DeliveryRating.objects.all()

    def create(self, request, *args, **kwargs):
        """
        Create a rating for a delivery
        """
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        delivery = serializer.validated_data['delivery']

        # Check if delivery is actually completed
        if delivery.status != 'DELIVERED':
            return Response(
                {'error': 'Can only rate completed deliveries'},
                status=status.HTTP_400_BAD_REQUEST
            )

        # Check if rating already exists
        if DeliveryRating.objects.filter(delivery=delivery).exists():
            return Response(
                {'error': 'This delivery has already been rated'},
                status=status.HTTP_400_BAD_REQUEST
            )

        self.perform_create(serializer)
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)


class DeliveryDashboardView(views.APIView):
    """
    Dashboard view for vendor delivery analytics.

    Open to every approved vendor — the old Premium-only gate was dropped
    so delivery analytics aren't paywalled behind a paid subscription tier.
    """
    permission_classes = [IsAuthenticated, IsVendor]

    def get(self, request):
        """
        Get delivery dashboard analytics
        """
        vendor = request.user.vendor_profile
        
        # Get deliveries for this month
        start_of_month = timezone.now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        
        deliveries = Delivery.objects.filter(
            vendor=vendor,
            created_at__gte=start_of_month
        )

        dashboard_data = {
            'total_deliveries': deliveries.count(),
            'completed_deliveries': deliveries.filter(status='DELIVERED').count(),
            'pending_deliveries': deliveries.filter(status__in=['REQUESTED', 'ASSIGNED']).count(),
            'in_transit_deliveries': deliveries.filter(status='ON_THE_WAY').count(),
            'total_delivery_cost': sum(
                float(d.delivery_cost) for d in deliveries
            ),
            'average_delivery_time': None,
            'top_drivers': []
        }

        # Calculate average delivery time
        completed_with_times = deliveries.filter(
            status='DELIVERED',
            delivered_at__isnull=False,
            assigned_at__isnull=False
        )
        
        if completed_with_times.count() > 0:
            total_time = sum([
                (d.delivered_at - d.assigned_at).total_seconds()
                for d in completed_with_times
            ])
            average_seconds = total_time / completed_with_times.count()
            dashboard_data['average_delivery_time'] = int(average_seconds / 60)  # In minutes

        # Get top drivers by delivery count
        from django.db.models import Count
        top_drivers = deliveries.values('driver').annotate(
            count=Count('id')
        ).order_by('-count')[:5]

        for driver_data in top_drivers:
            if driver_data['driver']:
                driver = DeliveryDriver.objects.get(id=driver_data['driver'])
                dashboard_data['top_drivers'].append({
                    'name': driver.user.get_full_name(),
                    'deliveries': driver_data['count'],
                    'rating': float(driver.average_rating)
                })

        return Response(dashboard_data)
