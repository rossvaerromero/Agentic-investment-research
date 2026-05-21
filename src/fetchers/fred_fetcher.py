"""FRED fetcher: macroeconomic time series from St. Louis Fed -> macro_series."""
from __future__ import annotations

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
from src.fetchers._base import FRED_RATE_LIMIT, FetchResult

logger = logging.getLogger(__name__)
PROVIDER = "fred"

MACRO_INSERT = """
INSERT OR IGNORE INTO macro_series (provider, series_id, date, value, units, frequency)
VALUES (?, ?, ?, ?, ?, ?)
"""


def _fetch_one(
    conn: sqlite3.Connection,
    fred,
    series_id: str,
    since_override: Optional[str] = None,
) -> FetchResult:
    key = series_id

    # Determine observation_start
    if since_override:
        start = since_override
    else:
        wm = read_watermark(conn, PROVIDER, key)
        start = wm  # None means "from beginning of series"

    # Pull series + metadata
    try:
        if start:
            obs = fred.get_series(series_id, observation_start=start)
        else:
            obs = fred.get_series(series_id)
        info = fred.get_series_info(series_id)
    except Exception as e:
        write_watermark(conn, PROVIDER, key, None, status="error", error=str(e))
        return FetchResult(PROVIDER, key, 0, "error", str(e))

    if obs is None or obs.empty:
        write_watermark(conn, PROVIDER, key, datetime.now().date().isoformat(), status="ok")
        return FetchResult(PROVIDER, key, 0, "ok")

    units = info.get("units") if hasattr(info, "get") else None
    frequency = info.get("frequency_short") if hasattr(info, "get") else None

    # If watermark exists, drop the boundary row (already stored)
    if start:
        obs = obs[obs.index > start]

    if obs.empty:
        return FetchResult(PROVIDER, key, 0, "ok")

    rows = []
    for ts, value in obs.items():
        v = None if (value != value) else float(value)  # NaN guard
        rows.append((PROVIDER, series_id, ts.date().isoformat(), v, units, frequency))

    inserted = batch_insert(conn, MACRO_INSERT, rows)
    last_date = obs.index[-1].date().isoformat()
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
    if not cfg.FRED_API_KEY:
        logger.warning("FRED_API_KEY not set in .env — skipping fred fetcher")
        return [FetchResult(PROVIDER, "*", 0, "skipped", "FRED_API_KEY missing")]

    fred_cfg = watchlist.get(PROVIDER) or {}
    if not fred_cfg:
        return []

    groups = [group_filter] if group_filter else list(fred_cfg.keys())
    results: list[FetchResult] = []

    if not dry_run:
        from fredapi import Fred
        fred = Fred(api_key=cfg.FRED_API_KEY)
    else:
        fred = None

    for group in groups:
        entries = fred_cfg.get(group) or []
        for entry in entries:
            sid = entry["series_id"]
            if key_filter and sid != key_filter:
                continue
            if dry_run:
                logger.info("  [DRY] fred %s (%s)", sid, group)
                results.append(FetchResult(PROVIDER, sid, 0, "skipped"))
                continue
            r = _fetch_one(conn, fred, sid, since_override)
            logger.info("%s", r)
            results.append(r)
            time.sleep(FRED_RATE_LIMIT)
    return results
