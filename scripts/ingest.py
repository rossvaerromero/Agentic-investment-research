"""
Investment Research System — Main Ingestion Script

Usage:
    python ingest.py                          # ingest everything
    python ingest.py --structured-only        # skip ChromaDB document ingestion
    python ingest.py --unstructured-only      # skip SQLite structured ingestion
    python ingest.py --source price_data      # run only one structured ingestor
    python ingest.py --source documents       # run only the document ingestor

Available --source values:
    price_data, crypto, sentiment, fundamental, worldbank, shiller, documents
"""
import argparse
import logging
import sys
import time
from pathlib import Path

# sys.path shim so this script can be run as: python scripts/<name>.py
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config as cfg
from src.database import get_connection
from src.vector_store import get_collection
from src import reporter
from src.ingestors import (
    price_data,
    crypto,
    sentiment,
    fundamental,
    worldbank,
    shiller,
    documents,
)


def setup_logging() -> None:
    log_path = cfg.LOGS_DIR / "ingestion.log"
    fmt = "%(asctime)s  %(levelname)-8s  %(name)s — %(message)s"
    logging.basicConfig(
        level=logging.INFO,
        format=fmt,
        handlers=[
            logging.FileHandler(log_path, encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
    )


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Ingest investment research data")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--structured-only",   action="store_true", help="Skip ChromaDB ingestion")
    group.add_argument("--unstructured-only", action="store_true", help="Skip SQLite ingestion")
    p.add_argument(
        "--source",
        choices=["price_data", "crypto", "sentiment", "fundamental", "worldbank", "shiller", "documents"],
        help="Run only one ingestor",
    )
    return p.parse_args()


def main() -> None:
    args = parse_args()
    setup_logging()
    logger = logging.getLogger("ingest")

    logger.info("=" * 60)
    logger.info("Investment Research System — Ingestion Start")
    logger.info(f"Raw data dir : {cfg.RAW_DATA_DIR}")
    logger.info(f"Database     : {cfg.DB_PATH}")
    logger.info(f"ChromaDB dir : {cfg.CHROMA_DIR}")
    logger.info("=" * 60)

    t0 = time.time()

    # Initialise SQLite
    conn = get_connection(cfg.DB_PATH)
    logger.info("SQLite database initialised")

    # Initialise ChromaDB (always, even for structured-only, so reporter can query it)
    collection = get_collection(cfg.CHROMA_DIR, cfg.CHROMA_COLLECTION, cfg.EMBEDDING_MODEL)

    run_structured   = not args.unstructured_only
    run_unstructured = not args.structured_only

    if args.source:
        run_structured   = args.source != "documents"
        run_unstructured = args.source == "documents"

    # ── Structured ingestors ──────────────────────────────────────────────────
    if run_structured:
        if args.source in (None, "price_data"):
            price_data.run(conn, cfg)
        if args.source in (None, "crypto"):
            crypto.run(conn, cfg)
        if args.source in (None, "sentiment"):
            sentiment.run(conn, cfg)
        if args.source in (None, "fundamental"):
            fundamental.run(conn, cfg)
        if args.source in (None, "worldbank"):
            worldbank.run(conn, cfg)
        if args.source in (None, "shiller"):
            shiller.run(conn, cfg)

    # ── Unstructured ingestors ────────────────────────────────────────────────
    if run_unstructured:
        if args.source in (None, "documents"):
            documents.run(conn, collection, cfg)

    # ── Reports ───────────────────────────────────────────────────────────────
    logger.info("Generating reports …")
    audit = reporter.build_audit(conn, collection, cfg)
    reporter.write_reports(audit, cfg)

    elapsed = time.time() - t0
    logger.info(f"Ingestion complete in {elapsed:.1f}s")
    logger.info(f"Reports written to {cfg.REPORTS_DIR}/")

    conn.close()


if __name__ == "__main__":
    main()
