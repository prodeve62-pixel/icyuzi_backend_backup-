from django.db import models
from django.conf import settings
from products.models import Product


class Cart(models.Model):
    """
    Shopping cart per customer.
    """
    customer = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='cart')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Cart for {self.customer.username}"

    def get_total(self):
        """Calculate total price of all items in cart."""
        return sum(item.get_subtotal() for item in self.items.all())


class CartItem(models.Model):
    """
    Individual item in a cart.
    """
    cart = models.ForeignKey(Cart, on_delete=models.CASCADE, related_name='items')
    product = models.ForeignKey(Product, on_delete=models.CASCADE)
    quantity = models.PositiveIntegerField(default=1)
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('cart', 'product')

    def __str__(self):
        return f"{self.quantity} x {self.product.name_en}"

    def get_subtotal(self):
        return self.product.price * self.quantity
