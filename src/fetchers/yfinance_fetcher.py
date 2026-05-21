"""yfinance fetcher: indices, FX, commodities, bonds, sector ETFs -> price_history."""
from __future__ import annotations

import logging
import sqlite3
from datetime import date, datetime, timedelta
from typing import Optional

from src.database import (
    batch_insert,
    read_watermark,
    write_watermark,
)
from src.fetchers._base import FetchResult

logger = logging.getLogger(__name__)
PROVIDER = "yfinance"

# Default lookback per group when there's no watermark yet
DEFAULT_LOOKBACK_DAYS = {
    "indices":     20 * 365,
    "commodities": 20 * 365,
    "bonds":       10 * 365,
    "sectors":     10 * 365,
    "fx":           5 * 365,
}

# yfinance group -> price_history.source tag
SOURCE_BY_GROUP = {
    "indices":     "yfinance",
    "fx":          "yfinance_fx",
    "commodities": "yfinance_commodity",
    "bonds":       "yfinance_bond",
    "sectors":     "yfinance",
}

PRICE_INSERT = """
INSERT OR IGNORE INTO price_history
    (ticker, date, open, high, low, close, volume, open_int, adjusted_close, source)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

META_INSERT = """
INSERT OR IGNORE INTO ticker_metadata
    (ticker, exchange, currency, instrument_type, timezone, first_trade_date, market_index, source)
VALUES (?, ?, ?, ?, ?, ?, ?, ?)
"""


def _to_float(v) -> Optional[float]:
    try:
        if v is None:
            return None
        f = float(v)
        return None if (f != f) else f  # NaN check
    except (TypeError, ValueError):
        return None


def _to_int(v) -> Optional[int]:
    try:
        if v is None:
            return None
        f = float(v)
        return None if (f != f) else int(f)
    except (TypeError, ValueError):
        return None


def _fetch_one(
    conn: sqlite3.Connection,
    ticker: str,
    group: str,
    since_override: Optional[str] = None,
) -> FetchResult:
    import yfinance as yf

    source = SOURCE_BY_GROUP.get(group, "yfinance")
    key = f"{group}:{ticker}"

    # Determine start date
    if since_override:
        start = since_override
    else:
        wm = read_watermark(conn, PROVIDER, key)
        if wm:
            # Resume from the day after last watermark (yfinance start is inclusive)
            start = (datetime.fromisoformat(wm).date() + timedelta(days=1)).isoformat()
        else:
            lookback = DEFAULT_LOOKBACK_DAYS.get(group, 5 * 365)
            start = (date.today() - timedelta(days=lookback)).isoformat()

    end = (date.today() + timedelta(days=1)).isoformat()

    if start >= end:
        return FetchResult(PROVIDER, key, 0, "ok")

    try:
        t = yf.Ticker(ticker)
        df = t.history(start=start, end=end, auto_adjust=False, actions=False)
    except Exception as e:
        write_watermark(conn, PROVIDER, key, None, status="error", error=str(e))
        return FetchResult(PROVIDER, key, 0, "error", str(e))

    if df is None or df.empty:
        write_watermark(conn, PROVIDER, key, date.today().isoformat(), status="ok")
        return FetchResult(PROVIDER, key, 0, "ok")

    rows = []
    for ts, row in df.iterrows():
        rows.append((
            ticker.upper(),
            ts.date().isoformat(),
            _to_float(row.get("Open")),
            _to_float(row.get("High")),
            _to_float(row.get("Low")),
            _to_float(row.get("Close")),
            _to_int(row.get("Volume")),
            None,  # open_int
            _to_float(row.get("Adj Close")),
            source,
        ))

    inserted = batch_insert(conn, PRICE_INSERT, rows)

    # Upsert metadata (best-effort — info can be slow / fail)
    try:
        info = t.info or {}
        first_trade_ts = info.get("firstTradeDateEpochUtc") or info.get("firstTradeDateMilliseconds")
        meta_row = (
            ticker.upper(),
            info.get("exchange"),
            info.get("currency"),
            info.get("quoteType"),
            info.get("exchangeTimezoneName"),
            int(first_trade_ts) if first_trade_ts else None,
            group,
            source,
        )
        conn.execute(META_INSERT, meta_row)
        conn.commit()
    except Exception as e:
        logger.debug("yfinance metadata fetch failed for %s: %s", ticker, e)

    last_date = df.index[-1].date().isoformat()
    write_watermark(conn, PROVIDER, key, last_date, status="ok")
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
    """Run yfinance fetcher for the configured groups."""
    yf_cfg = (watchlist.get(PROVIDER) or {}).get("daily") or {}
    if not yf_cfg:
        logger.info("No yfinance.daily entries in watchlist")
        return []

    if group_filter and group_filter not in ("daily",):
        return []

    results: list[FetchResult] = []
    for group, entries in yf_cfg.items():
        if not isinstance(entries, list):
            continue
        for entry in entries:
            ticker = entry["ticker"]
            if key_filter and ticker != key_filter:
                continue
            if dry_run:
                logger.info("  [DRY] yfinance %s (%s)", ticker, group)
                results.append(FetchResult(PROVIDER, f"{group}:{ticker}", 0, "skipped"))
                continue
            r = _fetch_one(conn, ticker, group, since_override)
            logger.info("%s", r)
            results.append(r)
    return results
