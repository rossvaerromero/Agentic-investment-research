"""
intake.py — drain the inbox/ folder

Drop files into inbox/ (or into subfolders like inbox/prices/, inbox/docs/),
then run this script. The router detects each file's type, dispatches to the
right ingestor, and moves the file to inbox/_processed/<date>/ on success or
inbox/_failed/ on error (with a .reason sidecar file explaining why).

Usage:
  python intake.py
  python intake.py --dry-run            # show what would happen, no writes
"""
from __future__ import annotations

import argparse
import logging
import sys

# Windows console (cp1252) safety: replace unencodable chars instead of crashing
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, OSError):
    pass

# sys.path shim so this script can be run as: python scripts/<name>.py
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config as cfg
from src.database import get_connection
from src.vector_store import get_collection
from src.ingestors import inbox_router


def setup_logging() -> None:
    log_path = cfg.LOGS_DIR / "intake.log"
    fmt = "%(asctime)s  %(levelname)-7s  %(name)s — %(message)s"
    logging.basicConfig(
        level=logging.INFO,
        format=fmt,
        handlers=[
            logging.FileHandler(log_path, encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
    )


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Drain the inbox/ folder")
    p.add_argument("--dry-run", action="store_true", help="Show plan, no writes or moves")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    setup_logging()
    log = logging.getLogger("intake")

    log.info("=" * 60)
    log.info("Inbox drain: %s (dry_run=%s)", cfg.INBOX_DIR, args.dry_run)

    conn = get_connection(cfg.DB_PATH)
    collection = get_collection(cfg.CHROMA_DIR, cfg.CHROMA_COLLECTION, cfg.EMBEDDING_MODEL)

    summary = inbox_router.run(conn, collection, cfg, dry_run=args.dry_run)
    conn.close()

    log.info("-" * 60)
    log.info("Inbox: %d processed, %d failed, %d skipped",
             summary.get("processed", 0), summary.get("failed", 0), summary.get("skipped", 0))
    return 0 if summary.get("failed", 0) == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
