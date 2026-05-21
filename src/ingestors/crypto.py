import logging
import sqlite3
from pathlib import Path

import pandas as pd
from tqdm import tqdm

from src.database import batch_insert, log_failure, log_success

logger = logging.getLogger(__name__)

INSERT_SQL = """
    INSERT OR IGNORE INTO crypto_prices
        (slug, symbol, name, date, rank, open, high, low, close, volume, market_cap, close_ratio, spread)
    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
"""


def run(conn: sqlite3.Connection, cfg) -> None:
    logger.info("=== Crypto Prices Ingestion ===")
    path = cfg.KAGGLE_DIR / "crypto-markets.csv" / "crypto-markets.csv"
    if not path.exists():
        logger.warning(f"Crypto file not found: {path}")
        return

    try:
        df = pd.read_csv(path, parse_dates=["date"])
        rows = []
        for row in tqdm(df.itertuples(index=False), total=len(df), desc="  crypto", unit="row"):
            rows.append((
                row.slug,
                row.symbol,
                row.name,
                str(row.date.date()),
                int(row.ranknow)    if pd.notna(row.ranknow)    else None,
                float(row.open)     if pd.notna(row.open)       else None,
                float(row.high)     if pd.notna(row.high)       else None,
                float(row.low)      if pd.notna(row.low)        else None,
                float(row.close)    if pd.notna(row.close)      else None,
                float(row.volume)   if pd.notna(row.volume)     else None,
                float(row.market)   if pd.notna(row.market)     else None,
                float(row.close_ratio) if pd.notna(row.close_ratio) else None,
                float(row.spread)   if pd.notna(row.spread)     else None,
            ))
        inserted = batch_insert(conn, INSERT_SQL, rows, cfg.SQLITE_BATCH_SIZE)
        log_success(conn, str(path), "crypto_prices", inserted)
        logger.info(f"Crypto: {inserted:,} rows")
    except Exception as e:
        logger.error(f"Crypto ingestion failed: {e}")
        log_failure(conn, str(path), "crypto_prices", str(e))
