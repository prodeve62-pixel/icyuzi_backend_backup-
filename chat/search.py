"""
Hybrid search for the Icyuzi AI Assistant — Phase 2.

Strategy (no vector DB, no PostgreSQL migration):
  1. RECALL via MySQL FULLTEXT match on (name + description) — top-50 candidates.
  2. RERANK via cosine similarity between the query embedding and each
     candidate's stored embedding (Gemini text-embedding-004, 768-dim,
     populated nightly by `manage.py embed_products`).
  3. Apply hard filters (price, category, vendor visibility).
  4. Optional personalisation boost from UserBehaviorEvent if the request
     is authenticated.
  5. Optional location boost when the user named or has revealed a district.

Falls back to keyword-only ranking when:
  * The DB is SQLite (local dev) — `MATCH(...) AGAINST` doesn't exist.
  * No products have been embedded yet.
  * Gemini embedding API is unreachable.

Public surface
--------------
hybrid_search(query, *, language='en', user=None, location=None,
              min_price=None, max_price=None, category=None, limit=8,
              request=None) -> list[dict]
    Returns the same product-dict shape produced by chat.tools._product_to_dict
    so the existing handler glue keeps working unchanged.
"""
from __future__ import annotations

import logging
import math
import os
from typing import Iterable, Optional

from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.db.models import Q
from django.utils import timezone

from products.models import Product
from products.views import _public_shop_q
from users.models import VendorProfile

from . import tools

logger = logging.getLogger(__name__)


# ─── Tunables ──────────────────────────────────────────────────────────── #

CANDIDATE_LIMIT = 50            # how many rows FTS recalls before rerank
EMBEDDING_CACHE_SECONDS = 300   # query embedding cache TTL (5 min)
# Override via GEMINI_EMBED_MODEL when Google retires the default.
# Older defaults that no longer work: 'models/text-embedding-004'.
EMBEDDING_MODEL = os.environ.get('GEMINI_EMBED_MODEL', 'models/gemini-embedding-001')
PERSONAL_BOOST = 0.10           # cosine + 0.10 if product matches a user's top category
LOCATION_BOOST = 0.15           # cosine + 0.15 if vendor is in user's district
RECENT_BEHAVIOR_DAYS = 30       # window for personalisation
W_FTS = 0.4                     # weight on (normalised) FTS score
W_VEC = 0.6                     # weight on cosine similarity


# ─── Embeddings ────────────────────────────────────────────────────────── #

def _gemini_embed(text: str) -> Optional[list[float]]:
    """Embed a single string via Gemini. Returns None on any failure."""
    if not text or not text.strip():
        return None
    api_key = os.environ.get('GEMINI_API_KEY')
    if not api_key:
        return None
    try:
        import google.generativeai as genai  # imported here to avoid hard dep
        genai.configure(api_key=api_key)
        resp = genai.embed_content(
            model=EMBEDDING_MODEL,
            content=text[:2000],
            task_type='retrieval_query',
        )
        # google-generativeai returns {'embedding': [...]} for single-content calls.
        emb = resp.get('embedding') if isinstance(resp, dict) else None
        if emb and isinstance(emb, list):
            return [float(x) for x in emb]
    except Exception as exc:
        logger.warning('Gemini query embedding failed: %s', exc)
    return None


def _query_embedding(query: str) -> Optional[list[float]]:
    """Cached Gemini embedding for a normalised query string."""
    key = f'chat:qemb:{hash(query.lower().strip())}'
    cached = cache.get(key)
    if cached is not None:
        return cached or None  # could be []
    emb = _gemini_embed(query)
    cache.set(key, emb or [], EMBEDDING_CACHE_SECONDS)
    return emb


def _cosine(a: list[float], b: list[float]) -> float:
    """Cosine similarity. Defensive against length / type mismatch."""
    if not a or not b:
        return 0.0
    n = min(len(a), len(b))
    if n == 0:
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for i in range(n):
        ai = float(a[i])
        bi = float(b[i])
        dot += ai * bi
        na += ai * ai
        nb += bi * bi
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (math.sqrt(na) * math.sqrt(nb))


# ─── FULLTEXT recall ───────────────────────────────────────────────────── #

def _fulltext_candidates(query: str, language: str) -> list[tuple[int, float]]:
    """Run MATCH(...) AGAINST(...) and return [(product_id, fts_score), ...].

    Falls back to ORM `icontains` when the DB isn't MySQL — keeps local
    SQLite dev usable.
    """
    if connection.vendor != 'mysql':
        # SQLite / Postgres dev fallback — keyword search only.
        qs = Product.objects.filter(
            Q(name_en__icontains=query)
            | Q(name_rw__icontains=query)
            | Q(description_en__icontains=query),
            is_active=True,
        ).values_list('id', flat=True)[:CANDIDATE_LIMIT]
        return [(int(pid), 1.0) for pid in qs]

    # Pick the index matching the user's language; fall back to the other
    # language so an English query against a Kinyarwanda-only catalog still
    # returns rows.
    primary_cols = ('name_en', 'description_en') if language != 'rw' else ('name_rw', 'description_rw')
    fallback_cols = ('name_rw', 'description_rw') if language != 'rw' else ('name_en', 'description_en')

    sql = (
        f"SELECT id, MATCH({primary_cols[0]}, {primary_cols[1]}) AGAINST (%s IN NATURAL LANGUAGE MODE) AS s1, "
        f"MATCH({fallback_cols[0]}, {fallback_cols[1]}) AGAINST (%s IN NATURAL LANGUAGE MODE) AS s2 "
        f"FROM products_product "
        f"WHERE is_active = TRUE AND ("
        f"  MATCH({primary_cols[0]}, {primary_cols[1]}) AGAINST (%s IN NATURAL LANGUAGE MODE) "
        f"  OR MATCH({fallback_cols[0]}, {fallback_cols[1]}) AGAINST (%s IN NATURAL LANGUAGE MODE) "
        f") ORDER BY (s1 + s2) DESC LIMIT %s"
    )

    try:
        with connection.cursor() as cur:
            cur.execute(sql, [query, query, query, query, CANDIDATE_LIMIT])
            rows = cur.fetchall()
    except Exception as exc:
        # FULLTEXT may not exist yet (pre-migration) or query may be too short
        # (default ft_min_word_len=4 on MySQL). Fall back to icontains.
        logger.info('FULLTEXT search fell back to icontains: %s', exc)
        qs = Product.objects.filter(
            Q(name_en__icontains=query)
            | Q(name_rw__icontains=query)
            | Q(description_en__icontains=query)
            | Q(description_rw__icontains=query),
            is_active=True,
        ).values_list('id', flat=True)[:CANDIDATE_LIMIT]
        return [(int(pid), 1.0) for pid in qs]

    if not rows:
        return []
    raw_max = max((r[1] or 0) + (r[2] or 0) for r in rows) or 1.0
    return [
        (int(r[0]), ((r[1] or 0) + (r[2] or 0)) / raw_max)
        for r in rows
    ]


# ─── Personalisation + location signals ────────────────────────────────── #

def _user_top_category_ids(user, *, days=RECENT_BEHAVIOR_DAYS, limit=3) -> set[int]:
    """Categories the user has engaged with recently (likes / orders / clicks)."""
    if not user or not getattr(user, 'is_authenticated', False):
        return set()
    from datetime import timedelta
    from django.db.models import Count
    from .models import UserBehaviorEvent

    cutoff = timezone.now() - timedelta(days=days)
    rows = (
        UserBehaviorEvent.objects
        .filter(user=user, created_at__gte=cutoff, product__category__isnull=False)
        .values('product__category')
        .annotate(c=Count('id'))
        .order_by('-c')[:limit]
    )
    return {r['product__category'] for r in rows if r.get('product__category')}


def _user_primary_district_id(user) -> Optional[int]:
    """Cheap "where do they shop" heuristic: most-frequent vendor district
    from the user's recent orders. Returns None when there's no signal.
    """
    if not user or not getattr(user, 'is_authenticated', False):
        return None
    from django.db.models import Count
    try:
        from orders.models import OrderItem
    except Exception:
        return None
    rows = (
        OrderItem.objects
        .filter(order__customer=user, product__vendor__vendor_profile__district__isnull=False)
        .values('product__vendor__vendor_profile__district')
        .annotate(c=Count('id'))
        .order_by('-c')[:1]
    )
    if not rows:
        return None
    return rows[0]['product__vendor__vendor_profile__district']


def _resolve_location_district_id(location_text: Optional[str]) -> Optional[int]:
    """Match a free-form location string to a District by name (en/rw)."""
    if not location_text:
        return None
    try:
        from locations.models import District
    except Exception:
        return None
    txt = location_text.strip().lower()
    if not txt:
        return None
    row = District.objects.filter(
        Q(name_en__iexact=txt) | Q(name_en__icontains=txt)
    ).values_list('id', flat=True).first()
    return row


# ─── Public API ────────────────────────────────────────────────────────── #

def hybrid_search(
    query: str,
    *,
    language: str = 'en',
    user=None,
    location: Optional[str] = None,
    min_price=None,
    max_price=None,
    category: Optional[str] = None,
    limit: int = 8,
    request=None,
) -> list[dict]:
    """Hybrid (FTS + embedding rerank) product search. Returns dicts shaped
    by chat.tools._product_to_dict.
    """
    query = (query or '').strip()
    if not query:
        return []

    # 1. Recall
    candidates = _fulltext_candidates(query, language)
    if not candidates:
        return []

    candidate_ids = [pid for pid, _ in candidates]
    fts_score_by_id = {pid: s for pid, s in candidates}

    # 2. Hard filters
    visible_vendor_ids = list(
        VendorProfile.objects.filter(_public_shop_q())
        .values_list('user_id', flat=True)
    )
    qs = (
        Product.objects.filter(
            id__in=candidate_ids,
            is_active=True,
            vendor_id__in=visible_vendor_ids,
        )
        .select_related('vendor__vendor_profile', 'category')
        .prefetch_related('images')
    )
    if min_price is not None:
        qs = qs.filter(price__gte=min_price)
    if max_price is not None:
        qs = qs.filter(price__lte=max_price)
    if category:
        qs = qs.filter(category__name_en__icontains=category)

    products = list(qs)
    if not products:
        return []

    # 3. Rerank
    qemb = _query_embedding(query)
    top_categories = _user_top_category_ids(user)
    primary_district = _user_primary_district_id(user)
    requested_district = _resolve_location_district_id(location)
    boost_district_id = requested_district or primary_district

    scored = []
    for p in products:
        fts = fts_score_by_id.get(p.id, 0.0)
        cos = 0.0
        if qemb and p.embedding:
            try:
                cos = _cosine(qemb, p.embedding)
            except Exception:
                cos = 0.0
        score = W_FTS * fts + W_VEC * cos

        # Personalisation: user's recent categories
        if p.category_id and p.category_id in top_categories:
            score += PERSONAL_BOOST

        # Location: vendor in user's (or requested) district
        if boost_district_id:
            try:
                vp = p.vendor.vendor_profile
                if vp and vp.district_id == boost_district_id:
                    score += LOCATION_BOOST
            except Exception:
                pass

        scored.append((score, p))

    scored.sort(key=lambda t: t[0], reverse=True)
    top = [p for _, p in scored[:limit]]
    return [tools._product_to_dict(p, request) for p in top]
