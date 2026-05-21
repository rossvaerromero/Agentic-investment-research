"""
Ingests 4 World Bank indicator ZIPs into worldbank_indicators.
Wide CSV format (Country × Year) → melted to long format (one row per country/year/indicator).
"""
import io
import logging
import sqlite3
import zipfile
from pathlib import Path

import pandas as pd
from tqdm import tqdm

from src.database import batch_insert, log_failure, log_success

logger = logging.getLogger(__name__)

INSERT_SQL = """
    INSERT OR IGNORE INTO worldbank_indicators
        (country_name, country_code, indicator_code, indicator_name, year, value)
    VALUES (?,?,?,?,?,?)
"""

# Maps ZIP filename fragment → indicator code (fallback if reading fails)
ZIP_INDICATOR_HINTS = {
    "NY.GDP.MKTP.KD.ZG": "GDP growth (annual %)",
    "NY.GDP.PCAP.KD.ZG": "GDP per capita growth (annual %)",
    "NY.GNP.ATLS.CD":    "GNI, Atlas method (current US$)",
    "FP.CPI.TOTL.ZG":    "Inflation, consumer prices (annual %)",
}


def _main_csv_name(zf: zipfile.ZipFile) -> str:
    for name in zf.namelist():
        if name.startswith("API_") and name.endswith(".csv") and "Metadata" not in name:
            return name
    raise FileNotFoundError("No main API_ CSV found in ZIP")


def _ingest_zip(conn: sqlite3.Connection, zip_path: Path, batch_size: int) -> None:
    try:
        with zipfile.ZipFile(zip_path) as zf:
            csv_name = _main_csv_name(zf)
            with zf.open(csv_name) as f:
                raw = f.read()

        # File structure: row0=DataSource, row1=blank, row2=LastUpdatedDate,
        # row3=blank, row4=header (Country Name, Country Code, ..., year cols)
        df = pd.read_csv(
            io.BytesIO(raw),
            skiprows=4,
            encoding="utf-8-sig",
        )

        # Identify year columns (numeric column names like '1960', '2023')
        id_cols   = ["Country Name", "Country Code", "Indicator Name", "Indicator Code"]
        year_cols = [c for c in df.columns if str(c).strip().isdigit()]

        long_df = df.melt(
            id_vars=id_cols,
            value_vars=year_cols,
            var_name="year",
            value_name="value",
        ).dropna(subset=["value"])

        long_df["year"] = long_df["year"].astype(int)

        rows = [
            (
                str(rec["Country Name"]),
                str(rec["Country Code"]),
                str(rec["Indicator Code"]),
                str(rec["Indicator Name"]),
                int(rec["year"]),
                float(rec["value"]),
            )
            for rec in tqdm(long_df.to_dict("records"), desc=f"  {zip_path.stem[:40]}", unit="row", leave=False)
        ]

        inserted = batch_insert(conn, INSERT_SQL, rows, batch_size)
        log_success(conn, str(zip_path), "worldbank_indicators", inserted)
        logger.info(f"Worldbank {zip_path.name}: {inserted:,} rows")

    except Exception as e:
        logger.error(f"Worldbank {zip_path.name} failed: {e}")
        log_failure(conn, str(zip_path), "worldbank_indicators", str(e))


def run(conn: sqlite3.Connection, cfg) -> None:
    logger.info("=== World Bank Indicators Ingestion ===")
    zips = sorted(cfg.WORLDBANK_DIR.glob("*.zip"))
    if not zips:
        logger.warning(f"No ZIP files found in {cfg.WORLDBANK_DIR}")
        return
    for zip_path in tqdm(zips, desc="  worldbank_zips", unit="zip"):
        _ingest_zip(conn, zip_path, cfg.SQLITE_BATCH_SIZE)
