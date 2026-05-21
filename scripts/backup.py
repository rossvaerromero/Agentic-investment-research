"""
backup.py — daily SQLite snapshot.

Copies data/investment.db to backups/investment_YYYY-MM-DD.db. Keeps last 7
days, deletes older snapshots. Logs everything. Never crashes.

Usage:
  python backup.py          # take today's backup, prune older than 7 days
  python backup.py --keep N # keep last N daily backups instead of 7
"""
from __future__ import annotations

import argparse
import logging
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

# Windows console (cp1252) safety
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

logger = logging.getLogger("backup")
BACKUP_DIR = cfg.PROJECT_DIR / "backups"
BACKUP_PREFIX = "investment_"


def _setup_logging() -> None:
    cfg.LOGS_DIR.mkdir(parents=True, exist_ok=True)
    log_path = cfg.LOGS_DIR / "backup.log"
    fmt = "%(asctime)s  %(levelname)-7s  %(name)s — %(message)s"
    logger.handlers.clear()
    logger.setLevel(logging.INFO)
    fh = logging.FileHandler(log_path, encoding="utf-8")
    fh.setFormatter(logging.Formatter(fmt))
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(logging.Formatter(fmt))
    logger.addHandler(fh)
    logger.addHandler(sh)
    logger.propagate = False


def _take_backup(date_str: str) -> Path | None:
    """Use SQLite's online backup API so we don't copy a partially-written file."""
    src = cfg.DB_PATH
    if not src.exists():
        logger.error("Source DB not found at %s — nothing to back up", src)
        return None

    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    dest = BACKUP_DIR / f"{BACKUP_PREFIX}{date_str}.db"

    try:
        # SQLite's .backup() is consistent under concurrent writes.
        with sqlite3.connect(str(src)) as src_conn, sqlite3.connect(str(dest)) as dst_conn:
            src_conn.backup(dst_conn)
        size_mb = dest.stat().st_size / (1024 * 1024)
        logger.info("Backed up %s -> %s (%.1f MB)", src.name, dest.name, size_mb)
        print(f"[backup] {src.name} -> backups/{dest.name} ({size_mb:.1f} MB)")
        return dest
    except Exception as e:
        logger.error("Backup failed: %s", e)
        # Fallback to plain file copy if .backup() fails for some reason
        try:
            shutil.copy2(src, dest)
            logger.warning("Used file-copy fallback (DB might be inconsistent if writes were in flight)")
            return dest
        except Exception as e2:
            logger.error("Fallback copy also failed: %s", e2)
            return None


def _prune(keep: int) -> int:
    """Delete oldest backups beyond `keep`. Returns count removed."""
    if not BACKUP_DIR.exists():
        return 0
    files = sorted(BACKUP_DIR.glob(f"{BACKUP_PREFIX}*.db"))
    if len(files) <= keep:
        return 0

    to_delete = files[: len(files) - keep]
    removed = 0
    for p in to_delete:
        try:
            p.unlink()
            logger.info("Pruned old backup: %s", p.name)
            print(f"[backup] Pruned old backup: {p.name}")
            removed += 1
        except Exception as e:
            logger.error("Could not delete %s: %s", p.name, e)
    return removed


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Daily SQLite snapshot")
    p.add_argument("--keep", type=int, default=7,
                   help="Number of daily backups to retain (default 7)")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    _setup_logging()

    today = datetime.now().strftime("%Y-%m-%d")
    logger.info("Backup start (date=%s, keep=%d)", today, args.keep)

    dest = _take_backup(today)
    if dest is None:
        # Logged inside; never crash.
        return 1

    pruned = _prune(args.keep)
    logger.info("Backup complete (pruned %d older snapshots)", pruned)
    return 0


if __name__ == "__main__":
    sys.exit(main())
