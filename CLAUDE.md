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
| `users` | Custom `User` model, `VendorProfile`, roles, JWT auth, 2FA, Google OAuth, subscriptions, storefront content models |
| `products` | `Product`, `Category`, `ProductComment`, `Review`; `ShopViewSet` = vendor profile public API; `storefront.py` = the shop-details page API |
| `orders` | `Order`, `OrderItem`, `OrderStatusHistory`; guest checkout + WhatsApp orders |
| `analytics` | Admin analytics dashboard — vendor performance, revenue, WhatsApp metrics |
| `agents` | Admin-only APIs: storage migration (Cloudinary→R2), broadcast email, agent territory |
| `notifications` | Email broadcast campaigns + HTML email templates |
| `locations` | Rwanda geographic reference (Province → District → Sector) |
| `cart` | Shopping cart |
| `delivery` | Driver management + delivery tracking |
| `likes` | Product favourites |
| `chat` | **AI Shopping Assistant** — `POST /api/chat/`, MCP tool-calling loop, session memory, hybrid product search. Not vendor–customer messaging. |
| `assistant` | AI provider credential pool + rate-limit-aware router. Admin-managed models/keys; no redeploy to add one. |
| `shares` | Social share event tracking |
| `reports` | User-submitted content reports |
| `app_settings` | Dynamic site-wide settings managed from admin — APK download link + the runtime maintenance switch |
| `store_templates` | Website design per shop (`<handle>.icyuzi.rw`): template catalogue, per-shop assignment + admin lock |
| `config` | Django settings, root URLs, WSGI, R2 storage backend, image utils |

---

## Critical Files

| File | What to Know |
|---|---|
| `config/settings.py` | All settings. `SECRET_KEY` from env; fails at startup in production if missing. |
| `config/urls.py` | Root URL conf. Admin is at `/icyuzi-secure-portal-77X/` (NOT `/admin/`). |
| `config/security_middleware.py` | `NoIndexMiddleware` — `X-Robots-Tag: noindex, nofollow, noarchive` on every response (this host serves no public pages; Google had indexed the admin login). Don't swap it for robots.txt `Disallow: /` — that hides the noindex and keeps indexed URLs listed. `AdminLoginThrottleMiddleware` — 429 after `ADMIN_LOGIN_MAX_FAILURES` (5) failed admin logins per IP or per username within `ADMIN_LOGIN_WINDOW_SECONDS` (900). Tests: `config/test_security_middleware.py` (7). |
| `config/storage.py` | `R2MediaStorage` — custom backend; `.url()` returns Cloudinary URLs unchanged. |
| `users/models.py` | `User` (AbstractUser + role/2FA fields), `VendorProfile`, `VendorSubscription`, and the storefront content models (gallery, FAQs, highlights, hours, policies, promotions, followers, newsletter). |
| `users/storefront_serializers.py` | Serializers for the storefront content models. Kept out of `users/serializers.py` so `products/storefront.py` can import them without the auth serializer graph. |
| `users/permissions.py` | All custom permission classes: `IsAdminRole`, `IsOwnerOrReadOnly`, `require_role()`, etc. |
| `users/throttles.py` | `AuthRateThrottle` — 5/min per IP, applied to login/register/2fa-login. |
| `users/serializers.py` | `RegisterSerializer` — only `CUSTOMER`/`VENDOR` allowed at registration. |
| `products/views.py` | `ProductViewSet`, `ShopViewSet`, `CategoryViewSet`. Shop visibility enforced via `_public_shop_q()`. |
| `products/storefront.py` | The whole shop-details page: `GET /api/shops/<pk>/storefront/`, follow, newsletter, gallery, promotion images, and the owner-only section editor. |
| `products/filters.py` | `ProductFilter` — DRF filter class for product list. |
| `products/pagination.py` | `FlexiblePageNumberPagination`, `AdminPagination`, `StandardResultsSetPagination` |
| `orders/views.py` | `OrderViewSet` — guest checkout supported; only admins can delete orders. |
| `analytics/views.py` | `AnalyticsDashboardView` — uses `OrderItem`-based counting to avoid timezone bugs. |
| `agents/storage_views.py` | `StorageStatsView`, `StorageMigrateView` — Cloudinary→R2 batch migration. |
| `app_settings/views.py` | `AppDownloadView` + `MaintenanceModeView` — the maintenance switch the frontend's edge middleware polls. |
| `notifications/email_broadcast.py` | `BroadcastEmailView` — three campaign types, runs in daemon thread. |
| `assistant/models.py` | `AIProviderCredential` (the pool), `AIRequestLog` (per-attempt trace). |
| `assistant/router.py` | `run_completion()` — failover across credentials on real 429s. Never predicts a rate limit. |
| `chat/agent.py` | Tool-calling loop. Raises `AgentUnavailable`; the view falls back. |
| `chat/mcp_client.py` | Sync MCP client + schema-aware argument coercion. |
| `chat/internal_views.py` | `/api/internal/assistant/*` — shared-secret data API for the MCP server. |
| `mcp_server/server.py` | Separate FastMCP service (own Railway deploy). Does not import Django. |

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

## Shop Handles & Subdomains (`users/handles.py`)

Every shop lives at `https://<handle>.icyuzi.rw`. **Build every shop link with
`users.handles.shop_url(handle)`** — emails, the AI assistant's shop cards and the
`shop_url` field on `VendorProfileSerializer` / storefront related-store rows all do.
Never write `f'{FRONTEND_URL}/@{handle}'` again.

- A handle is a DNS label: lowercase a–z, 0–9, hyphen, 3–63 chars, no leading or
  trailing hyphen, no `--` in places 3–4 (`xn--`), not in `RESERVED_HANDLES`.
  `handle_problem()` says why one fails. The frontend mirrors the list in
  `src/lib/shopUrl.js` — keep both identical.
- Enforced on every write path: `VendorProfileSerializer.validate_handle`, the agent
  `register_vendor` view, and the Django admin form. **Not** as a model-field
  validator — that would block admins from saving any other field on a legacy shop.
- **Grandfathered handles** (saved under the old `^[a-z0-9_-]+$` rule) still work:
  re-sending the unchanged value passes validation, and `shop_url()` falls back to
  `<FRONTEND_URL>/store/<handle>` for them. List them with
  `python manage.py report_unsafe_handles [--csv]` (read-only, suggests unique
  DNS-safe replacements).
- Shop subdomains call this API cross-origin with credentials:
  `CORS_ALLOWED_ORIGIN_REGEXES = [r'^https://[a-z0-9-]+\.icyuzi\.rw$']` and
  `CSRF_TRUSTED_ORIGINS` has `https://*.icyuzi.rw`. `ALLOWED_HOSTS` is already `*`.
- `CSRF_COOKIE_DOMAIN` / `SESSION_COOKIE_DOMAIN` are env-driven and unset by default.
  Set them to `.icyuzi.rw` **only** once the frontend talks to `api.icyuzi.rw` — from
  the Railway host the browser would drop every Set-Cookie. JWT cookies already widen
  to `.icyuzi.rw` per request (`users/cookies.py`).
- `SHOP_ROOT_DOMAIN` (default `icyuzi.rw`) — override for a staging zone.
- **Shop website checkout.** `<handle>.icyuzi.rw/checkout` posts to `POST /api/orders/` with
  `checkout_channel: 'shop_website'`. For those orders (or any whose `Origin` is a shop
  subdomain — `users.handles.shop_handle_from_origin`), `pay_on_delivery` is rejected unless
  `VendorProfile.accepts_pay_on_delivery` is true (default **False**, vendor-editable via
  `PATCH /api/shops/<id>/`). `pay_now` (MoMo to the vendor's number) is always accepted.
  Marketplace orders are unaffected. A website guest must give an email (400 otherwise).
- **New-order emails** (`orders/emails.py → send_order_placed_emails`): right after
  `POST /api/orders/` the view sends, through Django's mail backend (Resend in production),
  an "order received" email to the customer (items, total, MoMo number + dial code or
  pay-on-delivery note) and a "new order" email to the vendor (customer contact, items, link
  to `/dashboard/vendor/orders/<id>`). Website orders are branded as the shop's and the
  customer's reply goes to the shop. These no longer go through the frontend's `/api/email`
  route. Tests: `orders/test_shop_website_checkout.py` (15).

Tests: `users/test_handles.py`.

---

## Storefront API (`products/storefront.py`)

The public shop-details page is a **headless storefront**: the frontend assumes
nothing exists and renders a section only when this API returns data for it.

```
GET  /api/shops/<pk>/storefront/                  full page payload (public)
GET  /api/shops/handle/<handle>/storefront/       same, resolved by vanity handle
POST /api/shops/<pk>/follow/                      toggle follow (auth)
POST /api/shops/<pk>/newsletter/                  subscribe an email (public, opt-in only)
GET/POST   /api/shops/<pk>/gallery/               list / upload gallery images
PATCH/DELETE /api/shops/<pk>/gallery/<image_pk>/  caption + order / remove
POST/DELETE  /api/shops/<pk>/promotions/<id>/image/   banner image
GET/PUT  /api/shops/<pk>/storefront/content/      owner-only section editor
                                                  (faqs, highlights, business_hours,
                                                   policies, promotions, social_links)
```

### The `sections` map

The payload's `sections` dict is the **single source of truth for "does this
section render?"**. The frontend builds its sticky nav tabs from it instead of
re-deriving an emptiness rule per section. Add a section → add its flag here,
or the tab will never appear.

### Content editor semantics

`PUT .../storefront/content/` accepts any subset of the section keys; omitted
sections are untouched. Each section present is **synced by id**: rows with a
known id are updated in place, rows without one are created, rows no longer
listed are deleted.

- Do **not** revert this to delete-all-then-recreate. New primary keys would
  orphan the banner image uploaded against a promotion.
- An id belonging to another shop is ignored, not honoured.
- Deletes run **before** inserts — `VendorBusinessHour` is unique on
  `(vendor, day)`, so moving a weekday onto a new row collides otherwise.

### Storefront querysets

`_shop_products_qs()` excludes imageless products, matching what the paginated
grid asks for with `?require_images=true`. Without it a product mid-upload
shows as a blank card in the Featured rail while the grid correctly hides it.

Per-category counts must use `Count('id', distinct=True)` off a **clean**
queryset — the join to `images` fans a product with N images into N rows.

Featured / New Arrivals are suppressed below `MIN_PRODUCTS_FOR_RAILS` (4), and
Featured is capped at half the catalogue so New Arrivals still has something
left. New Arrivals excludes anything already featured.

### Opening hours and `open_now`

Vendors type **Kigali wall-clock** hours, but `TIME_ZONE` is UTC.
`compute_open_now()` shifts "now" to `SHOP_TZ` (fixed UTC+2 — Rwanda has no
DST) before comparing, handles windows that cross midnight and the Kigali
weekday rolling over two hours before UTC's. It runs on the serialised rows,
so `_storefront_payload` recomputes it on **every read** — the page cache
would otherwise freeze it for `CACHE_TTL`. None (not False) when the vendor
set no hours for today. The storefront frontend computes the same status
client-side in Kigali time and refreshes it every minute.

Tests: `products/test_storefront.py` (36). The class sets a temp `MEDIA_ROOT` —
keep it, or upload tests write into the repo's `media/`.

---

## Price Freshness (`products/price_freshness.py`)

Vendors leave prices untouched for months, so every product records
`price_confirmed_at`: set by `Product.save()` when `price` / `original_price`
actually change (compared by value), and when the vendor confirms. Unlike
`updated_at`, a stock or description edit doesn't move it.

- `price_status` on product payloads: `fresh` < `PRICE_AGING_DAYS` (30) ≤ `aging` <
  `PRICE_STALE_DAYS` (60) ≤ `stale`. The frontend shows a "check with the seller" note
  for aging/stale. **Nothing is hidden or demoted.**
- `products/price_views.py`:
  `GET|PATCH /api/vendor/prices/` (own products; bulk save; `?summary=1` = counts only),
  `POST /api/vendor/prices/confirm/` (confirm all), and the public
  `GET|POST /api/vendor/prices/confirm-link/` — the reminder email's signed link
  (salt `price-confirm`, `PRICE_CONFIRM_LINK_DAYS`). The link can only **confirm**,
  never change prices, so a forwarded email can't rewrite a catalogue.
- `manage.py send_price_reminders [--dry-run] [--limit N]` — emails public shops with
  at least one active product older than 30 days, at most every
  `PRICE_REMINDER_EVERY_DAYS` (14) per shop (`VendorProfile.price_reminder_sent_at`).
  **Schedule it daily on Railway:** new service from this repo → Settings → Cron
  Schedule `0 7 * * *` (09:00 Kigali), start command
  `python manage.py send_price_reminders`, same env vars as the API.
- **Admin "Send now"** — the Broadcast page's "Price reminders" option:
  `GET /api/admin/price-reminders/` (due shops + shops waiting out the gap) and
  `POST /api/admin/price-reminders/send/` `{shop_ids?}` → 202, sends in a thread
  (`products/price_admin_views.py`). It and the command share `products/price_reminders.py`:
  `send_reminder()` first **claims** the shop with a conditional UPDATE on
  `price_reminder_sent_at`, so two senders never email a shop twice; a failed send
  releases the claim.
- `User.last_seen_at` — last signed-in request, written by `JWTCookieAuthentication`
  at most every `LAST_SEEN_EVERY_MINUTES` (15) from the row it already loaded.
  `last_login` can't answer "when did this vendor last open the dashboard": token
  logins don't update it and a refresh token keeps them signed in for a week.

Tests: `products/test_price_freshness.py` (22).

### Seller Activity (`products/seller_activity.py`, IsAdminRole)
```
GET  /api/admin/seller-activity/          summary + page of shops
     ?status=all|active|inactive|never|stale|up_to_date|no_products  ?search=  ?ordering=last_seen|-last_seen|stale|last_price|-last_price
POST /api/admin/seller-activity/remind/   {"kind": "prices"|"inactive", "shop_ids": [...]} → 202 {queued, skipped, every_days}
```
Per shop: last dashboard visit (`User.last_seen_at`), active products, out-of-date prices,
last price confirmation, subscription, last reminders. `prices` reuses `price_reminders.send_reminder`
(same 14-day claim). `inactive` = "we haven't seen you" email (new orders since last visit, stale
prices, dashboard link), at most every `ACTIVITY_REMINDER_EVERY_DAYS` (7), claimed on
`VendorProfile.activity_reminder_sent_at` (migration users/0052). Both send in a daemon thread.
Tests: `products/test_seller_activity.py` (7).

---

## Store Website Templates (`store_templates/`)

A shop's own website can use one of several designs; the designs are frontend
code (`src/components/shop-templates/`), this app stores which exist and who
uses which. The marketplace page (`/@handle`) never uses one.

- `StoreTemplate` (slug, name, description, best_for, preview_image,
  is_active, is_default — exactly one, sort_order). `default` = the existing
  storefront design: it can't be disabled and is the fallback.
- `ShopTemplateAssignment` — one per shop: template, `is_locked`, assigned_by.
  **No row = standard design.** A separate table, so VendorProfile is unchanged.
- `services.effective_template_slug(shop)` is the only resolver: missing row
  or disabled template → `default`. The storefront payload's `template` key is
  computed outside the page cache (like `open_now`).
- New shops get the default template via a `post_save` signal on VendorProfile.
- Catalogue: `store_templates/catalog.py` (22 templates), seeded by migrations 0002–0004, 0006 and
  `manage.py sync_store_templates` (creates/refreshes text, never touches
  is_active / is_default).

```
GET  /api/store-templates/                     active templates (public)
GET  /api/shops/handle/<h>/template/           a website's design (public)
GET/PUT /api/vendor/store-template/            own shop only; 403 code=template_locked
GET  /api/admin/store-templates/               all + shop_count          (IsAdminRole)
PATCH /api/admin/store-templates/<slug>/       is_active / is_default / text
GET  /api/admin/store-templates/shops/         ?search= ?template= ?locked=
PUT  /api/admin/store-templates/shops/<pk>/    {"template"?, "is_locked"?}
```

**Plans decide who may *apply* a design** (`services.template_access` / `template_blocker`,
enforced on `PUT /api/vendor/store-template/`). Previewing is free for everyone.
- The standard/default design: always free (and re-saving the design already live is always allowed).
- Any other design: a running paid plan (Basic/VIP/Enterprise; a FREE_TRIAL grant or the
  first-day trial is not paid) → else 403 `code=subscription_required`.
- `StoreTemplate.is_premium` designs: VIP or Enterprise → else 403 `code=premium_required`.
  Six are premium by migration 0005 (premium-brand, beauty-glow, imigongo-artisan,
  electro-showroom, hotel-stay, tour-safari); admins toggle it (`PATCH … {"is_premium"}`).
  The default design can't be premium. Admin assignment is never plan-checked.
- `GET /api/vendor/store-template/` returns `access {plan, plan_label, can_change, can_use_premium}`.
  A shop whose plan lapses keeps the design it already has.

Tests: `store_templates/tests.py` (29). Tests skip migrations, so test classes
call `seed_store_templates()` themselves.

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

## Web Visitors vs Cloudflare (`analytics/`)

`POST /api/analytics/track-visit/` takes `{visitor_id, host, path}`. `visitor_id` is a random
id the browser keeps in localStorage (`icyuzi_vid`); dedupe is per visitor_id for 30 min,
falling back to IP only when it's missing. **Never go back to IP-only dedupe** — Rwandan
carriers put thousands of phones behind a few public IPs (CGNAT), which made the dashboard
show ~250 visitors when Cloudflare saw ~3,000. Obvious bot user agents (incl. HeadlessChrome)
get a 204 and no row.

Dashboard overview: `web_visitors` = distinct visitor_id (+ legacy rows with none),
`web_visits` = rows, `cloudflare` = `analytics/cloudflare.py → fetch_traffic()`:
Cloudflare GraphQL Analytics, no dimensions so `uniques` matches Cloudflare's own dashboard
(hourly dataset ≤ 3 days back, daily beyond), cached 10 min, None on any error.
Env: `CLOUDFLARE_API_TOKEN` (Zone → Analytics → Read) and `CLOUDFLARE_ZONE_ID`; unset = card hidden.
The two numbers never match: Cloudflare counts IPs (bots included, shared IPs once), we count browsers.
Tests: `analytics/test_visitors.py` (12).

**KPI detail panels** — `GET /api/admin/dashboard/kpi/<metric>/?start_date&end_date[&group_by]`
(`analytics/kpi_details.py`, IsAdminRole, 60 s cache). Metrics: revenue, orders, system_orders,
whatsapp_orders, whatsapp_clicks, visitors, cloudflare, downloads, active_sellers, new_sellers,
active_users. One shape for all: `{metric, title, unit, total, note, series{group_by, lines, points},
stats[], breakdowns[{title, unit, kind?, rows[{label, value, sub?}]}], recent{title, rows}}` — the
frontend renders every metric with one drawer, so keep the shape. Orders still count through
OrderItem. Cloudflare's panel uses `cloudflare.fetch_details()` (series + countries + browser/bot
families). Tests: `analytics/test_kpi_details.py` (6).

---

## Admin People Panels (`users/admin_people_views.py`)

```
GET /api/users/admin/users/<id>/   (alias /api/admin/users/<id>/)   one user: contact, account, shop, orders summary
GET /api/admin/orders/<id>/customer/                                 who placed an order
```

`IsStaffRole`. The order form returns `{type: 'registered', user}` or, for a guest,
`{type: 'guest', guest}` — the order's contact details plus every other guest order
with the same email (case-insensitive) or phone, since a guest has no other identity.
`orders.total_spent` excludes cancelled orders. Tests: `users/test_admin_people.py` (7).

---

## Maintenance Switch

`GET /api/settings/maintenance/` — **public and unauthenticated on purpose**: the
frontend's edge middleware calls it for every visitor (behind a 30s per-isolate
cache) to decide whether to serve the site or the `/maintenance` notice. Returns
`{ enabled, maintenance_mode, since, updated_at, updated_by }` — `enabled` and
`maintenance_mode` are the same value under two names, because the deployed
frontend middleware reads `maintenance_mode` and this API deploys separately
from it. Dropping either key silently stops the notice working for one reader.

`POST|PUT|PATCH /api/settings/maintenance/` — admin only (`IsAdminRole`), body
`{"enabled": true|false}`. Anything that isn't recognisably a boolean is a 400,
so a typo can never read as "yes, take the site down".

The flag lives on the `PlatformSettings` singleton, so admins flip it from
`/dashboard/admin/maintenance` with no redeploy. `set_maintenance()` stamps
`maintenance_started_at` only on the off→on edge, so re-saving while it is
already on doesn't restart the clock the dashboard shows.

Tests: `app_settings/tests.py` (11 — the switch, plus the `wait_for_db` start gate).

---

## Storage Migration (Cloudinary → R2)

`GET /api/admin/storage/stats/` — counts files per model/field, split by Cloudinary vs R2.

`POST /api/admin/storage/migrate/` — migrates up to `batch_size` (default 20, max 50) Cloudinary files in one call. Returns `{ migrated, failed, remaining, done, errors[] }`.

Covered models: `ProductImage.image`, `VendorProfile.{profile_image,cover_image,tin_file}`, `Category.image`, `VendorSubscription.payment_proof`, `TargetedPremiumBrand.{logo,cover_image}`.

---

## AI Assistant

One assistant, one chat box. **The end user never sees which model or key handled a
request** — no model/provider field appears in the UI or the API response. That is a
hard requirement, not a preference; `assistant/tests/test_chat_endpoint.py` asserts it.

### Request path

```
POST /api/chat/  (alias /api/assistant/chat/)
  → chat/agent.py        model + MCP tools decide what to look up
      → assistant/router.py    picks a credential, fails over on 429
      → chat/mcp_client.py     executes tool calls against the MCP service
          → mcp_server/        FastMCP service (separate Railway deploy)
              → /api/internal/assistant/*   hybrid search + chat/tools.py
  ↓ AgentUnavailable / AllCredentialsBusy
  → rule-based fallback: classify_intent → handle_* → optional LLM grounding
```

The fallback is load-bearing. If MCP is down or every credential is rate limited,
the assistant still answers from the database. Never remove `classify_intent` or the
`handle_*` functions in `chat/views.py` — they are the floor, not dead code.

### Credential pool

Django admin → **AI Assistant → AI provider credentials**. Add a model or key there;
no redeploy. Keys are write-only in admin (masked everywhere, password widget on the
form, excluded from `search_fields`).

- **Model rotation is the first line of defence.** Different models on one key
  normally get independent rate buckets, so 4–6 models on a single key multiplies
  throughput before a second key matters.
- Failover is **reactive only** — it responds to real 429s and never assumes a
  requests-per-minute number, because providers don't publish one and change it.
- `priority` orders tiers; equal priorities round-robin by `last_used_at`. Within one
  conversation turn the router pins the credential that already answered (`prefer=`).
- 429 → 60s cooldown · 401/403 → deactivate · 404/410 → deactivate (model retired or
  not entitled) · timeout/5xx → 15s, escalating to 10min after 3 strikes.

Watch for repeated `RATE LIMITED` lines from the `assistant` logger — that's the
signal to add another model or key. `AIRequestLog` in admin has the same data.

```bash
python manage.py seed_ai_credentials          # from env, idempotent, first deploy only
python manage.py assistant_trace "find me a phone under 200,000 RWF"
python manage.py test --settings=config.test_settings assistant
```

`assistant_trace` prints the credential, every failover, every tool call and the
final answer — the fastest way to see whether rotation is working.

### Env vars

| Var | Where | Purpose |
|---|---|---|
| `MCP_SERVER_URL` | Django | MCP service URL. Unset = rule-based fallback, not an outage. |
| `INTERNAL_API_TOKEN` | Django | Shared secret for `/api/internal/assistant/*`. Unset = fails closed. |
| `DJANGO_API_BASE_URL` | MCP | Django API root, including `/api`. |
| `DJANGO_API_TOKEN` | MCP | Must equal `INTERNAL_API_TOKEN`. |
| `NVIDIA_API_KEY` | Django | Seeding only. Runtime keys come from the pool. |

**Never hardcode an API key.** Everything goes through the admin-managed pool or env.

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

- Railway runs `python manage.py wait_for_db && python manage.py migrate --noinput && gunicorn ...` at container startup.
- `wait_for_db` exists because Railway's private DNS (`mysql.railway.internal`) can resolve a moment *after* the container starts. Losing that race killed the boot with `(2003, "Can't connect to MySQL server ... Name or service not known")`, and once `restartPolicyMaxRetries` was spent the whole API answered "Application not found". It retries for 90s, then exits non-zero with the last error — it is a pause for a slow network, not a cure for a stopped database.
- **If `wait_for_db: waiting up to …` is absent from a deploy log, this command did not run**, which means a Custom Start Command in the Railway dashboard is overriding `railway.toml` and the `Procfile`. The same line prints the host from `DATABASE_URL`, and a failure says whether that name resolved — a stale hostname (recreated database service) and an unreachable network look identical without it.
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
| The rule-based path in `chat/views.py` | `classify_intent` + `handle_*` are the assistant's fallback when MCP is down or every credential is rate limited. Deleting them means the chat box goes dark under load. |
| The `/api/chat/` response shape | The live `FloatingChatbot.jsx` reads `text`, `products`, `shops`, `suggestions`, `corrected_query`, `session_id`, `assistant_busy`. Adding a model/provider field would break the "user never sees the model" requirement. |
| Admin URL `/icyuzi-secure-portal-77X/` | Must also update `railway.toml` healthcheckPath if changed. |
| `GET /api/settings/maintenance/` being public | The frontend middleware calls it anonymously on the edge for every visitor. Putting auth on it makes every lookup fail, and the middleware fails open — the maintenance notice would silently stop working. |
| The `sections` map in `products/storefront.py` | The frontend builds its storefront nav tabs from it and gates every section on it. Dropping a key silently removes that section from the live page. |
| Id-aware sync in `storefront_content` | Reverting to delete-and-recreate mints new PKs on every save and orphans promotion banner images. |
| `users/handles.py` rule + `RESERVED_HANDLES` | A handle is a hostname now. Loosening the regex lets a vendor save a handle no browser can resolve; the frontend copy in `src/lib/shopUrl.js` must change in step. |
| `_shop_products_qs()` excluding imageless products | Keeps the Featured / New Arrivals rails consistent with the product grid's `?require_images=true`. Removing it puts blank cards on live storefronts. |
