from rest_framework import viewsets, permissions, status
from rest_framework.response import Response
from rest_framework.decorators import action
from django.db.models import Q
from .models import Order, OrderItem, OrderMessage
from .serializers import OrderSerializer, OrderMessageSerializer

class AllowAnyUnauthenticatedCreatePermission(permissions.BasePermission):
    """Allow unauthenticated users to create orders (guest checkout), but authenticate for other operations"""
    
    def has_permission(self, request, view):
        # Allow unauthenticated users to create orders
        if view.action == 'create' and request.method == 'POST':
            return True
        # Require authentication for other actions
        return request.user and request.user.is_authenticated

class OrderViewSet(viewsets.ModelViewSet):
    serializer_class = OrderSerializer
    permission_classes = [AllowAnyUnauthenticatedCreatePermission]

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['request'] = self.request
        return context

    def get_queryset(self):
        user = self.request.user
        if not user.is_authenticated:
            # Unauthenticated users can only see their own guest orders (if they have a reference)
            return Order.objects.none()
        
        # Admin users (superuser or role=ADMIN) can see all orders
        if user.is_superuser or user.role == 'ADMIN':
            return Order.objects.all().order_by('-created_at')
        elif user.role == 'VENDOR':
            # Vendors see orders containing their products
            return Order.objects.filter(
                order_items__product__vendor=user
            ).distinct().order_by('-created_at')
        else:
            # Customers see their own orders
            return Order.objects.filter(customer=user).order_by('-created_at')

    def perform_create(self, serializer):
        serializer.save()
    
    def create(self, request, *args, **kwargs):
        """Create order with proper error handling"""
        try:
            serializer = self.get_serializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            self.perform_create(serializer)
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        except Exception as e:
            print(f"Error creating order: {e}")
            import traceback
            traceback.print_exc()
            return Response(
                {'error': str(e)},
                status=status.HTTP_400_BAD_REQUEST
            )

    @action(detail=False, methods=['get'], permission_classes=[permissions.AllowAny])
    def guest_order(self, request):
        """Retrieve guest order by reference ID (temporary endpoint)"""
        reference_id = request.query_params.get('ref')
        if not reference_id:
            return Response({'detail': 'Reference ID required'}, status=status.HTTP_400_BAD_REQUEST)
        
        # In a real app, you would use a guest order reference system
        return Response({'detail': 'Order confirmation'}, status=status.HTTP_200_OK)

    @action(detail=True, methods=['post'], permission_classes=[permissions.IsAuthenticated])
    def send_message(self, request, pk=None):
        """Send a message to customer about an order"""
        try:
            order = self.get_object()
            message_text = request.data.get('message', '').strip()
            
            if not message_text:
                return Response({'detail': 'Message cannot be empty'}, status=status.HTTP_400_BAD_REQUEST)
            
            # Create message
            message = OrderMessage.objects.create(
                order=order,
                sender=request.user,
                message=message_text
            )
            
            serializer = OrderMessageSerializer(message, context={'request': request})
            return Response(serializer.data, status=status.HTTP_201_CREATED)
        except Exception as e:
            print(f"Error sending message: {e}")
            return Response(
                {'error': str(e)},
                status=status.HTTP_400_BAD_REQUEST
            )

    @action(detail=True, methods=['get'], permission_classes=[permissions.IsAuthenticated])
    def messages(self, request, pk=None):
        """Get all messages for an order"""
        try:
            order = self.get_object()
            messages = OrderMessage.objects.filter(order=order)
            serializer = OrderMessageSerializer(messages, many=True, context={'request': request})
            return Response(serializer.data)
        except Exception as e:
            print(f"Error retrieving messages: {e}")
            return Response(
                {'error': str(e)},
                status=status.HTTP_400_BAD_REQUEST
            )