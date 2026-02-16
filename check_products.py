#!/usr/bin/env python
import os
import django

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
django.setup()

from orders.models import Order, OrderItem
from products.models import Product

print("=== PRODUCTS ===")
products = Product.objects.all()
for p in products:
    print(f"ID: {p.id}, Name: {p.name_en}, Vendor: {p.vendor_id}")

print("\n=== ORDER ITEMS ===")
items = OrderItem.objects.all()
for item in items:
    print(f"OrderItem {item.id}: Order {item.order_id}, Product {item.product_id}, Qty {item.quantity}")
    print(f"  Product exists: {item.product is not None}")
    if item.product:
        print(f"  Product name: {item.product.name_en}")
    else:
        print(f"  Product is NULL!")

print("\n=== ORDERS ===")
orders = Order.objects.all()
for order in orders:
    print(f"Order {order.id}: {order.status}, {order.total_amount} RWF, {order.order_items.count()} items")
