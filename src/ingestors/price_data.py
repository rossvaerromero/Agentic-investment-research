"""
Ingests OHLCV price data from:
  - huge-market-data/Data/ETFs/     (1,344 .txt files)  → source='etf_hmd'
  - huge-market-data/Data/Stocks/   (7,195 .txt files)  → source='stock_hmd'
  - stock_market_data/{sp500,nasdaq,forbes2000}/csv/    → source per index
  - stock_market_data/{sp500,nasdaq,forbes2000}/json/   → price_history + ticker_metadata
"""
import json
import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
from tqdm import tqdm

from src.database import batch_insert, log_failure, log_skipped, log_success

logger = logging.getLogger(__name__)

PRICE_INSERT = """
    INSERT OR IGNORE INTO price_history
        (ticker, date, open, high, low, close, volume, open_int, adjusted_close, source)
    VALUES (?,?,?,?,?,?,?,?,?,?)
"""

META_INSERT = """
    INSERT OR IGNORE INTO ticker_metadata
        (ticker, exchange, currency, instrument_type, timezone, first_trade_date, market_index, source)
    VALUES (?,?,?,?,?,?,?,?)
"""


def _ticker_from_stem(stem: str) -> str:
    return stem.split(".")[0].upper()


def _ingest_hmd_dir(
    conn: sqlite3.Connection,
    directory: Path,
    source: str,
    batch_size: int,
) -> tuple[int, int]:
    files = sorted(directory.glob("*.txt"))
    total_rows = 0
    failed = 0
    rows_buf: list[tuple] = []

    for path in tqdm(files, desc=f"  {source}", unit="file", leave=False):
        try:
            df = pd.read_csv(path, parse_dates=["Date"])
            if df.empty:
                log_skipped(conn, str(path), "empty file")
                continue
            ticker = _ticker_from_stem(path.stem)
            for row in df.itertuples(index=False):
                rows_buf.append((
                    ticker,
                    str(row.Date.date()),
                    float(row.Open)   if pd.notna(row.Open)   else None,
                    float(row.High)   if pd.notna(row.High)   else None,
                    float(row.Low)    if pd.notna(row.Low)    else None,
                    float(row.Close)  if pd.notna(row.Close)  else None,
                    int(row.Volume)   if pd.notna(row.Volume)  else None,
                    int(row.OpenInt)  if pd.notna(row.OpenInt) else None,
                    None,
                    source,
                ))
                if len(rows_buf) >= batch_size:
                    batch_insert(conn, PRICE_INSERT, rows_buf, batch_size)
                    total_rows += len(rows_buf)
                    rows_buf = []
            log_success(conn, str(path), "price_history", len(df))
        except Exception as e:
            logger.error(f"[{source}] Failed {path.name}: {e}")
            log_failure(conn, str(path), "price_history", str(e))
            failed += 1

    if rows_buf:
        batch_insert(conn, PRICE_INSERT, rows_buf, batch_size)
        total_rows += len(rows_buf)

    return total_rows, failed


def _ingest_smd_csv_dir(
    conn: sqlite3.Connection,
    directory: Path,
    source: str,
    batch_size: int,
) -> tuple[int, int]:
    files = sorted(directory.glob("*.csv"))
    total_rows = 0
    failed = 0
    rows_buf: list[tuple] = []

    for path in tqdm(files, desc=f"  {source}", unit="file", leave=False):
        try:
            df = pd.read_csv(path)
            if df.empty:
                log_skipped(conn, str(path), "empty file")
                continue
            # sp500/nasdaq/forbes2000 dates are DD-MM-YYYY; dayfirst=True handles both formats
            df["Date"] = pd.to_datetime(df["Date"], dayfirst=True, errors="coerce")
            df = df.dropna(subset=["Date"])
            if df.empty:
                log_skipped(conn, str(path), "no valid dates after parse")
                continue
            ticker = path.stem.upper()
            for row in df.itertuples(index=False):
                raw_adj = getattr(row, "Adjusted_Close", None)
                adj = float(raw_adj) if raw_adj is not None and pd.notna(raw_adj) else None
                rows_buf.append((
                    ticker,
                    str(row.Date.date()),
                    float(row.Open)  if pd.notna(row.Open)  else None,
                    float(row.High)  if pd.notna(row.High)  else None,
                    float(row.Low)   if pd.notna(row.Low)   else None,
                    float(row.Close) if pd.notna(row.Close) else None,
                    int(row.Volume)  if pd.notna(row.Volume) else None,
                    None,
                    adj,
                    source,
                ))
                if len(rows_buf) >= batch_size:
                    batch_insert(conn, PRICE_INSERT, rows_buf, batch_size)
                    total_rows += len(rows_buf)
                    rows_buf = []
            log_success(conn, str(path), "price_history", len(df))
        except Exception as e:
            logger.error(f"[{source}] Failed {path.name}: {e}")
            log_failure(conn, str(path), "price_history", str(e))
            failed += 1

    if rows_buf:
        batch_insert(conn, PRICE_INSERT, rows_buf, batch_size)
        total_rows += len(rows_buf)

    return total_rows, failed


def _ingest_smd_json_dir(
    conn: sqlite3.Connection,
    directory: Path,
    market_index: str,
    batch_size: int,
) -> tuple[int, int]:
    files = sorted(directory.glob("*.json"))
    total_price = 0
    total_meta  = 0
    failed = 0
    price_buf: list[tuple] = []
    meta_rows: list[tuple] = []
    source = f"{market_index}_json"

    for path in tqdm(files, desc=f"  {source}", unit="file", leave=False):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)

            result = data["chart"]["result"]
            if not result:
                log_skipped(conn, str(path), "no chart result")
                continue
            result = result[0]
            meta   = result.get("meta", {})
            ticker = meta.get("symbol", path.stem).upper()

            meta_rows.append((
                ticker,
                meta.get("exchangeName"),
                meta.get("currency"),
                meta.get("instrumentType"),
                meta.get("timezone"),
                meta.get("firstTradeDate"),
                market_index,
                source,
            ))

            timestamps = result.get("timestamp", [])
            quotes     = result.get("indicators", {}).get("quote", [{}])[0]
            adj_closes = result.get("indicators", {}).get("adjclose", [{}])
            adj_list   = adj_closes[0].get("adjclose", []) if adj_closes else []

            opens   = quotes.get("open",   [None] * len(timestamps))
            highs   = quotes.get("high",   [None] * len(timestamps))
            lows    = quotes.get("low",    [None] * len(timestamps))
            closes  = quotes.get("close",  [None] * len(timestamps))
            volumes = quotes.get("volume", [None] * len(timestamps))

            for i, ts in enumerate(timestamps):
                try:
                    date_str = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
                except Exception:
                    continue
                adj = adj_list[i] if i < len(adj_list) else None
                price_buf.append((
                    ticker,
                    date_str,
                    opens[i]   if i < len(opens)   else None,
                    highs[i]   if i < len(highs)   else None,
                    lows[i]    if i < len(lows)     else None,
                    closes[i]  if i < len(closes)   else None,
                    volumes[i] if i < len(volumes)  else None,
                    None,
                    adj,
                    source,
                ))
                if len(price_buf) >= batch_size:
                    batch_insert(conn, PRICE_INSERT, price_buf, batch_size)
                    total_price += len(price_buf)
                    price_buf = []

            log_success(conn, str(path), "price_history", len(timestamps))
        except Exception as e:
            logger.error(f"[{source}] Failed {path.name}: {e}")
            log_failure(conn, str(path), "price_history", str(e))
            failed += 1

    if price_buf:
        batch_insert(conn, PRICE_INSERT, price_buf, batch_size)
        total_price += len(price_buf)

    if meta_rows:
        batch_insert(conn, META_INSERT, meta_rows, batch_size)
        total_meta = len(meta_rows)

    logger.info(f"[{source}] {total_price:,} price rows, {total_meta:,} metadata rows")
    return total_price, failed


def run(conn: sqlite3.Connection, cfg) -> None:
    logger.info("=== Price Data Ingestion ===")

    # huge-market-data ETFs
    rows, fails = _ingest_hmd_dir(conn, cfg.HUGE_MARKET_ETF_DIR, "etf_hmd", cfg.SQLITE_BATCH_SIZE)
    logger.info(f"ETFs (hmd): {rows:,} rows, {fails} failures")

    # huge-market-data Stocks
    rows, fails = _ingest_hmd_dir(conn, cfg.HUGE_MARKET_STK_DIR, "stock_hmd", cfg.SQLITE_BATCH_SIZE)
    logger.info(f"Stocks (hmd): {rows:,} rows, {fails} failures")

    # stock_market_data CSVs and JSONs
    for index_name in ("sp500", "nasdaq", "forbes2000"):
        base = cfg.STOCK_MARKET_DIR / index_name
        csv_dir  = base / "csv"
        json_dir = base / "json"

        if csv_dir.exists():
            rows, fails = _ingest_smd_csv_dir(conn, csv_dir, index_name, cfg.SQLITE_BATCH_SIZE)
            logger.info(f"{index_name} CSV: {rows:,} rows, {fails} failures")

        if json_dir.exists():
            rows, fails = _ingest_smd_json_dir(conn, json_dir, index_name, cfg.SQLITE_BATCH_SIZE)
            logger.info(f"{index_name} JSON: {rows:,} rows, {fails} failures")
