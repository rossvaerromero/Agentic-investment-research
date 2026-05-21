"""
Ingests:
  - Financial news sentiment (FinancialPhraseBank, no header row)
  - Twitter financial sentiment (train + valid splits)
"""
import logging
import sqlite3

import pandas as pd
from tqdm import tqdm

from src.database import batch_insert, log_failure, log_success

logger = logging.getLogger(__name__)

NEWS_INSERT = """
    INSERT OR IGNORE INTO financial_news (sentiment, text, source)
    VALUES (?,?,'financial_phrasebank')
"""

TWITTER_INSERT = """
    INSERT OR IGNORE INTO social_sentiment (text, label, split, source)
    VALUES (?,?,'twitter',?)
"""

# Corrected column order — file actually has split, then source
TWITTER_INSERT = """
    INSERT OR IGNORE INTO social_sentiment (text, label, split, source)
    VALUES (?,?,?,'twitter')
"""


def run(conn: sqlite3.Connection, cfg) -> None:
    logger.info("=== Sentiment Data Ingestion ===")

    # Financial news — NO header row; columns are: sentiment, text
    news_path = cfg.KAGGLE_DIR / "Finanial News" / "all-data.csv"
    if news_path.exists():
        try:
            df = pd.read_csv(
                news_path,
                header=None,
                names=["sentiment", "text"],
                encoding="latin-1",
                on_bad_lines="skip",
            )
            rows = [
                (str(row.sentiment).strip(), str(row.text).strip())
                for row in tqdm(df.itertuples(index=False), total=len(df), desc="  fin_news", unit="row")
                if pd.notna(row.text) and str(row.text).strip()
            ]
            inserted = batch_insert(conn, NEWS_INSERT, rows, cfg.SQLITE_BATCH_SIZE)
            log_success(conn, str(news_path), "financial_news", inserted)
            logger.info(f"Financial news: {inserted:,} rows")
        except Exception as e:
            logger.error(f"Financial news failed: {e}")
            log_failure(conn, str(news_path), "financial_news", str(e))
    else:
        logger.warning(f"Financial news not found: {news_path}")

    # Twitter — train + valid
    for split_name, filename in [("train", "train_data.csv"), ("valid", "valid_data.csv")]:
        path = cfg.KAGGLE_DIR / "Twitter" / filename
        if not path.exists():
            logger.warning(f"Twitter {split_name} not found: {path}")
            continue
        try:
            df = pd.read_csv(path, encoding="utf-8", on_bad_lines="skip")
            rows = [
                (str(row.text).strip(), int(row.label) if pd.notna(row.label) else None, split_name)
                for row in tqdm(df.itertuples(index=False), total=len(df), desc=f"  twitter_{split_name}", unit="row")
                if pd.notna(row.text) and str(row.text).strip()
            ]
            inserted = batch_insert(conn, TWITTER_INSERT, rows, cfg.SQLITE_BATCH_SIZE)
            log_success(conn, str(path), "social_sentiment", inserted)
            logger.info(f"Twitter {split_name}: {inserted:,} rows")
        except Exception as e:
            logger.error(f"Twitter {split_name} failed: {e}")
            log_failure(conn, str(path), "social_sentiment", str(e))
