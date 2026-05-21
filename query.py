"""Thin query wrapper. Returns pandas DataFrames for SQL, lists for ChromaDB.

Usage:
    from query import prices, shiller, worldbank, crypto, search, tables, count
    df = prices("AAPL")
    hits = search("margin of safety", n=5)
"""
from __future__ import annotations

import sqlite3
from functools import lru_cache
from typing import Optional

import pandas as pd

import config as cfg


def _conn() -> sqlite3.Connection:
    return sqlite3.connect(cfg.DB_PATH)


def tables() -> list[str]:
    with _conn() as c:
        rows = c.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','view') ORDER BY name"
        ).fetchall()
    return [r[0] for r in rows]


def count(table: str) -> int:
    with _conn() as c:
        return c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def sql(query: str, params: tuple = ()) -> pd.DataFrame:
    with _conn() as c:
        return pd.read_sql_query(query, c, params=params)


def prices(ticker: str, start: Optional[str] = None, end: Optional[str] = None) -> pd.DataFrame:
    """Deduplicated OHLCV for a ticker from the price_unified view."""
    q = "SELECT date, open, high, low, close, volume, adjusted_close, source FROM price_unified WHERE ticker = ?"
    params: list = [ticker.upper()]
    if start:
        q += " AND date >= ?"; params.append(start)
    if end:
        q += " AND date <= ?"; params.append(end)
    q += " ORDER BY date"
    df = sql(q, tuple(params))
    if not df.empty:
        df["date"] = pd.to_datetime(df["date"])
    return df


def metadata(ticker: str) -> pd.DataFrame:
    return sql("SELECT * FROM ticker_metadata WHERE ticker = ?", (ticker.upper(),))


def crypto(slug: str) -> pd.DataFrame:
    df = sql("SELECT * FROM crypto_prices WHERE slug = ? ORDER BY date", (slug,))
    if not df.empty:
        df["date"] = pd.to_datetime(df["date"])
    return df


def shiller() -> pd.DataFrame:
    df = sql("SELECT * FROM shiller_data ORDER BY date")
    if not df.empty:
        df["date"] = pd.to_datetime(df["date"])
    return df


def worldbank(indicator_code: str, country: Optional[str] = None) -> pd.DataFrame:
    q = "SELECT country_name, country_code, year, value FROM worldbank_indicators WHERE indicator_code = ?"
    params: list = [indicator_code]
    if country:
        q += " AND (country_code = ? OR country_name = ?)"
        params += [country, country]
    q += " ORDER BY country_name, year"
    return sql(q, tuple(params))


def analyst_ratings(stock: str) -> pd.DataFrame:
    return sql(
        "SELECT date, title FROM analyst_ratings WHERE stock = ? ORDER BY date DESC",
        (stock.upper(),),
    )


def tech_employment(company: Optional[str] = None) -> pd.DataFrame:
    if company:
        return sql("SELECT * FROM tech_employment WHERE company = ? ORDER BY year", (company,))
    return sql("SELECT * FROM tech_employment ORDER BY company, year")


@lru_cache(maxsize=1)
def _chroma_collection():
    import chromadb
    from chromadb.utils import embedding_functions

    client = chromadb.PersistentClient(path=str(cfg.CHROMA_DIR))
    ef = embedding_functions.SentenceTransformerEmbeddingFunction(model_name=cfg.EMBEDDING_MODEL)
    return client.get_collection(cfg.CHROMA_COLLECTION, embedding_function=ef)


def search(query: str, n: int = 5, source_type: Optional[str] = None) -> list[dict]:
    """Semantic search over ingested documents. Returns list of {text, metadata, distance}."""
    col = _chroma_collection()
    where = {"source_type": source_type} if source_type else None
    res = col.query(query_texts=[query], n_results=n, where=where)
    out = []
    for doc, meta, dist in zip(res["documents"][0], res["metadatas"][0], res["distances"][0]):
        out.append({"text": doc, "metadata": meta, "distance": dist})
    return out


def summary() -> pd.DataFrame:
    """Row counts for every table/view."""
    rows = [(t, count(t)) for t in tables()]
    return pd.DataFrame(rows, columns=["table", "rows"])


# ── Phase 2 helpers (intake system) ────────────────────────────────────────

def news(feed: Optional[str] = None, since: Optional[str] = None, limit: int = 50) -> pd.DataFrame:
    q = "SELECT feed, published, title, link, language FROM news_items WHERE 1=1"
    params: list = []
    if feed:
        q += " AND feed = ?"; params.append(feed)
    if since:
        q += " AND published >= ?"; params.append(since)
    q += " ORDER BY published DESC LIMIT ?"; params.append(limit)
    return sql(q, tuple(params))


def macro(series_id: str, provider: str = "fred") -> pd.DataFrame:
    df = sql(
        "SELECT date, value, units, frequency FROM macro_series "
        "WHERE provider = ? AND series_id = ? ORDER BY date",
        (provider, series_id),
    )
    if not df.empty:
        df["date"] = pd.to_datetime(df["date"])
    return df


def watermarks(provider: Optional[str] = None) -> pd.DataFrame:
    q = "SELECT provider, key, last_value, last_run, status, error FROM fetch_watermark"
    params: tuple = ()
    if provider:
        q += " WHERE provider = ?"; params = (provider,)
    q += " ORDER BY last_run DESC"
    return sql(q, params)


def web(domain: Optional[str] = None) -> pd.DataFrame:
    q = "SELECT url, domain, title, author, published, char_count, fetched_at FROM web_documents"
    params: tuple = ()
    if domain:
        q += " WHERE domain = ?"; params = (domain,)
    q += " ORDER BY fetched_at DESC"
    return sql(q, params)


def papers(topic: Optional[str] = None, since: Optional[str] = None, limit: int = 50) -> pd.DataFrame:
    q = "SELECT source, external_id, year, title, authors, venue, topic, pdf_url FROM research_papers WHERE 1=1"
    params: list = []
    if topic:
        q += " AND topic = ?"; params.append(topic)
    if since:
        q += " AND fetched_at >= ?"; params.append(since)
    q += " ORDER BY year DESC, fetched_at DESC LIMIT ?"; params.append(limit)
    return sql(q, tuple(params))


# ── FX layer ───────────────────────────────────────────────────────────────

# Currency-to-yfinance-pair map. Convention:
#   ('EURUSD=X', 'mul') means rate gives USD per 1 EUR -> multiply EUR amount.
#   ('USDNOK=X', 'div') means rate gives NOK per 1 USD -> divide NOK amount.
# Add new currencies here as you start holding assets in them.
_FX_PAIR = {
    "USD": (None, "mul"),          # identity — no conversion
    "EUR": ("EURUSD=X", "mul"),
    "GBP": ("GBPUSD=X", "mul"),
    "AUD": ("AUDUSD=X", "mul"),
    "NZD": ("NZDUSD=X", "mul"),
    "NOK": ("USDNOK=X", "div"),
    "SEK": ("USDSEK=X", "div"),
    "DKK": ("EURDKK=X", "div_via_eur"),  # no direct USDDKK in watchlist; use EUR cross
    "CHF": ("USDCHF=X", "div"),
    "CAD": ("USDCAD=X", "div"),
    "JPY": ("USDJPY=X", "div"),
    "CNY": ("USDCNY=X", "div"),
    "MXN": ("USDMXN=X", "div"),
    "BRL": ("USDBRL=X", "div"),
    "ARS": ("USDARS=X", "div"),
    "INR": ("USDINR=X", "div"),
    "KRW": ("USDKRW=X", "div"),
    "ZAR": ("USDZAR=X", "div"),
    "TRY": ("USDTRY=X", "div"),
}


# Heuristic: yfinance ticker suffix -> currency. Override via _CCY_OVERRIDES.
_SUFFIX_TO_CCY = {
    ".DE":   "EUR",  # Xetra (Germany)
    ".PA":   "EUR",  # Paris
    ".MI":   "EUR",  # Milan
    ".AS":   "EUR",  # Amsterdam
    ".MC":   "EUR",  # Madrid
    ".LS":   "EUR",  # Lisbon
    ".BR":   "EUR",  # Brussels
    ".VI":   "EUR",  # Vienna
    ".HE":   "EUR",  # Helsinki
    ".OL":   "NOK",  # Oslo
    ".ST":   "SEK",  # Stockholm
    ".CO":   "DKK",  # Copenhagen
    ".SW":   "CHF",  # Swiss
    ".L":    "GBP",  # London
    ".T":    "JPY",  # Tokyo
    ".HK":   "HKD",  # Hong Kong
    ".SS":   "CNY",  # Shanghai
    ".SZ":   "CNY",  # Shenzhen
    ".KS":   "KRW",  # Korea
    ".NS":   "INR",  # India NSE
    ".BO":   "INR",  # India BSE
    ".AX":   "AUD",  # Australia
    ".TO":   "CAD",  # Toronto
    ".SA":   "BRL",  # Sao Paulo
    ".MX":   "MXN",  # Mexico
    ".BA":   "ARS",  # Buenos Aires
    ".JO":   "ZAR",  # Johannesburg
    ".TA":   "ILS",  # Tel Aviv
    ".WA":   "PLN",  # Warsaw
}

# Per-ticker overrides for cases the suffix heuristic gets wrong.
_CCY_OVERRIDES = {
    "NOK-CASH": "NOK",
    "EUR-CASH": "EUR",
    "USD-CASH": "USD",
    "GBP-CASH": "GBP",
}


def currency_for(ticker: str) -> str:
    """Best-effort currency inference for a ticker. Defaults to USD."""
    t = (ticker or "").strip()
    if not t:
        return "USD"
    if t.upper() in _CCY_OVERRIDES:
        return _CCY_OVERRIDES[t.upper()]
    # Crypto -USD pairs are USD-denominated
    if t.upper().endswith("-USD"):
        return "USD"
    # Suffix lookup: ".XX" segment
    if "." in t:
        suffix = "." + t.rsplit(".", 1)[1].upper()
        if suffix in _SUFFIX_TO_CCY:
            return _SUFFIX_TO_CCY[suffix]
    return "USD"


def fx_rate(currency: str, on_date: Optional[str] = None) -> Optional[float]:
    """Return the rate to convert 1 unit of `currency` into USD.

    For USD returns 1.0. For unknown currencies returns None (caller decides).
    Uses the latest available close from price_unified (or as-of `on_date`).
    """
    ccy = (currency or "").upper().strip()
    if ccy == "USD":
        return 1.0
    if ccy not in _FX_PAIR:
        return None

    pair, op = _FX_PAIR[ccy]
    if pair is None:
        return 1.0

    # DKK has no direct USDDKK pair in the watchlist; route via EUR.
    if op == "div_via_eur":
        eur_to_usd = fx_rate("EUR", on_date)
        eur_to_dkk = _latest_close(pair, on_date)  # EURDKK=X
        if eur_to_usd is None or eur_to_dkk is None or eur_to_dkk == 0:
            return None
        return eur_to_usd / eur_to_dkk

    rate = _latest_close(pair, on_date)
    if rate is None or rate == 0:
        return None
    return rate if op == "mul" else (1.0 / rate)


def _latest_close(ticker: str, on_date: Optional[str] = None) -> Optional[float]:
    if on_date:
        df = sql(
            "SELECT close FROM price_unified WHERE ticker=? AND date<=? "
            "AND close IS NOT NULL ORDER BY date DESC LIMIT 1",
            (ticker.upper(), on_date),
        )
    else:
        df = sql(
            "SELECT close FROM price_unified WHERE ticker=? "
            "AND close IS NOT NULL ORDER BY date DESC LIMIT 1",
            (ticker.upper(),),
        )
    if df.empty:
        return None
    v = df["close"].iloc[0]
    return None if v is None else float(v)


def to_usd(amount: float, currency: str, on_date: Optional[str] = None) -> Optional[float]:
    """Convert amount in `currency` to USD using latest (or as-of) FX. None on missing rate."""
    rate = fx_rate(currency, on_date)
    return None if rate is None else amount * rate


# ── Portfolio helpers ──────────────────────────────────────────────────────

def _load_portfolio_yaml(path) -> list[dict]:
    """Return the list of portfolio entries from a YAML file. Empty list if missing."""
    import yaml
    from pathlib import Path
    p = Path(path)
    if not p.exists():
        return []
    with open(p, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    # Both portfolio.yml and portfolio_watchlist.yml use a single top-level list.
    return data.get("portfolio") or data.get("watchlist") or []


def _latest_price_for(ticker: str) -> tuple[Optional[float], Optional[str], str]:
    """Return (price, date, source) for ticker — checking price_unified, then crypto_prices.

    'source' explains where the price came from for diagnostics:
        'price_unified' | 'crypto_prices' | 'cash' | 'missing'
    """
    t = ticker.strip()
    upper = t.upper()

    # Cash placeholders carry no price feed.
    if upper.endswith("-CASH"):
        return (1.0, None, "cash")

    # 1. Stocks / ETFs / FX / commodities — try price_unified first.
    df = sql(
        "SELECT close, date FROM price_unified WHERE ticker = ? "
        "ORDER BY date DESC LIMIT 1",
        (upper,),
    )
    if not df.empty and df["close"].iloc[0] is not None:
        return (float(df["close"].iloc[0]), str(df["date"].iloc[0]), "price_unified")

    # 2. Crypto — try crypto_prices using a few common slug conventions.
    crypto_candidates = []
    if upper.endswith("-USD"):
        crypto_candidates.append(t[:-4].lower())  # BTC-USD -> btc
        crypto_candidates.append(_CRYPTO_TICKER_TO_SLUG.get(upper))
    crypto_candidates.append(t.lower())
    crypto_candidates = [c for c in crypto_candidates if c]

    for slug in crypto_candidates:
        df = sql(
            "SELECT close, date FROM crypto_prices WHERE slug = ? "
            "ORDER BY date DESC LIMIT 1",
            (slug,),
        )
        if not df.empty and df["close"].iloc[0] is not None:
            return (float(df["close"].iloc[0]), str(df["date"].iloc[0]), "crypto_prices")

    return (None, None, "missing")


# Map common crypto trading symbols (yfinance-style) to CoinGecko slugs we store.
_CRYPTO_TICKER_TO_SLUG = {
    "BTC-USD":  "bitcoin",
    "ETH-USD":  "ethereum",
    "USDC-USD": "usd-coin",
    "USDT-USD": "tether",
    "ADA-USD":  "cardano",
    "LINK-USD": "chainlink",
    "AAVE-USD": "aave",
    "NEAR-USD": "near",
    "BNB-USD":  "binancecoin",
    "SOL-USD":  "solana",
    "DOT-USD":  "polkadot",
    "XRP-USD":  "ripple",
    "DOGE-USD": "dogecoin",
    "MATIC-USD": "matic-network",
    "AVAX-USD": "avalanche-2",
}


def holdings() -> pd.DataFrame:
    """Join portfolio.yml against the latest available price for each ticker.

    Returns a DataFrame with: ticker, name, category, broker, quantity, cost_basis_usd,
    last_price (in native currency!), last_price_date, price_source, position_value_native,
    pnl_native (None if cost_basis is 0 or price missing).

    NOTE: position_value_native is in the asset's NATIVE currency. Until an FX
    layer exists, do NOT sum across currencies. For mixed-currency portfolios
    you'll see EUR + USD + NOK rows with no conversion. See `portfolio.yml`
    cash entries for explicit USD balances.
    """
    entries = _load_portfolio_yaml(cfg.PORTFOLIO_YML)
    if not entries:
        return pd.DataFrame(
            columns=["ticker", "name", "category", "broker", "quantity",
                     "cost_basis_usd", "last_price", "last_price_date",
                     "price_source", "position_value_native", "pnl_native"]
        )

    rows = []
    for e in entries:
        ticker  = e.get("ticker", "")
        qty     = float(e.get("quantity") or 0)
        cb      = float(e.get("cost_basis_usd") or 0)

        price, pdate, psource = _latest_price_for(ticker)

        if psource == "cash":
            # Cash: cost_basis IS the balance; no separate price.
            value = cb
            pnl   = None
            price_for_display = None
        elif price is None:
            value = None
            pnl   = None
            price_for_display = None
        else:
            value = price * qty
            pnl   = (value - cb) if cb else None
            price_for_display = price

        rows.append({
            "ticker":               ticker,
            "name":                 e.get("name", ""),
            "category":             e.get("category", ""),
            "broker":               e.get("broker", ""),
            "quantity":             qty,
            "cost_basis_usd":       cb,
            "last_price":           price_for_display,
            "last_price_date":      pdate,
            "price_source":         psource,
            "position_value_native": value,
            "pnl_native":           pnl,
        })
    return pd.DataFrame(rows)


def portfolio_watchlist() -> pd.DataFrame:
    """Return portfolio_watchlist.yml as a DataFrame joined with latest price."""
    entries = _load_portfolio_yaml(cfg.PORTFOLIO_WATCHLIST_YML)
    if not entries:
        return pd.DataFrame(columns=["ticker", "name", "category",
                                     "last_price", "last_price_date", "price_source"])
    rows = []
    for e in entries:
        ticker = e.get("ticker", "")
        price, pdate, psource = _latest_price_for(ticker)
        rows.append({
            "ticker":          ticker,
            "name":            e.get("name", ""),
            "category":        e.get("category", ""),
            "last_price":      price,
            "last_price_date": pdate,
            "price_source":    psource,
        })
    return pd.DataFrame(rows)


if __name__ == "__main__":
    print(summary().to_string(index=False))
