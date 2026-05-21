"""CoinGecko fetcher: top-N crypto OHLC -> crypto_prices, plus Fear & Greed -> macro_series.

Uses the Demo API key (header x-cg-demo-api-key) when COINGECKO_API_KEY is set.
Free tier: ~30 calls/min, 10K calls/month.

To stay well under quota:
  - Top-N defaults to 100 (1 call for the listing + N calls for history = 101)
  - Watermark stores last fetched date per coin so subsequent runs only pull deltas
  - Rate-limited at 2.1s/call (~28/min, comfortable margin)
"""
from __future__ import annotations

import logging
import sqlite3
import time
from datetime import datetime, timezone
from typing import Optional

from src.database import (
    batch_insert,
    read_watermark,
    write_watermark,
)
from src.fetchers._base import (
    COINGECKO_RATE_LIMIT,
    FetchResult,
    get_http_session,
)

logger = logging.getLogger(__name__)
PROVIDER = "coingecko"

# Demo API keys (CG-...) use the pro-api hostname with x-cg-demo-api-key header.
# Without a key, fall back to the free public endpoint.
API_BASE_PUBLIC = "https://api.coingecko.com/api/v3"
API_BASE_DEMO   = "https://pro-api.coingecko.com/api/v3"

CRYPTO_INSERT = """
INSERT OR IGNORE INTO crypto_prices
    (slug, symbol, name, date, rank, open, high, low, close, volume, market_cap, source)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

MACRO_INSERT = """
INSERT OR IGNORE INTO macro_series (provider, series_id, date, value, units, frequency)
VALUES (?, ?, ?, ?, ?, ?)
"""


def _api_base(cfg) -> str:
    # Demo keys (CG-...) work against the public host — pro-api hostname requires paid Pro plan.
    return API_BASE_PUBLIC


def _headers(cfg) -> dict:
    h = {"User-Agent": "investment-system/1.0", "accept": "application/json"}
    if getattr(cfg, "COINGECKO_API_KEY", None):
        h["x-cg-demo-api-key"] = cfg.COINGECKO_API_KEY
    return h


def _top_n_listing(session, cfg, n: int) -> list[dict]:
    url = f"{_api_base(cfg)}/coins/markets"
    params = {
        "vs_currency": "usd",
        "order": "market_cap_desc",
        "per_page": min(n, 250),
        "page": 1,
        "sparkline": "false",
    }
    resp = session.get(url, params=params, headers=_headers(cfg), timeout=30)
    resp.raise_for_status()
    return resp.json()[:n]


def _coin_history(session, cfg, coin_id: str, days_or_str) -> dict:
    """days_or_str: int (recent days), 'max' (full history), or YYYY-MM-DD watermark."""
    url = f"{_api_base(cfg)}/coins/{coin_id}/market_chart"
    params = {"vs_currency": "usd", "days": str(days_or_str), "interval": "daily"}
    resp = session.get(url, params=params, headers=_headers(cfg), timeout=60)
    resp.raise_for_status()
    return resp.json()


def _fetch_one_coin(conn, session, cfg, coin: dict) -> FetchResult:
    coin_id = coin["id"]
    symbol  = (coin.get("symbol") or "").upper()
    name    = coin.get("name") or coin_id
    rank    = coin.get("market_cap_rank")

    # Watermark: how many days back to pull?
    # Demo API keys are capped at 365 days history per request.
    wm = read_watermark(conn, PROVIDER, coin_id)
    if wm:
        try:
            wm_dt = datetime.fromisoformat(wm).date()
            delta = (datetime.now(timezone.utc).date() - wm_dt).days + 1
            days = max(min(delta, 365), 1)
        except (ValueError, TypeError):
            days = 30
    else:
        days = 365  # max allowed on free/demo tier

    try:
        data = _coin_history(session, cfg, coin_id, days)
    except Exception as e:
        write_watermark(conn, PROVIDER, coin_id, None, status="error", error=str(e))
        return FetchResult(PROVIDER, coin_id, 0, "error", str(e))

    prices = data.get("prices") or []        # [[ts_ms, price], ...]
    volumes = {p[0]: v[1] for p, v in zip(prices, data.get("total_volumes") or [])}
    mcaps   = {p[0]: m[1] for p, m in zip(prices, data.get("market_caps") or [])}

    rows = []
    last_date = None
    for ts_ms, close in prices:
        if close is None:
            continue
        d = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).date().isoformat()
        rows.append((
            coin_id, symbol, name, d, rank,
            None, None, None, float(close),       # open/high/low not in this endpoint
            float(volumes.get(ts_ms) or 0.0),
            float(mcaps.get(ts_ms) or 0.0),
            "coingecko",
        ))
        if last_date is None or d > last_date:
            last_date = d

    if not rows:
        write_watermark(conn, PROVIDER, coin_id, datetime.now(timezone.utc).date().isoformat(), status="ok")
        return FetchResult(PROVIDER, coin_id, 0, "ok")

    inserted = batch_insert(conn, CRYPTO_INSERT, rows)
    write_watermark(conn, PROVIDER, coin_id, last_date, status="ok")
    return FetchResult(PROVIDER, coin_id, inserted, "ok")


def _fetch_fear_greed(conn, session) -> FetchResult:
    """alternative.me Fear & Greed Index — no key required."""
    key = "fear_greed"
    try:
        resp = session.get("https://api.alternative.me/fng/?limit=0", timeout=30)
        resp.raise_for_status()
        items = resp.json().get("data") or []
    except Exception as e:
        write_watermark(conn, PROVIDER, key, None, status="error", error=str(e))
        return FetchResult(PROVIDER, key, 0, "error", str(e))

    rows = []
    last_date = None
    for it in items:
        ts = it.get("timestamp")
        val = it.get("value")
        if not (ts and val):
            continue
        d = datetime.fromtimestamp(int(ts), tz=timezone.utc).date().isoformat()
        rows.append((PROVIDER, "fear_greed_index", d, float(val), "Index 0-100", "D"))
        if last_date is None or d > last_date:
            last_date = d

    inserted = batch_insert(conn, MACRO_INSERT, rows) if rows else 0
    write_watermark(conn, PROVIDER, key, last_date or datetime.now(timezone.utc).date().isoformat(), status="ok")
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
    cg_cfg = (watchlist.get(PROVIDER) or {}).get("daily") or {}
    if not cg_cfg:
        return []
    if group_filter and group_filter not in ("daily",):
        return []

    top_n  = int(cg_cfg.get("top_n", 100))
    extras = cg_cfg.get("extras") or []

    session = get_http_session()
    results: list[FetchResult] = []

    # 1. Top-N coins
    if dry_run:
        logger.info("  [DRY] coingecko top_%d coins", top_n)
        results.append(FetchResult(PROVIDER, f"top_{top_n}", 0, "skipped"))
    else:
        try:
            listing = _top_n_listing(session, cfg, top_n)
        except Exception as e:
            logger.exception("coingecko listing failed: %s", e)
            return [FetchResult(PROVIDER, "*", 0, "error", str(e))]

        logger.info("coingecko: pulling history for %d coins", len(listing))
        for coin in listing:
            if key_filter and coin["id"] != key_filter:
                continue
            r = _fetch_one_coin(conn, session, cfg, coin)
            logger.info("  %s", r)
            results.append(r)
            time.sleep(COINGECKO_RATE_LIMIT)

    # 2. Extras
    if "fear_greed" in extras:
        if dry_run:
            results.append(FetchResult(PROVIDER, "fear_greed", 0, "skipped"))
        else:
            r = _fetch_fear_greed(conn, session)
            logger.info("  %s", r)
            results.append(r)

    return results
