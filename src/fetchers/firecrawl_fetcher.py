"""FireCrawl fetcher: investor letters / research sites -> web_documents + ChromaDB.

Async crawl model:
    POST /v1/crawl  -> jobId
    GET  /v1/crawl/{jobId}  (poll until status == 'completed')

For each page returned:
  - hash content (SHA-256), skip if we've already stored that body
  - INSERT OR IGNORE into web_documents (UNIQUE url)
  - chunk markdown -> embed into ChromaDB with source_type='web_document'

Watermark per domain advances on every successful crawl. We do NOT cap by date
inside the fetcher because FireCrawl's crawl endpoint doesn't accept a date
filter — instead we rely on URL uniqueness + content hash to dedupe.

Free-tier guardrails:
  - Hard cap 40 pages/domain (5 domains * 40 = 200/week, leaves 300 of 500/month).
  - 60s sleep + single retry on 429.
  - 300s poll timeout per crawl job — skip on hang.
"""
from __future__ import annotations

import hashlib
import logging
import sqlite3
import time
from datetime import datetime
from typing import Optional

from src.database import (
    batch_insert,
    read_watermark,
    write_watermark,
)
from src.fetchers._base import FetchResult, get_http_session
from src.vector_store import add_chunks, chunk_text, get_collection

logger = logging.getLogger(__name__)
PROVIDER = "firecrawl"

WEB_DOC_INSERT = """
INSERT OR IGNORE INTO web_documents
    (url, domain, title, author, published, content_hash, char_count)
VALUES (?, ?, ?, ?, ?, ?, ?)
"""

PAGE_LIMIT_PER_DOMAIN = 40
POLL_INTERVAL_S       = 5
POLL_TIMEOUT_S        = 300
RETRY_429_SLEEP_S     = 60


def _headers(cfg) -> dict:
    return {
        "Authorization": f"Bearer {cfg.FIRECRAWL_API_KEY}",
        "Content-Type": "application/json",
        "User-Agent": "investment-system/1.0",
    }


def _start_crawl(session, cfg, url: str, depth: int) -> Optional[str]:
    """POST /v1/crawl — returns jobId or None on failure."""
    endpoint = f"{cfg.FIRECRAWL_BASE_URL.rstrip('/')}/v1/crawl"
    payload = {
        "url": url,
        "limit": PAGE_LIMIT_PER_DOMAIN,
        "maxDepth": depth,
        "scrapeOptions": {"formats": ["markdown"]},
    }
    resp = session.post(endpoint, json=payload, headers=_headers(cfg), timeout=30)
    if resp.status_code == 429:
        logger.warning("firecrawl 429 on POST /crawl — sleeping %ds and retrying once", RETRY_429_SLEEP_S)
        time.sleep(RETRY_429_SLEEP_S)
        resp = session.post(endpoint, json=payload, headers=_headers(cfg), timeout=30)
    resp.raise_for_status()
    body = resp.json()
    return body.get("id") or body.get("jobId")


def _poll_crawl(session, cfg, job_id: str) -> Optional[dict]:
    """GET /v1/crawl/{jobId} — poll until complete or timeout."""
    endpoint = f"{cfg.FIRECRAWL_BASE_URL.rstrip('/')}/v1/crawl/{job_id}"
    deadline = time.time() + POLL_TIMEOUT_S
    while time.time() < deadline:
        resp = session.get(endpoint, headers=_headers(cfg), timeout=30)
        if resp.status_code == 429:
            logger.warning("firecrawl 429 on poll — sleeping %ds", RETRY_429_SLEEP_S)
            time.sleep(RETRY_429_SLEEP_S)
            continue
        resp.raise_for_status()
        body = resp.json()
        status = (body.get("status") or "").lower()
        if status == "completed":
            return body
        if status in ("failed", "cancelled"):
            logger.error("firecrawl crawl %s ended with status=%s", job_id, status)
            return None
        time.sleep(POLL_INTERVAL_S)
    logger.warning("firecrawl crawl %s did not finish within %ds — skipping", job_id, POLL_TIMEOUT_S)
    return None


def _process_pages(
    conn: sqlite3.Connection,
    collection,
    cfg,
    domain: str,
    pages: list[dict],
) -> tuple[int, int]:
    """Returns (pages_stored, chunks_embedded)."""
    seen_hashes: set[str] = set()
    pages_stored = 0
    chunks_embedded = 0

    rows_for_db: list[tuple] = []
    chunks_buf: list[str] = []
    metas_buf: list[dict]  = []
    ids_buf:   list[str]   = []

    for page in pages[:PAGE_LIMIT_PER_DOMAIN]:
        meta = page.get("metadata") or {}
        url   = (meta.get("sourceURL") or meta.get("url") or page.get("url") or "").strip()
        body  = (page.get("markdown") or page.get("content") or "").strip()
        title = (meta.get("title") or "").strip() or None
        author = meta.get("author") or None
        published = meta.get("publishedTime") or meta.get("published") or None

        if not (url and body):
            continue

        h = hashlib.sha256(body.encode("utf-8", errors="ignore")).hexdigest()
        if h in seen_hashes:
            continue
        seen_hashes.add(h)

        rows_for_db.append((url, domain, title, author, published, h, len(body)))

        # Chunk + queue for embedding.
        chunks = chunk_text(body, cfg.CHUNK_SIZE, cfg.CHUNK_OVERLAP)
        url_id_seed = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
        for ci, chunk in enumerate(chunks):
            chunks_buf.append(chunk)
            metas_buf.append({
                "source_type": "web_document",
                "domain": domain,
                "url": url,
                "title": title or "",
                "chunk_index": ci,
            })
            ids_buf.append(f"web_{url_id_seed}_{ci}")
        pages_stored += 1

    if rows_for_db:
        batch_insert(conn, WEB_DOC_INSERT, rows_for_db)

    if chunks_buf:
        chunks_embedded = add_chunks(
            collection, chunks_buf, metas_buf, ids_buf, batch_size=cfg.CHROMA_BATCH_SIZE,
        )

    return pages_stored, chunks_embedded


def _fetch_one_domain(
    conn: sqlite3.Connection,
    collection,
    cfg,
    session,
    entry: dict,
) -> FetchResult:
    domain = entry["domain"]
    url    = entry["url"]
    depth  = int(entry.get("depth", 1))
    key    = domain

    logger.info("  [firecrawl] starting crawl: domain=%s url=%s depth=%d limit=%d",
                domain, url, depth, PAGE_LIMIT_PER_DOMAIN)

    try:
        job_id = _start_crawl(session, cfg, url, depth)
    except Exception as e:
        logger.exception("firecrawl POST /crawl failed for %s: %s", domain, e)
        write_watermark(conn, PROVIDER, key, None, status="error", error=str(e))
        return FetchResult(PROVIDER, key, 0, "error", str(e))

    if not job_id:
        msg = "FireCrawl returned no jobId"
        logger.error("%s for %s", msg, domain)
        write_watermark(conn, PROVIDER, key, None, status="error", error=msg)
        return FetchResult(PROVIDER, key, 0, "error", msg)

    try:
        result = _poll_crawl(session, cfg, job_id)
    except Exception as e:
        logger.exception("firecrawl poll failed for %s: %s", domain, e)
        write_watermark(conn, PROVIDER, key, None, status="error", error=str(e))
        return FetchResult(PROVIDER, key, 0, "error", str(e))

    if not result:
        msg = "crawl timed out or failed"
        write_watermark(conn, PROVIDER, key, None, status="error", error=msg)
        return FetchResult(PROVIDER, key, 0, "error", msg)

    pages = result.get("data") or []
    if len(pages) > PAGE_LIMIT_PER_DOMAIN:
        logger.warning("firecrawl returned %d pages for %s — capping at %d",
                       len(pages), domain, PAGE_LIMIT_PER_DOMAIN)

    pages_stored, chunks_embedded = _process_pages(conn, collection, cfg, domain, pages)

    write_watermark(conn, PROVIDER, key, datetime.now().date().isoformat(), status="ok")
    logger.info("  [firecrawl] %s: +%d pages, +%d chunks", domain, pages_stored, chunks_embedded)
    return FetchResult(PROVIDER, key, pages_stored, "ok")


def run(
    conn: sqlite3.Connection,
    cfg,
    watchlist: dict,
    group_filter: Optional[str] = None,
    key_filter: Optional[str] = None,
    since_override: Optional[str] = None,
    dry_run: bool = False,
) -> list[FetchResult]:
    if not getattr(cfg, "FIRECRAWL_API_KEY", None):
        logger.warning("FIRECRAWL_API_KEY not set in .env — skipping firecrawl fetcher")
        return [FetchResult(PROVIDER, "*", 0, "skipped", "FIRECRAWL_API_KEY missing")]

    fc_cfg = (watchlist.get(PROVIDER) or {}).get("weekly") or []
    if not fc_cfg:
        logger.info("No firecrawl.weekly entries in watchlist")
        return []
    if group_filter and group_filter not in ("weekly",):
        return []

    if dry_run:
        results = []
        for entry in fc_cfg:
            d = entry.get("domain", "?")
            if key_filter and d != key_filter:
                continue
            logger.info("  [DRY] firecrawl %s url=%s depth=%s limit=%d",
                        d, entry.get("url"), entry.get("depth", 1), PAGE_LIMIT_PER_DOMAIN)
            results.append(FetchResult(PROVIDER, d, 0, "skipped"))
        return results

    # Open ChromaDB collection (only when actually crawling)
    collection = get_collection(cfg.CHROMA_DIR, cfg.CHROMA_COLLECTION, cfg.EMBEDDING_MODEL)
    session = get_http_session()

    results: list[FetchResult] = []
    for entry in fc_cfg:
        d = entry.get("domain")
        if not d or not entry.get("url"):
            logger.warning("firecrawl entry missing domain or url: %s", entry)
            continue
        if key_filter and d != key_filter:
            continue
        r = _fetch_one_domain(conn, collection, cfg, session, entry)
        logger.info("%s", r)
        results.append(r)
    return results
