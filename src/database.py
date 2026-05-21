import sqlite3
import logging
from pathlib import Path
from contextlib import contextmanager

logger = logging.getLogger(__name__)

DDL = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous  = NORMAL;
PRAGMA cache_size   = -64000;
PRAGMA temp_store   = MEMORY;

CREATE TABLE IF NOT EXISTS price_history (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker         TEXT    NOT NULL,
    date           TEXT    NOT NULL,
    open           REAL,
    high           REAL,
    low            REAL,
    close          REAL,
    volume         INTEGER,
    open_int       INTEGER,
    adjusted_close REAL,
    source         TEXT    NOT NULL,
    UNIQUE(ticker, date, source)
);
CREATE INDEX IF NOT EXISTS idx_ph_ticker ON price_history(ticker);
CREATE INDEX IF NOT EXISTS idx_ph_date   ON price_history(date);

CREATE TABLE IF NOT EXISTS ticker_metadata (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker           TEXT    NOT NULL,
    exchange         TEXT,
    currency         TEXT,
    instrument_type  TEXT,
    timezone         TEXT,
    first_trade_date INTEGER,
    market_index     TEXT,
    source           TEXT,
    UNIQUE(ticker, source)
);

CREATE TABLE IF NOT EXISTS crypto_prices (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    slug        TEXT    NOT NULL,
    symbol      TEXT    NOT NULL,
    name        TEXT    NOT NULL,
    date        TEXT    NOT NULL,
    rank        INTEGER,
    open        REAL,
    high        REAL,
    low         REAL,
    close       REAL,
    volume      REAL,
    market_cap  REAL,
    close_ratio REAL,
    spread      REAL,
    UNIQUE(slug, date)
);

CREATE TABLE IF NOT EXISTS financial_news (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    sentiment TEXT    NOT NULL,
    text      TEXT    NOT NULL,
    source    TEXT    NOT NULL DEFAULT 'financial_phrasebank',
    UNIQUE(text)
);

CREATE TABLE IF NOT EXISTS social_sentiment (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    text   TEXT    NOT NULL,
    label  INTEGER,
    split  TEXT,
    source TEXT    DEFAULT 'twitter',
    UNIQUE(text)
);

CREATE TABLE IF NOT EXISTS analyst_ratings (
    id    INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT,
    date  TEXT,
    stock TEXT,
    UNIQUE(date, stock, title)
);

CREATE TABLE IF NOT EXISTS tech_employment (
    id                     INTEGER PRIMARY KEY AUTOINCREMENT,
    company                TEXT    NOT NULL,
    year                   INTEGER NOT NULL,
    employees_start        INTEGER,
    employees_end          INTEGER,
    new_hires              INTEGER,
    layoffs                INTEGER,
    net_change             INTEGER,
    hiring_rate_pct        REAL,
    attrition_rate_pct     REAL,
    revenue_billions_usd   REAL,
    stock_price_change_pct REAL,
    gdp_growth_us_pct      REAL,
    unemployment_rate_us_pct REAL,
    is_estimated           INTEGER,
    confidence_level       TEXT,
    data_quality_score     INTEGER,
    UNIQUE(company, year)
);

CREATE TABLE IF NOT EXISTS global_employment_gdp (
    id                     INTEGER PRIMARY KEY AUTOINCREMENT,
    country_name           TEXT    NOT NULL,
    year                   INTEGER NOT NULL,
    employment_agriculture REAL,
    employment_industry    REAL,
    employment_services    REAL,
    unemployment_rate      REAL,
    gdp_usd                REAL,
    UNIQUE(country_name, year)
);

CREATE TABLE IF NOT EXISTS worldbank_indicators (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    country_name   TEXT    NOT NULL,
    country_code   TEXT    NOT NULL,
    indicator_code TEXT    NOT NULL,
    indicator_name TEXT    NOT NULL,
    year           INTEGER NOT NULL,
    value          REAL,
    UNIQUE(country_code, indicator_code, year)
);

CREATE TABLE IF NOT EXISTS shiller_data (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    date              TEXT    NOT NULL,
    sp500_price       REAL,
    dividend          REAL,
    earnings          REAL,
    cpi               REAL,
    long_interest_rate REAL,
    real_price        REAL,
    real_dividend     REAL,
    real_earnings     REAL,
    cape              REAL,
    UNIQUE(date)
);

CREATE TABLE IF NOT EXISTS ingestion_log (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    file_path        TEXT    NOT NULL,
    table_name       TEXT,
    records_ingested INTEGER,
    status           TEXT,
    error_message    TEXT,
    ingested_at      TEXT    DEFAULT (datetime('now')),
    UNIQUE(file_path)
);

-- ── Phase 2 (intake system) tables ──────────────────────────────────────────

CREATE TABLE IF NOT EXISTS fetch_watermark (
    provider    TEXT NOT NULL,
    key         TEXT NOT NULL,
    last_value  TEXT,
    last_run    TEXT DEFAULT (datetime('now')),
    status      TEXT,
    error       TEXT,
    PRIMARY KEY (provider, key)
);

CREATE TABLE IF NOT EXISTS macro_series (
    provider    TEXT NOT NULL,
    series_id   TEXT NOT NULL,
    date        TEXT NOT NULL,
    value       REAL,
    units       TEXT,
    frequency   TEXT,
    UNIQUE(provider, series_id, date)
);
CREATE INDEX IF NOT EXISTS idx_macro_series ON macro_series(provider, series_id);

CREATE TABLE IF NOT EXISTS news_items (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    feed        TEXT NOT NULL,
    title       TEXT NOT NULL,
    link        TEXT NOT NULL UNIQUE,
    published   TEXT,
    summary     TEXT,
    language    TEXT,
    fetched_at  TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_news_published ON news_items(published);
CREATE INDEX IF NOT EXISTS idx_news_feed      ON news_items(feed);

CREATE TABLE IF NOT EXISTS research_papers (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source      TEXT NOT NULL,
    external_id TEXT NOT NULL,
    title       TEXT NOT NULL,
    authors     TEXT,
    year        INTEGER,
    venue       TEXT,
    abstract    TEXT,
    pdf_url     TEXT,
    topic       TEXT,
    fetched_at  TEXT DEFAULT (datetime('now')),
    UNIQUE(source, external_id)
);

CREATE TABLE IF NOT EXISTS web_documents (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    url          TEXT NOT NULL UNIQUE,
    domain       TEXT NOT NULL,
    title        TEXT,
    author       TEXT,
    published    TEXT,
    content_hash TEXT,
    char_count   INTEGER,
    fetched_at   TEXT DEFAULT (datetime('now'))
);

-- Daily portfolio NAV snapshot. Append-only history for time-series tracking.
-- Written by `python portfolio.py --save`. UNIQUE constraint makes re-runs idempotent.
CREATE TABLE IF NOT EXISTS portfolio_history (
    snapshot_date  TEXT NOT NULL,
    ticker         TEXT NOT NULL,
    name           TEXT,
    category       TEXT,
    broker         TEXT,
    quantity       REAL,
    price_native   REAL,
    currency       TEXT,
    fx_to_usd      REAL,
    value_usd      REAL,
    cost_basis_usd REAL,
    pnl_usd        REAL,
    UNIQUE(snapshot_date, ticker)
);
CREATE INDEX IF NOT EXISTS idx_portfolio_history_date ON portfolio_history(snapshot_date);

-- Deduplicated price view: one row per (ticker, date).
-- Priority: yfinance (freshest API pulls) > JSON (has adj close) > CSV > HMD fallback.
DROP VIEW IF EXISTS price_unified;
CREATE VIEW price_unified AS
SELECT ticker, date, open, high, low, close, volume, adjusted_close, source
FROM (
    SELECT *, ROW_NUMBER() OVER (
        PARTITION BY ticker, date
        ORDER BY CASE source
            WHEN 'yfinance'           THEN 0
            WHEN 'yfinance_fx'        THEN 0
            WHEN 'yfinance_commodity' THEN 0
            WHEN 'yfinance_bond'      THEN 0
            WHEN 'sp500_json'      THEN 1
            WHEN 'nasdaq_json'     THEN 2
            WHEN 'forbes2000_json' THEN 3
            WHEN 'sp500'           THEN 4
            WHEN 'nasdaq'          THEN 5
            WHEN 'forbes2000'      THEN 6
            WHEN 'stock_hmd'       THEN 7
            WHEN 'etf_hmd'         THEN 8
            ELSE 99
        END
    ) AS _rn
    FROM price_history
)
WHERE _rn = 1;
"""


def _ensure_crypto_source_column(conn: sqlite3.Connection) -> None:
    """Idempotent ALTER: add crypto_prices.source if missing."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(crypto_prices)").fetchall()}
    if "source" not in cols:
        conn.execute("ALTER TABLE crypto_prices ADD COLUMN source TEXT DEFAULT 'coinmarketcap'")
        conn.commit()


def get_connection(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.executescript(DDL)
    conn.commit()
    _ensure_crypto_source_column(conn)
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection):
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def batch_insert(conn: sqlite3.Connection, sql: str, rows: list, batch_size: int = 5_000) -> int:
    inserted = 0
    for i in range(0, len(rows), batch_size):
        chunk = rows[i : i + batch_size]
        with transaction(conn):
            conn.executemany(sql, chunk)
        inserted += len(chunk)
    return inserted


def log_success(conn: sqlite3.Connection, file_path: str, table: str, count: int) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO ingestion_log(file_path, table_name, records_ingested, status) VALUES (?,?,?,?)",
        (file_path, table, count, "success"),
    )
    conn.commit()


def log_failure(conn: sqlite3.Connection, file_path: str, table: str, error: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO ingestion_log(file_path, table_name, status, error_message) VALUES (?,?,?,?)",
        (file_path, table, "failed", error[:500]),
    )
    conn.commit()


def log_skipped(conn: sqlite3.Connection, file_path: str, reason: str = "") -> None:
    conn.execute(
        "INSERT OR REPLACE INTO ingestion_log(file_path, status, error_message) VALUES (?,?,?)",
        (file_path, "skipped", reason),
    )
    conn.commit()


# ── Phase 2 helpers ─────────────────────────────────────────────────────────

def read_watermark(conn: sqlite3.Connection, provider: str, key: str) -> str | None:
    row = conn.execute(
        "SELECT last_value FROM fetch_watermark WHERE provider = ? AND key = ?",
        (provider, key),
    ).fetchone()
    return row[0] if row else None


def write_watermark(
    conn: sqlite3.Connection,
    provider: str,
    key: str,
    last_value: str | None,
    status: str = "ok",
    error: str | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO fetch_watermark(provider, key, last_value, last_run, status, error)
        VALUES (?, ?, ?, datetime('now'), ?, ?)
        ON CONFLICT(provider, key) DO UPDATE SET
            last_value = excluded.last_value,
            last_run   = excluded.last_run,
            status     = excluded.status,
            error      = excluded.error
        """,
        (provider, key, last_value, status, error[:500] if error else None),
    )
    conn.commit()
