"""
Ingests Robert Shiller's historical S&P 500 market data from shiller_data.xls.
File format: OLE2 binary (.xls), requires xlrd<2.0.
Shiller date column uses decimal year format: 2024.01 → '2024-01'.
"""
import logging
import re
import sqlite3
from pathlib import Path

from tqdm import tqdm

from src.database import batch_insert, log_failure, log_success

logger = logging.getLogger(__name__)

INSERT_SQL = """
    INSERT OR IGNORE INTO shiller_data
        (date, sp500_price, dividend, earnings, cpi, long_interest_rate,
         real_price, real_dividend, real_earnings, cape)
    VALUES (?,?,?,?,?,?,?,?,?,?)
"""

# Known Shiller column name variants → normalized key
COL_MAP = {
    # Price
    "p":            "sp500_price",
    "price":        "sp500_price",
    "s&p comp.":    "sp500_price",
    "s&p comp":     "sp500_price",
    # Dividend
    "d":            "dividend",
    "dividend":     "dividend",
    # Earnings
    "e":            "earnings",
    "earnings":     "earnings",
    # CPI
    "cpi":          "cpi",
    # Long interest rate
    "gs10":         "long_interest_rate",
    "long rate":    "long_interest_rate",
    "interest rate": "long_interest_rate",
    "rate gs10":    "long_interest_rate",
    # Real price
    "real price":   "real_price",
    "real p":       "real_price",
    # Real dividend
    "real dividend": "real_dividend",
    "real d":       "real_dividend",
    # Real earnings
    "real earnings": "real_earnings",
    "real e":       "real_earnings",
    # CAPE / P/E10
    "cape":         "cape",
    "p/e10":        "cape",
    "cyclically adjusted p/e ratio": "cape",
}


def _decimal_year_to_str(val) -> str | None:
    """Convert 2024.01 → '2024-01', 2024.1 → '2024-01', etc."""
    try:
        f = float(val)
        year = int(f)
        month = round((f - year) * 100)
        if month == 0:
            month = 1
        return f"{year}-{month:02d}"
    except (TypeError, ValueError):
        return None


def _float_or_none(val):
    try:
        f = float(val)
        return f if f == f else None  # NaN check
    except (TypeError, ValueError):
        return None


def run(conn: sqlite3.Connection, cfg) -> None:
    logger.info("=== Shiller Data Ingestion ===")
    path = cfg.OTHER_DIR / "shiller_data.xls"
    if not path.exists():
        logger.warning(f"Shiller file not found: {path}")
        return

    try:
        import xlrd
    except ImportError:
        logger.error("xlrd not installed — run: pip install 'xlrd<2.0'")
        log_failure(conn, str(path), "shiller_data", "xlrd not installed")
        return

    try:
        wb = xlrd.open_workbook(str(path))

        # Data is on the 'Data' sheet (sheet index 1), not the 'Disclaimer' sheet
        ws = wb.sheet_by_name("Data") if "Data" in wb.sheet_names() else wb.sheet_by_index(0)
        logger.debug(f"Shiller sheet: {ws.name} — {ws.nrows} rows x {ws.ncols} cols")

        # Header is at row 7 (0-indexed); data starts at row 8.
        # Combine rows 4-7 to build composite column names for ambiguous single-letter headers.
        HEADER_ROW  = 7
        DATA_START  = 8

        # Build composite header: join non-empty parts from rows 4-7 per column
        composite_headers = []
        for c in range(ws.ncols):
            parts = []
            for r in range(4, HEADER_ROW + 1):
                v = str(ws.cell_value(r, c)).strip()
                if v:
                    parts.append(v)
            composite_headers.append(" ".join(parts).lower())
        logger.debug(f"Shiller composite headers: {composite_headers}")

        # Map each column index to our normalized field name
        col_idx: dict[str, int] = {}
        for c, h in enumerate(composite_headers):
            for pattern, field in COL_MAP.items():
                if pattern in h and field not in col_idx:
                    col_idx[field] = c
                    break

        # Column 0 is always the date in this file
        date_col = 0
        data_start = DATA_START

        rows = []
        for i in tqdm(range(data_start, ws.nrows), desc="  shiller", unit="row"):
            raw_date = ws.cell_value(i, date_col)
            date_str = _decimal_year_to_str(raw_date)
            if not date_str:
                continue

            def get(field: str):
                idx = col_idx.get(field)
                return _float_or_none(ws.cell_value(i, idx)) if idx is not None else None

            rows.append((
                date_str,
                get("sp500_price"),
                get("dividend"),
                get("earnings"),
                get("cpi"),
                get("long_interest_rate"),
                get("real_price"),
                get("real_dividend"),
                get("real_earnings"),
                get("cape"),
            ))

        inserted = batch_insert(conn, INSERT_SQL, rows, cfg.SQLITE_BATCH_SIZE)
        log_success(conn, str(path), "shiller_data", inserted)
        logger.info(f"Shiller data: {inserted:,} rows")

    except Exception as e:
        logger.error(f"Shiller ingestion failed: {e}")
        log_failure(conn, str(path), "shiller_data", str(e))
