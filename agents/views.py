from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response
from django.utils import timezone
from django.db import IntegrityError
from django.contrib.auth import get_user_model

from users.models import VendorProfile, VendorSubscription
from users.serializers import VendorProfileSerializer
from users.permissions import IsAgentOrAdmin
from .models import AgentTerritory
from .serializers import AgentTerritorySerializer

User = get_user_model()

# Commission schedule: subscription amount → agent commission in RWF
COMMISSION_MAP = {
    3000:  1000,
    5000:  1500,
    10000: 2000,
}


@api_view(['POST'])
@permission_classes([IsAgentOrAdmin])
def claim_territory(request):
    """
    POST /api/agent/territory/

    Agent submits their working location for today.
    Body: { "location_name": "Kicukiro Centre" }

    Returns 201 on success, 409 if that location is already claimed today.
    """
    location_name = (request.data.get('location_name') or '').strip()
    if not location_name:
        return Response(
            {'error': 'location_name is required.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    today = timezone.now().date()

    try:
        territory = AgentTerritory.objects.create(
            agent=request.user,
            location_name=location_name,
            date=today,
        )
    except IntegrityError:
        return Response(
            {
                'error': f'The location "{location_name}" is already claimed for today.',
                'location_name': location_name,
                'date': today.isoformat(),
            },
            status=status.HTTP_409_CONFLICT,
        )

    serializer = AgentTerritorySerializer(territory)
    return Response(serializer.data, status=status.HTTP_201_CREATED)


@api_view(['GET'])
@permission_classes([IsAgentOrAdmin])
def today_territories(request):
    """
    GET /api/agent/territory/today/

    Returns all territory claims for today across all agents.
    Agents use this to see which locations are already taken.
    """
    today = timezone.now().date()
    claims = AgentTerritory.objects.filter(date=today).select_related('agent')
    serializer = AgentTerritorySerializer(claims, many=True)
    return Response(serializer.data)


@api_view(['POST'])
@permission_classes([IsAgentOrAdmin])
def register_vendor(request):
    """
    POST /api/agent/vendors/

    Agent registers a new vendor on the spot.
    Body: {
        "email": "newvendor@example.com",
        "username": "newvendor",
        "password": "securepass",
        "phone_number": "0788123456",
        "shop_name": "Kigali Electronics",
        "address": "KG 123 St, Kicukiro",
        "payment_phone": "0788123456"
    }

    The new user gets role=VENDOR, a VendorProfile is created,
    and onboarded_by is automatically set to the current agent.
    """
    # Required fields
    email = (request.data.get('email') or '').strip()
    username = (request.data.get('username') or '').strip()
    password = request.data.get('password', '')
    phone_number = (request.data.get('phone_number') or '').strip()
    shop_name = (request.data.get('shop_name') or '').strip()
    address = (request.data.get('address') or '').strip()
    payment_phone = (request.data.get('payment_phone') or phone_number).strip()

    errors = {}
    if not email:
        errors['email'] = 'Email is required.'
    if not username:
        errors['username'] = 'Username is required.'
    if not password:
        errors['password'] = 'Password is required.'
    if not phone_number:
        errors['phone_number'] = 'Phone number is required.'
    if not shop_name:
        errors['shop_name'] = 'Shop name is required.'
    if not address:
        errors['address'] = 'Address is required.'
    if errors:
        return Response(errors, status=status.HTTP_400_BAD_REQUEST)

    if User.objects.filter(email=email).exists():
        return Response(
            {'error': 'A user with this email already exists.'},
            status=status.HTTP_409_CONFLICT,
        )
    if User.objects.filter(username=username).exists():
        return Response(
            {'error': 'A user with this username already exists.'},
            status=status.HTTP_409_CONFLICT,
        )

    try:
        vendor_user = User.objects.create_user(
            username=username,
            email=email,
            password=password,
            role='VENDOR',
            phone_number=phone_number,
        )

        vendor_profile = VendorProfile.objects.create(
            user=vendor_user,
            shop_name=shop_name,
            address=address,
            phone_number=phone_number,
            payment_phone=payment_phone,
            onboarded_by=request.user,
        )

        serializer = VendorProfileSerializer(vendor_profile, context={'request': request})
        return Response(
            {
                'message': f'Vendor "{shop_name}" registered successfully.',
                'vendor': serializer.data,
            },
            status=status.HTTP_201_CREATED,
        )

    except Exception as e:
        # Roll back user if profile creation fails
        if 'vendor_user' in locals():
            vendor_user.delete()
        return Response(
            {'error': str(e)},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )


@api_view(['GET'])
@permission_classes([IsAgentOrAdmin])
def agent_dashboard(request):
    """
    GET /api/agent/dashboard/

    Returns the agent's daily overview:
    - today_territories: locations the agent claimed today
    - vendors_onboarded: all vendors this agent has registered
    - total_earnings: commission sum from all onboarded vendors' active subscriptions
    - vendor_count: total number of vendors onboarded

    Commission schedule:
      3,000 RWF subscription → 1,000 RWF commission
      5,000 RWF subscription → 1,500 RWF commission
     10,000 RWF subscription → 2,000 RWF commission
    """
    agent = request.user
    today = timezone.now().date()

    # Today's territories for this agent
    my_territories = AgentTerritory.objects.filter(
        agent=agent, date=today
    ).order_by('-created_at')
    territory_data = AgentTerritorySerializer(my_territories, many=True).data

    # Vendors onboarded by this agent
    onboarded_profiles = VendorProfile.objects.filter(
        onboarded_by=agent
    ).select_related('user', 'province', 'district', 'sector', 'category')

    vendor_list = []
    total_earnings = 0

    for profile in onboarded_profiles:
        # Find the latest APPROVED subscription for this vendor
        latest_sub = VendorSubscription.objects.filter(
            vendor=profile, status='APPROVED'
        ).order_by('-created_at').first()

        commission = 0
        subscription_amount = None
        if latest_sub:
            subscription_amount = float(latest_sub.amount)
            commission = COMMISSION_MAP.get(int(latest_sub.amount), 0)
            total_earnings += commission

        vendor_list.append({
            'id': profile.id,
            'user_id': profile.user_id,
            'shop_name': profile.shop_name,
            'email': profile.user.email,
            'phone_number': profile.phone_number,
            'is_approved': profile.is_approved,
            'subscription_status': profile.get_subscription_status(),
            'subscription_amount': subscription_amount,
            'commission': commission,
        })

    return Response({
        'today_territories': territory_data,
        'vendors_onboarded': vendor_list,
        'vendor_count': len(vendor_list),
        'total_earnings': total_earnings,
        'commission_schedule': {
            '3000': 1000,
            '5000': 1500,
            '10000': 2000,
        },
    })
