# Icyuzi Marketplace MCP Server

Exposes Icyuzi Market as [MCP](https://modelcontextprotocol.io) tools over Streamable
HTTP. Any MCP client can use it; the Icyuzi AI Shopping Assistant is the first
consumer, not the only possible one — that reusability is why this is a separate
service rather than functions wired into a single Django view.

## Tools

| Tool | Purpose |
|---|---|
| `search_products` | Search by keyword, category and price range (a shopper's budget) |
| `get_product_details` | Price, seller, description, stock for one product |
| `compare_products` | Two or three products side by side, with comparison badges |
| `get_vendor_profile` | Shop details, verification status, and its listings |
| `find_shops` | Shops by what they sell, name, category or location |
| `list_categories` | Category names available on the marketplace |
| `get_recommendations` | Category- and budget-driven suggestions |
| `get_platform_info` | Payment, delivery, returns, vendor subscription facts |

Every tool returns `{found, <data>, message}`. Empty results and unknown IDs are
normal return values with a readable `message`, never exceptions — a model handles
`"No products matched X"` gracefully and a stack trace not at all.

## Data path

The server does **not** import Django. It calls the Django service over HTTP:

```
MCP tool → /api/internal/assistant/*  (shared-secret) → chat/search.py::hybrid_search
                                                      → chat/tools.py serialisers
```

Those internal endpoints exist because `hybrid_search` — MySQL FULLTEXT recall,
embedding rerank, location boost — has no public REST route. Pointing this server at
the public `/api/products/?search=` would quietly downgrade every lookup to substring
matching.

## Configuration

| Variable | Required | Purpose |
|---|---|---|
| `DJANGO_API_BASE_URL` | yes | Django API root **including `/api`** |
| `DJANGO_API_TOKEN` | yes | Must equal `INTERNAL_API_TOKEN` on the Django service |
| `PORT` | no | Listen port (default 8080; Railway sets this) |
| `HOST` | no | Bind address (default `0.0.0.0`) |
| `DJANGO_API_TIMEOUT` | no | Per-request timeout in seconds (default 20) |

## Running locally

```bash
pip install -r requirements.txt

DJANGO_API_BASE_URL=http://localhost:8000/api \
DJANGO_API_TOKEN=<INTERNAL_API_TOKEN> \
python server.py
```

Then point Django at it with `MCP_SERVER_URL=http://localhost:8090`.

## Testing

```bash
DJANGO_API_BASE_URL=http://localhost:8000/api \
DJANGO_API_TOKEN=<INTERNAL_API_TOKEN> \
python smoke_test.py
```

Exercises every tool against real data, plus deliberate empty-result and bad-ID cases.
Exits non-zero if any tool misbehaves or the backend is unreachable.

## Deployment (Railway)

A **second service on the same repo** as the Django backend:

1. New service → same repo → **Root Directory** `mcp_server`
2. Set `DJANGO_API_BASE_URL` and `DJANGO_API_TOKEN`
3. Deploy — `railway.toml` here provides the start command and health check
4. On the **Django** service, set `MCP_SERVER_URL` to this service's public URL

If this service is down or `MCP_SERVER_URL` is unset, the assistant falls back to its
rule-based pipeline and keeps answering. Deploying it is safe in either order.
