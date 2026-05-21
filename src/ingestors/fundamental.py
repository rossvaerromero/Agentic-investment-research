"""
Ingests:
  - analyst_ratings_processed.csv
  - tech_employment_2000_2025.csv
  - Employment_Unemployment_GDP_data.csv (global employment/GDP 1991-2022)
"""
import logging
import sqlite3

import pandas as pd
from tqdm import tqdm

from src.database import batch_insert, log_failure, log_success

logger = logging.getLogger(__name__)

ANALYST_INSERT = """
    INSERT OR IGNORE INTO analyst_ratings (title, date, stock)
    VALUES (?,?,?)
"""

TECH_EMP_INSERT = """
    INSERT OR IGNORE INTO tech_employment
        (company, year, employees_start, employees_end, new_hires, layoffs, net_change,
         hiring_rate_pct, attrition_rate_pct, revenue_billions_usd, stock_price_change_pct,
         gdp_growth_us_pct, unemployment_rate_us_pct, is_estimated, confidence_level,
         data_quality_score)
    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
"""

GLOBAL_EMP_INSERT = """
    INSERT OR IGNORE INTO global_employment_gdp
        (country_name, year, employment_agriculture, employment_industry,
         employment_services, unemployment_rate, gdp_usd)
    VALUES (?,?,?,?,?,?,?)
"""


def _float_or_none(val):
    try:
        return float(val) if pd.notna(val) else None
    except (TypeError, ValueError):
        return None


def _int_or_none(val):
    try:
        return int(val) if pd.notna(val) else None
    except (TypeError, ValueError):
        return None


def run(conn: sqlite3.Connection, cfg) -> None:
    logger.info("=== Fundamental Data Ingestion ===")

    # Analyst ratings
    ar_path = cfg.KAGGLE_DIR / "analyst_ratings_processed.csv" / "analyst_ratings_processed.csv"
    if ar_path.exists():
        try:
            df = pd.read_csv(ar_path)
            rows = [
                (
                    str(row.title) if pd.notna(row.title) else None,
                    str(row.date)  if pd.notna(row.date)  else None,
                    str(row.stock) if pd.notna(row.stock) else None,
                )
                for row in tqdm(df.itertuples(index=False), total=len(df), desc="  analyst_ratings", unit="row")
            ]
            inserted = batch_insert(conn, ANALYST_INSERT, rows, cfg.SQLITE_BATCH_SIZE)
            log_success(conn, str(ar_path), "analyst_ratings", inserted)
            logger.info(f"Analyst ratings: {inserted:,} rows")
        except Exception as e:
            logger.error(f"Analyst ratings failed: {e}")
            log_failure(conn, str(ar_path), "analyst_ratings", str(e))
    else:
        logger.warning(f"Analyst ratings not found: {ar_path}")

    # Tech employment
    te_path = cfg.KAGGLE_DIR / "tech_employment_2000_2025" / "tech_employment_2000_2025.csv"
    if te_path.exists():
        try:
            df = pd.read_csv(te_path)
            rows = []
            for row in tqdm(df.itertuples(index=False), total=len(df), desc="  tech_employment", unit="row"):
                is_est = None
                if pd.notna(row.is_estimated):
                    val = str(row.is_estimated).lower()
                    is_est = 1 if val in ("true", "1", "yes") else 0
                rows.append((
                    str(row.company),
                    _int_or_none(row.year),
                    _int_or_none(row.employees_start),
                    _int_or_none(row.employees_end),
                    _int_or_none(row.new_hires),
                    _int_or_none(row.layoffs),
                    _int_or_none(row.net_change),
                    _float_or_none(row.hiring_rate_pct),
                    _float_or_none(row.attrition_rate_pct),
                    _float_or_none(row.revenue_billions_usd),
                    _float_or_none(row.stock_price_change_pct),
                    _float_or_none(row.gdp_growth_us_pct),
                    _float_or_none(row.unemployment_rate_us_pct),
                    is_est,
                    str(row.confidence_level) if pd.notna(row.confidence_level) else None,
                    _int_or_none(row.data_quality_score),
                ))
            inserted = batch_insert(conn, TECH_EMP_INSERT, rows, cfg.SQLITE_BATCH_SIZE)
            log_success(conn, str(te_path), "tech_employment", inserted)
            logger.info(f"Tech employment: {inserted:,} rows")
        except Exception as e:
            logger.error(f"Tech employment failed: {e}")
            log_failure(conn, str(te_path), "tech_employment", str(e))
    else:
        logger.warning(f"Tech employment not found: {te_path}")

    # Global employment/GDP
    ge_dir  = cfg.KAGGLE_DIR / "global-Jobs-gdp-unemployment-data-(1991\u20132022)"
    ge_path = ge_dir / "Employment_Unemployment_GDP_data.csv"
    if ge_path.exists():
        try:
            df = pd.read_csv(ge_path)
            # Rename columns to safe identifiers for reliable access
            col_map = {
                df.columns[0]: "country_name",
                df.columns[1]: "year",
                df.columns[2]: "employment_agriculture",
                df.columns[3]: "employment_industry",
                df.columns[4]: "employment_services",
                df.columns[5]: "unemployment_rate",
                df.columns[6]: "gdp_usd",
            }
            df = df.rename(columns=col_map)
            rows = []
            for rec in tqdm(df.to_dict("records"), desc="  global_emp_gdp", unit="row"):
                rows.append((
                    str(rec["country_name"]),
                    _int_or_none(rec["year"]),
                    _float_or_none(rec["employment_agriculture"]),
                    _float_or_none(rec["employment_industry"]),
                    _float_or_none(rec["employment_services"]),
                    _float_or_none(rec["unemployment_rate"]),
                    _float_or_none(rec["gdp_usd"]),
                ))
            inserted = batch_insert(conn, GLOBAL_EMP_INSERT, rows, cfg.SQLITE_BATCH_SIZE)
            log_success(conn, str(ge_path), "global_employment_gdp", inserted)
            logger.info(f"Global employment/GDP: {inserted:,} rows")
        except Exception as e:
            logger.error(f"Global employment failed: {e}")
            log_failure(conn, str(ge_path), "global_employment_gdp", str(e))
    else:
        logger.warning(f"Global employment not found: {ge_path}")
