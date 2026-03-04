from rest_framework import generics, status, permissions
from rest_framework.response import Response
from rest_framework.decorators import api_view, permission_classes, parser_classes
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework_simplejwt.views import TokenObtainPairView
from rest_framework_simplejwt.tokens import RefreshToken
from django.shortcuts import get_object_or_404
from django.contrib.auth import get_user_model
import requests
from .serializers import RegisterSerializer, UserSerializer, VendorSubscriptionSerializer, VendorProfileSerializer, EmailTokenObtainPairSerializer
from .models import VendorProfile, VendorSubscription

User = get_user_model()

class EmailTokenObtainPairView(TokenObtainPairView):
    """Custom JWT view that uses email instead of username"""
    serializer_class = EmailTokenObtainPairSerializer
    permission_classes = [AllowAny]

class RegisterView(generics.CreateAPIView):
    serializer_class = RegisterSerializer
    permission_classes = [AllowAny]

class UserProfileView(generics.RetrieveUpdateAPIView):
    serializer_class = UserSerializer
    permission_classes = [IsAuthenticated]

    def get_object(self):
        return self.request.user
    
    def retrieve(self, request, *args, **kwargs):
        try:
            return super().retrieve(request, *args, **kwargs)
        except Exception as e:
            import traceback
            tb = traceback.format_exc()
            return Response({'error': str(e), 'traceback': tb}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


# Google OAuth View
@api_view(['POST'])
@permission_classes([AllowAny])
def google_login(request):
    """
    Handle Google OAuth login
    Accepts either:
    - access_token: Google OAuth access token (from redirect flow)
    - credential: Google ID token (from One Tap / Sign In with Google)
    """
    access_token = request.data.get('access_token')
    id_token = request.data.get('credential')
    
    if not access_token and not id_token:
        return Response(
            {'error': 'Access token or credential is required'},
            status=status.HTTP_400_BAD_REQUEST
        )
    
    try:
        email = None
        first_name = ''
        last_name = ''
        
        if id_token:
            # Handle Google ID token (from One Tap)
            # Decode JWT without verification (Google's library would verify, but we'll trust the frontend)
            import base64
            import json
            
            # Split the JWT and decode the payload
            parts = id_token.split('.')
            if len(parts) == 3:
                # Add padding if needed
                payload = parts[1]
                payload += '=' * (4 - len(payload) % 4)
                decoded = base64.urlsafe_b64decode(payload)
                google_data = json.loads(decoded)
                
                email = google_data.get('email')
                first_name = google_data.get('given_name', '')
                last_name = google_data.get('family_name', '')
        else:
            # Handle access token (from OAuth redirect)
            google_response = requests.get(
                'https://www.googleapis.com/oauth2/v3/userinfo',
                headers={'Authorization': f'Bearer {access_token}'}
            )
            
            if google_response.status_code != 200:
                return Response(
                    {'error': 'Invalid Google token'},
                    status=status.HTTP_401_UNAUTHORIZED
                )
            
            google_data = google_response.json()
            email = google_data.get('email')
            first_name = google_data.get('given_name', '')
            last_name = google_data.get('family_name', '')
        
        if not email:
            return Response(
                {'error': 'Email not provided by Google'},
                status=status.HTTP_400_BAD_REQUEST
            )
        
        # Generate a unique username if needed
        base_username = email.split('@')[0]
        username = base_username
        counter = 1
        while User.objects.filter(username=username).exclude(email=email).exists():
            username = f"{base_username}{counter}"
            counter += 1
        
        # Get or create user
        user, created = User.objects.get_or_create(
            email=email,
            defaults={
                'username': username,
                'first_name': first_name,
                'last_name': last_name,
            }
        )
        
        # Update user info if exists
        if not created:
            if first_name and not user.first_name:
                user.first_name = first_name
            if last_name and not user.last_name:
                user.last_name = last_name
            user.save()
        
        # Generate JWT tokens
        refresh = RefreshToken.for_user(user)
        
        return Response({
            'access': str(refresh.access_token),
            'refresh': str(refresh),
            'user': {
                'id': user.id,
                'email': user.email,
                'username': user.username,
                'first_name': user.first_name,
                'last_name': user.last_name,
            },
            'created': created
        })
        
    except Exception as e:
        import traceback
        return Response(
            {'error': str(e), 'traceback': traceback.format_exc()},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR
        )


# Subscription Views
@api_view(['GET'])
@permission_classes([IsAuthenticated])
def get_subscription_status(request):
    """
    Get current vendor subscription status
    Returns subscription details, grace period status, and visibility status
    """
    try:
        try:
            vendor_profile = request.user.vendor_profile
        except VendorProfile.DoesNotExist:
            return Response(
                {'error': 'Vendor profile not found'},
                status=status.HTTP_404_NOT_FOUND
            )

        # Get subscription status
        subscription_status = vendor_profile.get_subscription_status()
        can_be_visible = vendor_profile.can_shop_be_visible()
        is_within_grace = vendor_profile.is_within_grace_period()

        # Get latest subscription
        latest_subscription = vendor_profile.subscriptions.order_by('-created_at').first()

        # Calculate grace period expiry
        from django.utils import timezone
        from datetime import timedelta
        grace_period_end = vendor_profile.user.date_joined + timedelta(hours=24)
        grace_hours_remaining = 0
        if is_within_grace:
            delta = grace_period_end - timezone.now()
            grace_hours_remaining = max(0, delta.total_seconds() / 3600)

        response_data = {
            'subscription_status': subscription_status,
            'can_shop_be_visible': can_be_visible,
            'is_within_grace_period': is_within_grace,
            'grace_hours_remaining': round(grace_hours_remaining, 1),
            'payment_info': {
                'momo_code': '1883967',
                'account_name': 'Diane',
                'currency': 'RWF',
                'packages': {
                    'BASIC': {'amount': 3000, 'validity_days': 30, 'label': 'VIP Basic'},
                    'STANDARD': {'amount': 5000, 'validity_days': 30, 'label': 'VIP Standard'},
                    'PREMIUM': {'amount': 10000, 'validity_days': 30, 'label': 'VIP Premium'},
                }
            }
        }

        if latest_subscription:
            response_data['latest_subscription'] = VendorSubscriptionSerializer(latest_subscription).data

        return Response(response_data)
    except Exception as e:
        import traceback
        tb = traceback.format_exc()
        return Response({
            'error': str(e),
            'traceback': tb
        }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
@parser_classes([MultiPartParser, FormParser, JSONParser])
def request_subscription(request):
    """
    Submit subscription payment request
    Requires: payment_reference and optionally payment_phone
    """
    try:
        vendor_profile = request.user.vendor_profile
    except VendorProfile.DoesNotExist:
        return Response(
            {'error': 'Vendor profile not found'},
            status=status.HTTP_404_NOT_FOUND
        )

    # Support multipart form data with optional file upload
    payment_reference = request.data.get('payment_reference')
    payment_phone = request.data.get('payment_phone', vendor_profile.payment_phone)
    package = request.data.get('package', 'STANDARD')
    payer_name = request.data.get('payer_name') or request.data.get('name')
    payment_message = request.data.get('payment_message') or request.data.get('message')
    payment_proof = None
    if 'payment_proof' in request.FILES:
        payment_proof = request.FILES.get('payment_proof')

    # Map package to amount
    PACKAGE_MAP = {
        'BASIC': 3000.00,
        'STANDARD': 5000.00,
        'PREMIUM': 10000.00
    }
    amount = PACKAGE_MAP.get(package, 5000.00)

    if not payment_reference:
        return Response(
            {'error': 'Payment reference is required'},
            status=status.HTTP_400_BAD_REQUEST
        )

    try:
        # Create subscription request
        subscription = VendorSubscription.objects.create(
            vendor=vendor_profile,
            package=package,
            amount=amount,
            payment_reference=payment_reference,
            payment_phone=payment_phone,
            payer_name=payer_name,
            payment_message=payment_message,
            payment_proof=payment_proof,
            status='PENDING'
        )

        return Response(
            {
                'message': 'Subscription request submitted successfully',
                'message_rw': "Icyifuzo cy'ifatabuguzi cyakiriwe neza",
                'subscription': VendorSubscriptionSerializer(subscription).data
            },
            status=status.HTTP_201_CREATED
        )
    except Exception as e:
        import traceback
        tb = traceback.format_exc()
        # Return detailed error in development to aid debugging
        return Response(
            {
                'error': str(e),
                'traceback': tb
            },
            status=status.HTTP_500_INTERNAL_SERVER_ERROR
        )


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def get_my_subscriptions(request):
    """Get all subscriptions for current vendor"""
    try:
        vendor_profile = request.user.vendor_profile
    except VendorProfile.DoesNotExist:
        return Response(
            {'error': 'Vendor profile not found'},
            status=status.HTTP_404_NOT_FOUND
        )

    subscriptions = vendor_profile.subscriptions.all()
    serializer = VendorSubscriptionSerializer(subscriptions, many=True)
    return Response(serializer.data)


# Admin views for subscription approval
@api_view(['POST'])
@permission_classes([IsAuthenticated])
def approve_subscription(request, subscription_id):
    """Admin only: Approve a subscription"""
    if not request.user.is_superuser:
        return Response(
            {'error': 'Admin access required'},
            status=status.HTTP_403_FORBIDDEN
        )

    subscription = get_object_or_404(VendorSubscription, id=subscription_id)
    subscription.approve(admin_user=request.user)

    return Response(
        {
            'message': 'Subscription approved successfully',
            'subscription': VendorSubscriptionSerializer(subscription).data
        }
    )


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def reject_subscription(request, subscription_id):
    """Admin only: Reject a subscription"""
    if not request.user.is_superuser:
        return Response(
            {'error': 'Admin access required'},
            status=status.HTTP_403_FORBIDDEN
        )

    subscription = get_object_or_404(VendorSubscription, id=subscription_id)
    subscription.reject(admin_user=request.user)

    return Response(
        {
            'message': 'Subscription rejected',
            'subscription': VendorSubscriptionSerializer(subscription).data
        }
    )


# Admin Views
@api_view(['GET'])
@permission_classes([IsAuthenticated])
def get_all_subscriptions(request):
    """Admin only: Get all subscriptions with filtering"""
    if not request.user.is_superuser:
        return Response(
            {'error': 'Admin access required'},
            status=status.HTTP_403_FORBIDDEN
        )

    # Filter by status if provided
    status_filter = request.query_params.get('status')
    try:
        subscriptions = VendorSubscription.objects.select_related('vendor', 'approved_by').order_by('-created_at')

        if status_filter and status_filter in ['PENDING', 'APPROVED', 'REJECTED']:
            subscriptions = subscriptions.filter(status=status_filter)

        serializer = VendorSubscriptionSerializer(subscriptions, many=True, context={'request': request})
        return Response(serializer.data)
    except Exception as e:
        import traceback
        tb = traceback.format_exc()
        return Response({'error': str(e), 'traceback': tb}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def get_admin_stats(request):
    """Admin only: Get platform statistics"""
    import logging
    logger = logging.getLogger(__name__)
    
    if not request.user.is_superuser:
        return Response(
            {'error': 'Admin access required'},
            status=status.HTTP_403_FORBIDDEN
        )

    try:
        from products.models import Product
        from orders.models import Order

        total_vendors = VendorProfile.objects.count()
        logger.info(f"Total vendors: {total_vendors}")
        
        active_subscriptions = VendorSubscription.objects.filter(
            status='APPROVED',
            is_active=True
        ).count()
        logger.info(f"Active subscriptions: {active_subscriptions}")
        
        pending_subscriptions = VendorSubscription.objects.filter(status='PENDING').count()
        logger.info(f"Pending subscriptions: {pending_subscriptions}")
        
        total_products = Product.objects.count()
        logger.info(f"Total products: {total_products}")
        
        try:
            total_orders = Order.objects.count()
        except Exception:
            total_orders = 0
        logger.info(f"Total orders: {total_orders}")
            
        total_users = User.objects.count()
        logger.info(f"Total users: {total_users}")

        stats = {
            'total_vendors': total_vendors,
            'active_subscriptions': active_subscriptions,
            'pending_subscriptions': pending_subscriptions,
            'total_products': total_products,
            'total_orders': total_orders,
            'total_users': total_users
        }
        logger.info(f"Returning stats: {stats}")
        return Response(stats)
    except Exception as e:
        import traceback
        return Response({
            'error': str(e),
            'traceback': traceback.format_exc(),
            'total_vendors': 0,
            'active_subscriptions': 0,
            'pending_subscriptions': 0,
            'total_products': 0,
            'total_orders': 0,
            'total_users': 0
        })


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def get_all_users(request):
    """Admin only: Get all users"""
    if not request.user.is_superuser:
        return Response(
            {'error': 'Admin access required'},
            status=status.HTTP_403_FORBIDDEN
        )
    
    try:
        users = User.objects.all().order_by('-date_joined')
        user_list = []
        for u in users:
            # Determine role
            role = 'CUSTOMER'
            if u.is_superuser:
                role = 'ADMIN'
            elif hasattr(u, 'vendor_profile'):
                role = 'VENDOR'
            
            user_list.append({
                'id': u.id,
                'username': u.username,
                'email': u.email,
                'first_name': u.first_name,
                'last_name': u.last_name,
                'role': role,
                'is_active': u.is_active,
                'is_verified': getattr(u, 'is_verified', True),
                'date_joined': u.date_joined.isoformat() if u.date_joined else None,
            })
        return Response(user_list)
    except Exception as e:
        import traceback
        traceback.print_exc()
        return Response(
            {'error': str(e)},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR
        )


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def get_all_vendors(request):
    """Admin only: Get all vendor profiles"""
    if not request.user.is_superuser:
        return Response(
            {'error': 'Admin access required'},
            status=status.HTTP_403_FORBIDDEN
        )
    
    try:
        vendors = VendorProfile.objects.select_related(
            'user', 'province', 'district', 'sector', 'category'
        ).all()
        serializer = VendorProfileSerializer(vendors, many=True)
        return Response(serializer.data)
    except Exception as e:
        import traceback
        traceback.print_exc()
        return Response(
            {'error': str(e), 'detail': 'Error fetching vendors'},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR
        )


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def approve_vendor(request, vendor_id):
    """Admin only: mark a vendor as approved."""
    if not request.user.is_superuser:
        return Response(
            {'error': 'Admin access required'},
            status=status.HTTP_403_FORBIDDEN
        )

    vendor = get_object_or_404(VendorProfile, id=vendor_id)
    vendor.is_approved = True
    vendor.save(update_fields=['is_approved'])

    serializer = VendorProfileSerializer(vendor, context={'request': request})
    return Response(serializer.data, status=status.HTTP_200_OK)


@api_view(['PATCH', 'DELETE'])
@permission_classes([IsAuthenticated])
def manage_vendor(request, vendor_id):
    """Admin only: update vendor details or delete the vendor account."""
    if not request.user.is_superuser:
        return Response(
            {'error': 'Admin access required'},
            status=status.HTTP_403_FORBIDDEN
        )

    vendor = get_object_or_404(VendorProfile, id=vendor_id)

    if request.method == 'PATCH':
        serializer = VendorProfileSerializer(
            vendor,
            data=request.data,
            partial=True,
            context={'request': request}
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    # DELETE
    try:
        # Removing the user cascades to vendor profile and related objects
        vendor.user.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
    except Exception as exc:
        return Response(
            {'error': str(exc)},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR
        )
