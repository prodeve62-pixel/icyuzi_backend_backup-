# CLAUDE.md — Icyuzi Backend

Agent context for Claude Code. Read this before touching any file.

---

## What This Project Is

**Icyuzi** is a Rwandan e-commerce marketplace. This repo is the Django REST API backend. Vendors register shops, list products, and receive orders. Customers browse, buy, and track orders. Admins manage everything via a secured Django admin panel and custom API endpoints.

- **Production URL**: `https://icyuzi-backend-production.up.railway.app`
- **Frontend**: `https://www.icyuzi.rw` (Next.js, separate repo)
- **Active dev branch**: `claude/add-api-pagination-VBRHJ`

---

## Stack

- **Python 3** / **Django 5.1.5** / **DRF 3.16**
- **MySQL** in production (via `DATABASE_URL`), **SQLite** for local dev
- **SimpleJWT** for auth — access tokens 30 min, refresh 7 days, rotating + blacklisted
- **Cloudflare R2** for media storage (S3-compatible via `django-storages`/`boto3`)
- **Railway** for deployment (Nixpacks, Gunicorn, migrations run at startup)
- **Jazzmin** for the Django admin UI

---

## App Map

| App | Purpose |
|---|---|
| `users` | Custom `User` model, `VendorProfile`, roles, JWT auth, 2FA, Google OAuth, subscriptions |
| `products` | `Product`, `Category`, `ProductComment`, `Review`; `ShopViewSet` = vendor profile public API |
| `orders` | `Order`, `OrderItem`, `OrderStatusHistory`; guest checkout + WhatsApp orders |
| `analytics` | Admin analytics dashboard — vendor performance, revenue, WhatsApp metrics |
| `agents` | Admin-only APIs: storage migration (Cloudinary→R2), broadcast email, agent territory |
| `notifications` | Email broadcast campaigns + HTML email templates |
| `locations` | Rwanda geographic reference (Province → District → Sector) |
| `cart` | Shopping cart |
| `delivery` | Driver management + delivery tracking |
| `likes` | Product favourites |
| `chat` | Vendor–customer messaging |
| `shares` | Social share event tracking |
| `reports` | User-submitted content reports |
| `app_settings` | Dynamic site-wide settings managed from admin |
| `config` | Django settings, root URLs, WSGI, R2 storage backend, image utils |

---

## Critical Files

| File | What to Know |
|---|---|
| `config/settings.py` | All settings. `SECRET_KEY` from env; fails at startup in production if missing. |
| `config/urls.py` | Root URL conf. Admin is at `/icyuzi-secure-portal-77X/` (NOT `/admin/`). |
| `config/storage.py` | `R2MediaStorage` — custom backend; `.url()` returns Cloudinary URLs unchanged. |
| `users/models.py` | `User` (AbstractUser + role/2FA fields), `VendorProfile`, `VendorSubscription` |
| `users/permissions.py` | All custom permission classes: `IsAdminRole`, `IsOwnerOrReadOnly`, `require_role()`, etc. |
| `users/throttles.py` | `AuthRateThrottle` — 5/min per IP, applied to login/register/2fa-login. |
| `users/serializers.py` | `RegisterSerializer` — only `CUSTOMER`/`VENDOR` allowed at registration. |
| `products/views.py` | `ProductViewSet`, `ShopViewSet`, `CategoryViewSet`. Shop visibility enforced via `_public_shop_q()`. |
| `products/filters.py` | `ProductFilter` — DRF filter class for product list. |
| `products/pagination.py` | `FlexiblePageNumberPagination`, `AdminPagination`, `StandardResultsSetPagination` |
| `orders/views.py` | `OrderViewSet` — guest checkout supported; only admins can delete orders. |
| `analytics/views.py` | `AnalyticsDashboardView` — uses `OrderItem`-based counting to avoid timezone bugs. |
| `agents/storage_views.py` | `StorageStatsView`, `StorageMigrateView` — Cloudinary→R2 batch migration. |
| `notifications/email_broadcast.py` | `BroadcastEmailView` — three campaign types, runs in daemon thread. |

---

## Custom User Model

`users.User` (AbstractUser). Always use `get_user_model()` — never import `User` directly from `django.contrib.auth`.

### Roles

```python
ROLE_CHOICES = [
    'CUSTOMER', 'VENDOR', 'ADMIN', 'MODERATOR',
    'SUPPORT', 'FINANCE', 'CATALOG_MANAGER', 'AGENT', 'DRIVER'
]
```

- Registration accepts only `CUSTOMER` or `VENDOR`. The `validate_role()` method on `RegisterSerializer` enforces this.
- `CATALOG_MANAGER` — product endpoints only; explicitly excluded from all other admin routes.
- `AGENT` — field agent endpoints only.

### Key fields

```python
user.role              # string from ROLE_CHOICES
user.is_2fa_enabled    # bool
user.totp_secret       # TOTP base32 secret (pyotp)
user.is_verified       # email verification flag
user.phone_number      # contact phone
user.payment_number    # MoMo/Airtel payout number
```

---

## Shop Visibility

**Single source of truth**: `products/views.py::_public_shop_q()` — always use this, never inline the logic.

A shop is publicly visible when:
1. `is_approved=True AND subscription_expiry >= today` (active subscription), OR
2. `is_approved=False AND created_at >= now - 24h` (free trial)

Expired shops (`is_approved=True`, lapsed subscription) never re-enter the trial window.

---

## Permission Classes

All in `users/permissions.py`. Import from there, never re-define inline.

```python
IsAdminRole            # ADMIN + superuser
IsStaffRole            # ADMIN, MODERATOR, SUPPORT, FINANCE + superuser
IsModeratorOrAdmin     # ADMIN, MODERATOR + superuser
IsFinanceOrAdmin       # ADMIN, FINANCE + superuser
IsSupportOrAdmin       # ADMIN, SUPPORT + superuser
IsCatalogManagerOrAdmin  # ADMIN, CATALOG_MANAGER + superuser
IsAgentOrAdmin         # ADMIN, AGENT + superuser
IsOwnerOrReadOnly      # safe methods always pass; writes require object ownership
require_role(*roles)   # factory — returns a permission class for the given role(s)
```

`IsOwnerOrReadOnly.has_object_permission()` duck-types the owner via `vendor_id` → `user_id` → `customer_id` on the object.

---

## BOLA/IDOR Protection

For all mutating actions (`update`, `partial_update`, `destroy`), the queryset is narrowed **before** `get_object()` runs:

- **ProductViewSet**: `get_queryset()` returns `filter(vendor=user)` for vendors; full set for ADMIN/CATALOG_MANAGER.
- **ShopViewSet**: `get_queryset()` returns `filter(user=user)` for vendors; full set for ADMIN/CATALOG_MANAGER.
- **OrderViewSet**: `perform_destroy()` raises `PermissionDenied` for non-admin callers.

This means vendors receive **404** (object not in queryset), not 403 — avoiding ID enumeration.

---

## Analytics Counting Pattern

**Always use `OrderItem`-based counting**, not `Order.objects.filter()` directly. Direct Order queries have a timezone mismatch bug with the annotation queries. Correct pattern:

```python
OrderItem.objects
    .filter(order__created_at__gte=start_dt, ...)
    .values('order_id').distinct().count()
```

---

## WhatsApp Click Tracking

`POST /api/shops/<pk>/track-whatsapp-click/`

`pk` here is `User.id` (the vendor's user PK), **not** `VendorProfile.pk`. The filter is:

```python
VendorProfile.objects.filter(user_id=pk).update(whatsapp_order_count=F('whatsapp_order_count') + 1)
```

---

## Auth Flow

### Standard login
`POST /api/auth/login/` → `EmailTokenObtainPairView` → `EmailTokenObtainPairSerializer`

If `user.is_2fa_enabled`:
- Returns `{ "requires_2fa": true, "temp_token": "<signed>" }` (202)
- `temp_token` is `django.core.signing.dumps({"user_id": ...}, salt='2fa-login')`, valid 5 minutes

### 2FA second step
`POST /api/auth/2fa/login/` → `twofa_login` view → verifies TOTP via `pyotp.TOTP(user.totp_secret).verify(code, valid_window=1)`

---

## Email Broadcast

`POST /api/admin/broadcast/email/`

| Field | Required | Notes |
|---|---|---|
| `campaign_type` | yes | `standard` \| `shop_links` \| `performance_report` |
| `subject` | yes | |
| `message` | only for `standard` | |
| `target_group` | no | `ALL_VENDORS` (default) \| `ACTIVE` |
| `vendor_ids` | no | list of VendorProfile PKs to restrict to |
| `start_date` / `end_date` | no | `YYYY-MM-DD`, for `performance_report` |

Returns 202 immediately; emails send in a daemon thread (`threading.Thread(daemon=True)`).

---

## Storage Migration (Cloudinary → R2)

`GET /api/admin/storage/stats/` — counts files per model/field, split by Cloudinary vs R2.

`POST /api/admin/storage/migrate/` — migrates up to `batch_size` (default 20, max 50) Cloudinary files in one call. Returns `{ migrated, failed, remaining, done, errors[] }`.

Covered models: `ProductImage.image`, `VendorProfile.{profile_image,cover_image,tin_file}`, `Category.image`, `VendorSubscription.payment_proof`, `TargetedPremiumBrand.{logo,cover_image}`.

---

## Key Settings to Know

```python
# config/settings.py

SECRET_KEY          # from env; startup error in production if missing
DEBUG               # from env, default True

SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME':  timedelta(minutes=30),
    'REFRESH_TOKEN_LIFETIME': timedelta(days=7),
    'ROTATE_REFRESH_TOKENS':  True,
    'BLACKLIST_AFTER_ROTATION': True,
}

REST_FRAMEWORK = {
    'DEFAULT_THROTTLE_RATES': {
        'anon': '100/minute',
        'user': '300/minute',
        'auth': '5/minute',     # login / register / 2fa-login
    },
}
```

---

## Development Commands

```bash
# Run dev server
python manage.py runserver

# Create migrations after model changes
python manage.py makemigrations <app_name>
python manage.py migrate

# Create a superuser for local admin access
python manage.py createsuperuser

# Collect static files (for production)
python manage.py collectstatic --noinput
```

---

## Deployment Notes

- Railway runs `python manage.py migrate --noinput && gunicorn ...` at container startup.
- Migrations do NOT run during the build step — the private MySQL network is unavailable then.
- `healthcheckPath` in `railway.toml` should be updated from `/admin/login/` to `/icyuzi-secure-portal-77X/login/` (the admin URL was changed for security).
- Media served from R2 in production. No `MEDIA_URL` serving is needed from Django itself, but the `re_path(r'^media/...')` fallback is kept for local dev.

---

## Things That Will Break If You Change Them

| Thing | Why |
|---|---|
| `_public_shop_q()` in `products/views.py` | Used in 6+ places; changing visibility logic here affects all shop and product endpoints simultaneously. |
| `VendorProfile.user` OneToOne → `User` | Many querysets traverse `vendor__vendor_profile`, `user__products`, etc. |
| `OrderItem` join path for analytics | Direct `Order.objects.filter(created_at__gte=...)` has a timezone bug; always go through `OrderItem`. |
| `track_whatsapp_click` pk = `User.id` | Frontend sends vendor's User.id, not VendorProfile.pk. Changing to `filter(pk=pk)` silently breaks click counting. |
| `RegisterSerializer._ALLOWED_ROLES` | Controls which roles can self-register. Do not add elevated roles here. |
| Admin URL `/icyuzi-secure-portal-77X/` | Must also update `railway.toml` healthcheckPath if changed. |
