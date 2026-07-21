# Icyuzi Backend

REST API backend for **Icyuzi** — a Rwandan e-commerce marketplace where vendors list products, manage shops, and receive orders. Built with Django 5 + Django REST Framework, deployed on Railway, with media stored on Cloudflare R2.

---

## Tech Stack

| Layer | Technology |
|---|---|
| Framework | Django 5.1.5 + DRF 3.16 |
| Auth | SimpleJWT + TOTP 2FA + Google OAuth |
| Database | MySQL (production) / SQLite (local dev) |
| Media storage | Cloudflare R2 (prod) / local filesystem (dev) |
| Email | SMTP via Gmail |
| Deployment | Railway (Nixpacks) + Gunicorn |
| Admin UI | Jazzmin-themed Django Admin |

---

## Project Structure

```
icyuzi-backend/
├── config/           # Django project settings, URLs, WSGI, storage backend
├── users/            # Custom User model, auth, vendor profiles, subscriptions
├── products/         # Products, categories, shops (VendorProfile), reviews
├── orders/           # Orders, order items, status history, WhatsApp orders
├── analytics/        # Admin analytics dashboard (vendor performance, revenue)
├── agents/           # Admin-only APIs: storage migration, broadcast email, agent tools
├── notifications/    # Email broadcast campaigns (standard, shop links, perf report)
├── locations/        # Rwanda provinces / districts / sectors reference data
├── cart/             # Shopping cart
├── delivery/         # Drivers and delivery management
├── likes/            # Product likes/favourites
├── chat/             # Vendor–customer chat
├── shares/           # Social share tracking
├── reports/          # User-generated content reports
├── app_settings/     # Dynamic site-wide settings (configurable from admin)
└── manage.py
```

---

## Local Development Setup

### 1. Clone and install dependencies

```bash
git clone <repo-url>
cd icyuzi-backend
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Environment variables

Create a `.env` file or export these variables in your shell. Only `DATABASE_URL` is strictly required for local dev — the rest fall back to safe defaults.

```env
# Django
SECRET_KEY=your-local-dev-secret-key   # optional in dev (insecure default used)
DEBUG=True                              # default: True

# Database (SQLite fallback used when not set)
DATABASE_URL=mysql://user:pass@host:3306/icyuzi

# Cloudflare R2 (leave unset to use local filesystem for media)
R2_ACCOUNT_ID=
R2_ACCESS_KEY_ID=
R2_SECRET_ACCESS_KEY=
R2_BUCKET_NAME=
R2_CUSTOM_DOMAIN=

# Email (leave unset to print emails to console — see EMAIL_BACKEND)
EMAIL_HOST=smtp.gmail.com
EMAIL_PORT=587
EMAIL_USE_TLS=True
EMAIL_HOST_USER=
EMAIL_HOST_PASSWORD=
DEFAULT_FROM_EMAIL=Icyuzi <noreply@icyuzi.rw>

# Google OAuth
GOOGLE_CLIENT_ID=

# Frontend URL (used in email templates)
FRONTEND_URL=https://www.icyuzi.rw

# AI assistant — DeepSeek (via the OpenAI SDK)
# The shopping assistant and the product/service copy generators call DeepSeek.
# Leave DEEPSEEK_API_KEY unset in local dev to run the assistant in its
# rule-based fallback mode (no external calls, no LLM-generated replies).
DEEPSEEK_API_KEY=                       # required to enable AI replies; never commit a real key
DEEPSEEK_MODEL=deepseek-chat            # optional, default: deepseek-chat
DEEPSEEK_BASE_URL=https://api.deepseek.com   # optional, default shown
DEEPSEEK_TIMEOUT=20                     # optional, per-request timeout in seconds

# Legacy AI (optional): Gemini still powers ONLY the semantic-search embedding
# rerank in chat/search.py. Unset it and search falls back to keyword ranking.
GEMINI_API_KEY=
```

> **Production requirement**: `SECRET_KEY` must be set via env var. The app refuses to start in production (`DEBUG=False`) if the insecure fallback key is detected.

> **AI assistant**: set `DEEPSEEK_API_KEY` in production (Railway) to enable natural-language shopping-assistant replies and AI copy generation. Without it the assistant degrades gracefully to deterministic rule-based responses — it never errors out.

> **Assistant grounding & cost controls**: the assistant is always DB-first — it searches products/shops/categories, caps them to the top results, and sends DeepSeek a compact **structured JSON** context (with product IDs and vendor trust signals) so replies stay grounded and cannot invent items. Identical repeat queries are served from a 60s cache (Django's cache backend; configure `CACHES` for Redis to share it across gunicorn workers). `services.ai_service.stream_ai_response()` is available for a future SSE endpoint.

### 3. Run migrations and start the server

```bash
python manage.py migrate
python manage.py runserver
```

---

## Authentication

All auth endpoints are under `/api/auth/` and `/api/users/`.

### Standard login (email + password)

```
POST /api/auth/login/
Body: { "email": "...", "password": "..." }
Returns: { "access": "...", "refresh": "..." }
         or { "requires_2fa": true, "temp_token": "..." } when 2FA is enabled
```

### 2FA second step

```
POST /api/auth/2fa/login/
Body: { "temp_token": "...", "code": "123456" }
Returns: { "access": "...", "refresh": "..." }
```

### Register

```
POST /api/users/register/
Body: { "email": "...", "username": "...", "password": "...", "role": "CUSTOMER|VENDOR" }
```
Only `CUSTOMER` and `VENDOR` roles are accepted at registration. Any attempt to set `ADMIN` or other elevated roles is silently clamped to `CUSTOMER`.

### JWT lifetimes

| Token | Lifetime |
|---|---|
| Access | 30 minutes |
| Refresh | 7 days |

Refresh tokens rotate on use and are blacklisted after rotation.

### Rate limits

Auth endpoints (`/api/auth/login/`, `/api/users/register/`, `/api/auth/2fa/login/`) are throttled to **5 requests per minute per IP**.

---

## User Roles

| Role | Access |
|---|---|
| `CUSTOMER` | Place orders, manage own cart/profile |
| `VENDOR` | Manage own shop and products, view own orders |
| `MODERATOR` | Approve/review products and listings |
| `SUPPORT` | Read-only access to orders and user data |
| `FINANCE` | Access payment/subscription reports |
| `CATALOG_MANAGER` | Product endpoints only |
| `AGENT` | Field agent endpoints (territory, vendor onboarding) |
| `DRIVER` | Delivery management endpoints |
| `ADMIN` | Full backend access |

---

## Key API Endpoints

### Public (no auth required)

| Endpoint | Description |
|---|---|
| `GET /api/products/` | Paginated product list (active only, visible shops only) |
| `GET /api/products/<id>/` | Product detail + view count increment |
| `GET /api/products/popular/` | Top 10 most-viewed products |
| `GET /api/shops/` | Paginated shop (vendor profile) list |
| `GET /api/shops/<id>/` | Shop detail |
| `GET /api/shops/handle/<handle>/` | Shop lookup by vanity handle |
| `GET /api/vendors/<username>/` | Shop lookup by username (strips leading `@`) |
| `GET /api/vendors/premium-brands/` | Premium vendors + coming-soon brands |
| `GET /api/categories/` | Categories with active product counts |
| `GET /api/seo/sitemap-data/` | Minimal data for Next.js sitemap generator |
| `POST /api/shops/<id>/track-whatsapp-click/` | Increment vendor WhatsApp click counter |

### Vendor (requires auth, VENDOR role)

| Endpoint | Description |
|---|---|
| `GET /api/shops/mine/` | Authenticated vendor's own shop profile |
| `POST /api/products/` | Create product |
| `PATCH /api/products/<id>/` | Update own product (BOLA-guarded) |
| `DELETE /api/products/<id>/` | Delete own product (BOLA-guarded) |
| `GET /api/orders/` | Orders containing vendor's products |
| `GET /api/orders/vendor/dashboard/` | Vendor order stats summary |

### Admin (requires ADMIN role)

| Endpoint | Description |
|---|---|
| `GET /api/admin/analytics/` | Full analytics dashboard |
| `POST /api/admin/broadcast/email/` | Send email campaign to vendors |
| `GET /api/admin/storage/stats/` | Cloudinary vs R2 file counts |
| `POST /api/admin/storage/migrate/` | Migrate batch of files from Cloudinary to R2 |
| `GET /api/admin/users/` | User management |
| `PATCH /api/admin/users/<id>/role/` | Update staff role |

### Admin Panel

Django admin is at `/icyuzi-secure-portal-77X/` (path is intentionally non-standard to block bots).

---

## Shop Visibility Rules

A shop is publicly visible **only** when one of these conditions is true:

1. **Active paid plan**: `is_approved=True` AND `subscription_expiry >= today`
2. **Free 24-hour trial**: `is_approved=False` AND `created_at >= now - 24h`

Expired shops (lapsed subscription, `is_approved=True`) never re-enter the trial window.

---

## Media Storage

In production, all media is stored on **Cloudflare R2** (S3-compatible). The backend uses `django-storages` with a custom `R2MediaStorage` class in `config/storage.py`.

All four `R2_*` env vars must be set for R2 to activate. Without them, the app falls back to the local filesystem — useful for local dev without credentials.

Existing Cloudinary URLs in the database remain valid (the `R2MediaStorage.url()` method returns absolute URLs unchanged). Use the admin storage migration API to move files batch-by-batch.

---

## Email Broadcast

`POST /api/admin/broadcast/email/` supports three campaign types:

| Campaign | Description |
|---|---|
| `standard` | Plain HTML email with a custom message |
| `shop_links` | Per-vendor email with their personalised shop URL |
| `performance_report` | Per-vendor HTML report (views, orders, WhatsApp metrics, top products) |

Emails are dispatched in a background daemon thread so the HTTP response is returned immediately (202 Accepted).

---

## Deployment (Railway)

The app is deployed via Railway using Nixpacks. Migrations run at container startup (not during build) because the private MySQL network isn't available at build time.

```toml
# railway.toml
startCommand = "python manage.py migrate --noinput && gunicorn config.wsgi:application ..."
```

**Required Railway environment variables:**

```
SECRET_KEY
DATABASE_URL
R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, R2_BUCKET_NAME, R2_CUSTOM_DOMAIN
EMAIL_HOST_USER, EMAIL_HOST_PASSWORD, DEFAULT_FROM_EMAIL
GOOGLE_CLIENT_ID
FRONTEND_URL
DEEPSEEK_API_KEY          # AI shopping assistant + AI copy generation
DEBUG=False
```

**Optional Railway environment variables:**

```
DEEPSEEK_MODEL            # default: deepseek-chat
DEEPSEEK_BASE_URL         # default: https://api.deepseek.com
DEEPSEEK_TIMEOUT          # default: 20 (seconds)
GEMINI_API_KEY            # only for chat/search.py embedding rerank
```

> **Note**: Update `railway.toml` `healthcheckPath` — it still points to `/admin/login/` which now returns 404 after the admin URL was changed to `/icyuzi-secure-portal-77X/`.

---

## Security Notes

- **BOLA/IDOR protection**: All mutating viewset actions (`update`, `partial_update`, `destroy`) scope the queryset to the requesting user's own objects. Vendors receive 404 (not 403) when guessing foreign object IDs.
- **Mass assignment**: `RegisterSerializer` only accepts `CUSTOMER` or `VENDOR` roles. All other sensitive fields are `read_only`.
- **Rate limiting**: Auth endpoints are hard-capped at 5 req/min per IP via `AuthRateThrottle`.
- **Admin URL**: Non-standard path (`/icyuzi-secure-portal-77X/`) blocks automated scanners.
- **JWT**: Short-lived access tokens (30 min), rotating refresh tokens with blacklist.
- **Secret Key**: Fails fast at startup in production if `SECRET_KEY` env var is missing.
