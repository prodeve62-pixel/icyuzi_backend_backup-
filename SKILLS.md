# SKILLS.md — Icyuzi Backend Agent Reference

Concise skill index for AI agents and developers. For full detail see `CLAUDE.md` and `README.md`.

---

## Authentication

### Login
```
POST /api/auth/login/
{ "email": "...", "password": "..." }
→ { "access": "...", "refresh": "..." }          # success
→ { "requires_2fa": true, "temp_token": "..." }  # 2FA required (202)
```

### 2FA second step
```
POST /api/auth/2fa/login/
{ "temp_token": "...", "code": "123456" }
→ { "access": "...", "refresh": "..." }
```

### Register
```
POST /api/users/register/
{ "email", "username", "password", "role": "CUSTOMER|VENDOR" }
```
> Role is clamped — only CUSTOMER or VENDOR accepted.

### Refresh token
```
POST /api/auth/token/refresh/
{ "refresh": "..." }
→ { "access": "...", "refresh": "..." }   # refresh token rotates
```

---

## Products

```
GET  /api/products/                    List (paginated, active, visible shops only)
GET  /api/products/<id>/               Detail + increments view_count
GET  /api/products/popular/            Top 10 by view_count
POST /api/products/<id>/increment-view/ Increment view count (no auth)
GET  /api/products/?category=<slug|id>  Filter by category
GET  /api/products/?vendor=<user_id>    Filter by vendor
GET  /api/products/?search=<q>         Full-text search
GET  /api/products/?ordering=price|-price|created_at|-created_at
POST /api/products/                    Create (VENDOR/ADMIN)
PATCH /api/products/<id>/              Update own product (VENDOR) or any (ADMIN)
DELETE /api/products/<id>/             Delete own product (VENDOR) or any (ADMIN)
```

---

## Shops (Vendor Profiles)

```
GET  /api/shops/                          List (paginated, visible shops)
GET  /api/shops/<id>/                     Detail (increments view_count)
GET  /api/shops/mine/                     Authenticated vendor's own shop
GET  /api/shops/handle/<handle>/          Lookup by vanity handle
GET  /api/vendors/<username>/             Lookup by username (strips leading @)
GET  /api/vendors/                        Alias for shop list
GET  /api/vendors/premium-brands/         Premium vendors + coming-soon brands
GET  /api/shops/explore/                  Lightweight list for "Explore Shops" row
GET  /api/shops/by-shop/?shop_id=<id>     Paginated products for a shop
POST /api/shops/<id>/track-whatsapp-click/ Increment WhatsApp click counter
                                          NOTE: <id> is User.id, NOT VendorProfile.id
PATCH /api/shops/<id>/                    Update own shop (VENDOR) or any (ADMIN)
```

---

## Orders

```
GET  /api/orders/                          List (scoped by role)
POST /api/orders/                          Create order (guest or authenticated)
PATCH /api/orders/<id>/                    Update status (vendor/admin)
GET  /api/orders/<id>/tracking/            Status history timeline
GET  /api/orders/vendor/dashboard/         Summary stats for authenticated vendor
DELETE /api/orders/<id>/                   Delete (ADMIN only)
```

---

## Categories

```
GET /api/categories/     All categories with active product counts
```

---

## Admin Endpoints (ADMIN role required)

### Analytics
```
GET /api/admin/analytics/
  ?start_date=YYYY-MM-DD&end_date=YYYY-MM-DD

Response shape:
{
  total_vendors, total_products, total_orders, total_revenue,
  top_products: [...],
  vendor_performance: [{ vendor_name, vendor_email, total_views, total_orders,
                         whatsapp_orders, whatsapp_button_clicks, revenue }],
  order_trends: [...],
  revenue_by_day: [...]
}
```

### Email Broadcast
```
POST /api/admin/broadcast/email/
{
  "campaign_type": "standard|shop_links|performance_report",
  "subject": "...",
  "message": "...",           # required for 'standard' only
  "target_group": "ALL_VENDORS|ACTIVE",
  "vendor_ids": [1, 2, 3],   # optional: restrict to specific VendorProfile PKs
  "start_date": "YYYY-MM-DD", # optional: for performance_report
  "end_date":   "YYYY-MM-DD"
}
→ 202 { "queued": 42, "campaign_type": "..." }
```

### Storage Migration (Cloudinary → R2)
```
GET  /api/admin/storage/stats/
→ { model_field: { cloudinary: N, r2: N, total: N } }

POST /api/admin/storage/migrate/
{ "batch_size": 20 }          # max 50
→ { migrated, failed, remaining, done, errors[] }
```

### User Management
```
GET   /api/admin/users/
GET   /api/admin/users/<id>/
PATCH /api/admin/users/<id>/role/   { "role": "MODERATOR" }
```

---

## SEO
```
GET /api/seo/sitemap-data/
→ { shops: [{ id, handle, last_modified }], products: [{ id, last_modified }] }
```

---

## Key Permission Rules

| Action | Allowed Roles |
|---|---|
| Create/update own product | VENDOR, ADMIN, CATALOG_MANAGER |
| Delete product | VENDOR (own only), ADMIN, CATALOG_MANAGER |
| Update shop | VENDOR (own only), ADMIN, CATALOG_MANAGER |
| View all orders | ADMIN |
| View vendor's orders | VENDOR (own products only) |
| Delete order | ADMIN only |
| Access admin analytics | ADMIN |
| Send email broadcast | ADMIN |
| Migrate storage | ADMIN |
| Update user roles | ADMIN |

---

## Queryset Scoping Rules (BOLA Protection)

| ViewSet | Write action queryset |
|---|---|
| `ProductViewSet` | `filter(vendor=request.user)` for VENDOR |
| `ShopViewSet` | `filter(user=request.user)` for VENDOR |
| `OrderViewSet` | `perform_destroy()` raises 403 for non-ADMIN |

Admins always get the full unfiltered queryset.

---

## Custom Permission Classes (users/permissions.py)

```python
from users.permissions import (
    IsAdminRole,            # ADMIN + superuser
    IsStaffRole,            # ADMIN, MODERATOR, SUPPORT, FINANCE
    IsModeratorOrAdmin,
    IsFinanceOrAdmin,
    IsSupportOrAdmin,
    IsCatalogManagerOrAdmin,
    IsAgentOrAdmin,
    IsOwnerOrReadOnly,      # safe methods always pass; writes check object ownership
    require_role,           # factory: require_role('ADMIN', 'FINANCE')
)
```

---

## Rate Limits

| Scope | Limit | Applied to |
|---|---|---|
| `auth` | 5/min per IP | login, register, 2fa/login |
| `anon` | 100/min per IP | all other anonymous requests |
| `user` | 300/min per user | all authenticated requests |

---

## Common Pitfalls

| Pitfall | Correct Approach |
|---|---|
| Counting orders via `Order.objects.filter(created_at__gte=...)` | Use `OrderItem.objects.filter(order__created_at__gte=...).values('order_id').distinct().count()` |
| WhatsApp click: `filter(pk=pk)` | Use `filter(user_id=pk)` — pk in URL is User.id |
| Inlining shop visibility logic | Always use `_public_shop_q()` from `products/views.py` |
| Registering with `role=ADMIN` | Clamped to CUSTOMER by `validate_role()` + `create()` in RegisterSerializer |
| Importing `from django.contrib.auth.models import User` | Use `get_user_model()` |
| Admin panel at `/admin/` | URL is `/icyuzi-secure-portal-77X/` |
