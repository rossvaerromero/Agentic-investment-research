"""RSS fetcher: news headlines -> news_items table (SQL only, no ChromaDB)."""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime
from typing import Optional

from src.database import (
    batch_insert,
    read_watermark,
    write_watermark,
)
from src.fetchers._base import FetchResult

logger = logging.getLogger(__name__)
PROVIDER = "rss"

NEWS_INSERT = """
INSERT OR IGNORE INTO news_items (feed, title, link, published, summary, language)
VALUES (?, ?, ?, ?, ?, ?)
"""


def _struct_to_iso(t) -> Optional[str]:
    if not t:
        return None
    try:
        return datetime(*t[:6]).isoformat()
    except (TypeError, ValueError):
        return None


def _fetch_one(conn: sqlite3.Connection, feed_name: str, url: str, lang: str) -> FetchResult:
    import feedparser

    key = feed_name
    try:
        parsed = feedparser.parse(url, request_headers={"User-Agent": "investment-system/1.0"})
    except Exception as e:
        write_watermark(conn, PROVIDER, key, None, status="error", error=str(e))
        return FetchResult(PROVIDER, key, 0, "error", str(e))

    entries = parsed.entries or []
    if not entries:
        write_watermark(conn, PROVIDER, key, datetime.now().isoformat(), status="ok")
        return FetchResult(PROVIDER, key, 0, "ok")

    rows = []
    latest_pub = None
    for e in entries:
        title = (e.get("title") or "").strip()
        link  = (e.get("link") or "").strip()
        if not (title and link):
            continue
        pub = _struct_to_iso(e.get("published_parsed") or e.get("updated_parsed"))
        summary = (e.get("summary") or "")[:2000]
        rows.append((feed_name, title, link, pub, summary, lang))
        if pub and (latest_pub is None or pub > latest_pub):
            latest_pub = pub

    if not rows:
        write_watermark(conn, PROVIDER, key, datetime.now().isoformat(), status="ok")
        return FetchResult(PROVIDER, key, 0, "ok")

    inserted = batch_insert(conn, NEWS_INSERT, rows)
    write_watermark(conn, PROVIDER, key, latest_pub or datetime.now().isoformat(), status="ok")
    return FetchResult(PROVIDER, key, inserted, "ok")


def run(
    conn: sqlite3.Connection,
    cfg,
    watchlist: dict,
    group_filter: Optional[str] = None,
    key_filter: Optional[str] = None,
    since_override: Optional[str] = None,
    dry_run: bool = False,
) -> list[FetchResult]:
    rss_cfg = (watchlist.get(PROVIDER) or {}).get("hourly") or []
    if not rss_cfg:
        return []
    if group_filter and group_filter not in ("hourly",):
        return []

    results: list[FetchResult] = []
    for entry in rss_cfg:
        name = entry.get("name") or "(unnamed)"
        url  = entry.get("url")
        if not url:
            logger.warning("rss entry %s missing url, skipping", name)
            results.append(FetchResult(PROVIDER, name, 0, "skipped", "missing url"))
            continue
        if key_filter and name != key_filter:
            continue
        if dry_run:
            logger.info("  [DRY] rss %s", name)
            results.append(FetchResult(PROVIDER, name, 0, "skipped"))
            continue
        r = _fetch_one(conn, name, url, entry.get("lang", "en"))
        logger.info("%s", r)
        results.append(r)
    return results
