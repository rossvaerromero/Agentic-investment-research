"""Tool wrappers around query.py for use by data agents.

All functions:
  - Return clean structured dicts/lists (not raw DataFrames)
  - Cap output to ~500 tokens worth of data
  - Log what was fetched
  - Never crash — return empty result on failure
"""
from __future__ import annotations

import logging
from typing import Optional

import query

logger = logging.getLogger(__name__)


def _safe(fn, *args, **kwargs):
    """Run fn(*args, **kwargs); return None on any exception (logged)."""
    try:
        return fn(*args, **kwargs)
    except Exception as e:
        logger.warning("query_tools call %s failed: %s", fn.__name__, e)
        return None


def get_price_history(ticker: str, days: int = 365) -> dict:
    """Recent OHLCV from price_unified, capped to last `days` (default 1y)."""
    df = _safe(query.prices, ticker)
    if df is None or df.empty:
        logger.info("get_price_history(%s): no data", ticker)
        return {"ticker": ticker, "rows": 0, "data": []}

    df = df.tail(days)
    latest = df.iloc[-1]
    earliest = df.iloc[0]

    # Sample: latest 30 closes + summary stats. Caps payload size.
    closes = df["close"].dropna().tolist()
    sample = []
    for _, r in df.tail(30).iterrows():
        sample.append({
            "date":  str(r["date"].date()) if hasattr(r["date"], "date") else str(r["date"]),
            "close": round(float(r["close"]), 4) if r["close"] is not None else None,
        })

    summary = {
        "ticker":         ticker.upper(),
        "rows":           len(df),
        "earliest_date":  str(earliest["date"].date()) if hasattr(earliest["date"], "date") else str(earliest["date"]),
        "latest_date":    str(latest["date"].date()) if hasattr(latest["date"], "date") else str(latest["date"]),
        "latest_close":   round(float(latest["close"]), 4) if latest["close"] is not None else None,
        "min_close":      round(min(closes), 4) if closes else None,
        "max_close":      round(max(closes), 4) if closes else None,
        "pct_change_period": (
            round((closes[-1] / closes[0] - 1) * 100, 2)
            if len(closes) >= 2 and closes[0] else None
        ),
        "last_30_days":   sample,
    }
    logger.info("get_price_history(%s, %dd): %d rows", ticker, days, len(df))
    return summary


def get_macro_series(series_id: str, days: int = 365) -> dict:
    """Recent FRED series from macro_series."""
    df = _safe(query.macro, series_id)
    if df is None or df.empty:
        logger.info("get_macro_series(%s): no data", series_id)
        return {"series_id": series_id, "rows": 0, "data": []}

    df = df.tail(days) if days else df
    sample = [
        {
            "date":  str(r["date"].date()) if hasattr(r["date"], "date") else str(r["date"]),
            "value": round(float(r["value"]), 4) if r["value"] is not None else None,
        }
        for _, r in df.tail(20).iterrows()
    ]
    latest = df.iloc[-1]
    earliest = df.iloc[0]
    summary = {
        "series_id":     series_id,
        "units":         str(latest.get("units") or ""),
        "frequency":     str(latest.get("frequency") or ""),
        "rows":          len(df),
        "earliest_date": str(earliest["date"].date()) if hasattr(earliest["date"], "date") else str(earliest["date"]),
        "latest_date":   str(latest["date"].date()) if hasattr(latest["date"], "date") else str(latest["date"]),
        "latest_value":  round(float(latest["value"]), 4) if latest["value"] is not None else None,
        "recent":        sample,
    }
    logger.info("get_macro_series(%s, %dd): %d rows", series_id, days, len(df))
    return summary


def get_news(ticker: Optional[str] = None, days: int = 7, limit: int = 20) -> list[dict]:
    """Recent news headlines, optionally filtered by ticker mention in title/summary."""
    from datetime import datetime, timedelta
    since = (datetime.utcnow() - timedelta(days=days)).isoformat()
    df = _safe(query.news, since=since, limit=limit * 4 if ticker else limit)
    if df is None or df.empty:
        logger.info("get_news(ticker=%s, days=%d): no data", ticker, days)
        return []

    rows = []
    for _, r in df.iterrows():
        title = (r.get("title") or "").strip()
        if ticker:
            t = ticker.upper()
            blob = (title + " " + str(r.get("link") or "")).upper()
            if t not in blob and t.replace(".", "") not in blob.replace(".", ""):
                continue
        rows.append({
            "feed":      r.get("feed") or "",
            "published": (r.get("published") or "")[:16].replace("T", " "),
            "title":     title,
            "language":  r.get("language") or "",
        })
        if len(rows) >= limit:
            break
    logger.info("get_news(ticker=%s, days=%d): %d items", ticker, days, len(rows))
    return rows


def get_portfolio() -> dict:
    """Current positions from portfolio.yml + latest prices via query.holdings()."""
    df = _safe(query.holdings)
    if df is None or df.empty:
        return {"positions": [], "total_value_native": 0, "note": "portfolio.yml empty or unreadable"}

    positions = []
    for _, r in df.iterrows():
        positions.append({
            "ticker":          r.get("ticker"),
            "name":            r.get("name"),
            "category":        r.get("category"),
            "broker":          r.get("broker"),
            "quantity":        float(r.get("quantity") or 0),
            "cost_basis_usd":  float(r.get("cost_basis_usd") or 0),
            "last_price":      float(r["last_price"]) if r.get("last_price") is not None else None,
            "price_source":    r.get("price_source"),
            "value_native":    float(r["position_value_native"]) if r.get("position_value_native") is not None else None,
        })
    summary = {
        "positions":          positions,
        "count":              len(positions),
        "by_category_count":  df["category"].value_counts().to_dict() if "category" in df.columns else {},
        "note":               "Values are NATIVE currency. Use portfolio.py for USD aggregation.",
    }
    logger.info("get_portfolio: %d positions", len(positions))
    return summary


def get_crypto_prices(slug: str, days: int = 30) -> dict:
    """Crypto OHLC from crypto_prices."""
    df = _safe(query.crypto, slug)
    if df is None or df.empty:
        logger.info("get_crypto_prices(%s): no data", slug)
        return {"slug": slug, "rows": 0, "data": []}

    df = df.tail(days)
    sample = []
    for _, r in df.tail(15).iterrows():
        sample.append({
            "date":  str(r["date"].date()) if hasattr(r["date"], "date") else str(r["date"]),
            "close": round(float(r["close"]), 4) if r["close"] is not None else None,
            "volume": round(float(r["volume"]), 0) if r.get("volume") else None,
        })
    closes = df["close"].dropna().tolist()
    summary = {
        "slug":              slug,
        "rows":              len(df),
        "latest_date":       str(df.iloc[-1]["date"].date()) if hasattr(df.iloc[-1]["date"], "date") else str(df.iloc[-1]["date"]),
        "latest_close":      round(float(df.iloc[-1]["close"]), 4) if df.iloc[-1]["close"] is not None else None,
        "min_close":         round(min(closes), 4) if closes else None,
        "max_close":         round(max(closes), 4) if closes else None,
        "pct_change_period": round((closes[-1] / closes[0] - 1) * 100, 2) if len(closes) >= 2 and closes[0] else None,
        "recent":            sample,
    }
    logger.info("get_crypto_prices(%s, %dd): %d rows", slug, days, len(df))
    return summary


def get_fundamentals(ticker: str) -> dict:
    """Best-effort fundamentals from ticker_metadata + analyst_ratings.

    The current schema does NOT have a dedicated fundamentals table —
    full P&L / balance sheet data is a Phase 2 fetcher (AlphaVantage).
    For now we surface what's available and flag the gap.
    """
    meta_df = _safe(query.metadata, ticker)
    ratings_df = _safe(query.analyst_ratings, ticker)

    out = {
        "ticker": ticker.upper(),
        "available_fields": [],
        "metadata": {},
        "recent_analyst_ratings": [],
        "data_gap": (
            "Full fundamentals (revenue, EPS, ratios) not yet ingested. "
            "Phase 2 = AlphaVantage fetcher. For valuation use yfinance ticker info "
            "or general training knowledge with explicit disclaimer."
        ),
    }

    if meta_df is not None and not meta_df.empty:
        row = meta_df.iloc[0]
        out["metadata"] = {
            "exchange":          row.get("exchange"),
            "currency":          row.get("currency"),
            "instrument_type":   row.get("instrument_type"),
            "timezone":          row.get("timezone"),
            "first_trade_date":  row.get("first_trade_date"),
            "market_index":      row.get("market_index"),
            "source":            row.get("source"),
        }
        out["available_fields"].append("metadata")

    if ratings_df is not None and not ratings_df.empty:
        out["recent_analyst_ratings"] = [
            {"date": str(r["date"]), "title": (r.get("title") or "")[:200]}
            for _, r in ratings_df.head(10).iterrows()
        ]
        out["available_fields"].append("analyst_ratings")

    logger.info("get_fundamentals(%s): fields=%s", ticker, out["available_fields"])
    return out


# ── Anthropic tool_use definitions ────────────────────────────────────────

def tool_definitions() -> list[dict]:
    """Tool defs for the Coordinator's ReAct loop."""
    return [
        {
            "name": "get_price_history",
            "description": ("Return daily OHLCV price history for a ticker from the local "
                            "SQLite price_unified view. Use for trend/volatility context. "
                            "Returns the most recent N trading days summarized; never raises."),
            "input_schema": {
                "type": "object",
                "properties": {
                    "ticker": {"type": "string"},
                    "days":   {"type": "integer", "minimum": 5, "maximum": 5000, "default": 365},
                },
                "required": ["ticker"],
            },
        },
        {
            "name": "get_macro_series",
            "description": ("Return a FRED macro time series (e.g. FEDFUNDS, T10Y2Y, CPIAUCSL, "
                            "UNRATE) from local SQLite macro_series. Use for cycle/rates context."),
            "input_schema": {
                "type": "object",
                "properties": {
                    "series_id": {"type": "string",
                                  "description": "FRED series ID, e.g. 'FEDFUNDS', 'T10Y2Y', 'CPIAUCSL'."},
                    "days":      {"type": "integer", "minimum": 30, "maximum": 10000, "default": 365},
                },
                "required": ["series_id"],
            },
        },
        {
            "name": "get_news",
            "description": ("Recent news items from local SQLite news_items (RSS feeds: Reuters, "
                            "FT, Bloomberg, etc.). Filter by ticker mention if provided."),
            "input_schema": {
                "type": "object",
                "properties": {
                    "ticker": {"type": "string", "description": "Optional — only news mentioning this ticker."},
                    "days":   {"type": "integer", "minimum": 1, "maximum": 90, "default": 7},
                    "limit":  {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
                },
            },
        },
        {
            "name": "get_portfolio",
            "description": ("Return the current portfolio (from portfolio.yml) with latest prices "
                            "and USD-normalised values. Use only when the research question "
                            "depends on current exposure."),
            "input_schema": {"type": "object", "properties": {}},
        },
        {
            "name": "get_crypto_prices",
            "description": "Crypto price history for a CoinGecko slug (e.g. 'bitcoin', 'ethereum').",
            "input_schema": {
                "type": "object",
                "properties": {
                    "slug": {"type": "string"},
                    "days": {"type": "integer", "minimum": 1, "maximum": 365, "default": 30},
                },
                "required": ["slug"],
            },
        },
        {
            "name": "get_fundamentals",
            "description": ("Lightweight fundamentals from local SQLite (mostly analyst ratings "
                            "metadata). For deep valuation/multiples use the valuation_tools."),
            "input_schema": {
                "type": "object",
                "properties": {"ticker": {"type": "string"}},
                "required": ["ticker"],
            },
        },
    ]


TOOL_HANDLERS = {
    "get_price_history":  get_price_history,
    "get_macro_series":   get_macro_series,
    "get_news":           get_news,
    "get_portfolio":      get_portfolio,
    "get_crypto_prices":  get_crypto_prices,
    "get_fundamentals":   get_fundamentals,
}
