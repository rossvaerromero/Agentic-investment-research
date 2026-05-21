"""
fetch.py — automated data fetcher

Usage:
  python fetch.py                              # all daily fetchers
  python fetch.py --group hourly              # rss only
  python fetch.py --group weekly              # fred weekly, academic, etc.
  python fetch.py --provider yfinance
  python fetch.py --provider fred --key CPIAUCSL
  python fetch.py --since 2026-01-01          # override watermark
  python fetch.py --dry-run                   # show plan, no writes
  python fetch.py --status                    # print watermark table
"""
from __future__ import annotations

import argparse
import logging
import sqlite3
import sys
import time
from datetime import datetime
from typing import Optional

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
from src.fetchers import _base
from src.fetchers._base import (
    FetchLockError,
    FetchResult,
    acquire_lock,
    load_watchlist,
    release_lock,
)

# Available providers
PROVIDERS = ["yfinance", "fred", "rss", "coingecko", "firecrawl"]

# Group -> providers that participate
GROUP_PROVIDERS = {
    "hourly": ["rss"],
    "daily":  ["yfinance", "fred", "coingecko"],
    "weekly": ["fred", "firecrawl"],
}


def setup_logging() -> None:
    log_path = cfg.LOGS_DIR / "fetch.log"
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
    p = argparse.ArgumentParser(description="Automated data fetcher")
    p.add_argument("--group", choices=["hourly", "daily", "weekly"], help="Schedule group to run")
    p.add_argument("--provider", choices=PROVIDERS, help="Run only one provider")
    p.add_argument("--key", help="Run only one ticker/series/feed")
    p.add_argument("--since", help="Override watermark with YYYY-MM-DD")
    p.add_argument("--dry-run", action="store_true", help="Plan only, no writes")
    p.add_argument("--status", action="store_true", help="Print watermark table and exit")
    return p.parse_args()


def print_status(conn: sqlite3.Connection) -> None:
    rows = conn.execute(
        "SELECT provider, key, last_value, last_run, status, error FROM fetch_watermark "
        "ORDER BY last_run DESC"
    ).fetchall()
    if not rows:
        print("No fetches recorded yet. Run `python fetch.py --provider <name>` to populate.")
        return
    print(f"\n{'PROVIDER':14}  {'KEY':30}  {'LAST_VALUE':22}  {'LAST_RUN':20}  STATUS")
    print("-" * 100)
    for prov, key, lv, lr, st, err in rows:
        lv = (lv or "")[:22]
        lr = (lr or "")[:20]
        line = f"{prov:14}  {key:30}  {lv:22}  {lr:20}  {st or ''}"
        if err:
            line += f"  WARN: {err[:60]}"
        print(line)
    print()


def run_provider(conn, provider: str, watchlist, args) -> list[FetchResult]:
    if provider == "yfinance":
        from src.fetchers import yfinance_fetcher
        return yfinance_fetcher.run(
            conn, cfg, watchlist,
            group_filter=args.group, key_filter=args.key,
            since_override=args.since, dry_run=args.dry_run,
        )
    if provider == "fred":
        from src.fetchers import fred_fetcher
        return fred_fetcher.run(
            conn, cfg, watchlist,
            group_filter=args.group, key_filter=args.key,
            since_override=args.since, dry_run=args.dry_run,
        )
    if provider == "rss":
        from src.fetchers import rss_fetcher
        return rss_fetcher.run(
            conn, cfg, watchlist,
            group_filter=args.group, key_filter=args.key,
            since_override=args.since, dry_run=args.dry_run,
        )
    if provider == "coingecko":
        from src.fetchers import coingecko_fetcher
        return coingecko_fetcher.run(
            conn, cfg, watchlist,
            group_filter=args.group, key_filter=args.key,
            since_override=args.since, dry_run=args.dry_run,
        )
    if provider == "firecrawl":
        from src.fetchers import firecrawl_fetcher
        return firecrawl_fetcher.run(
            conn, cfg, watchlist,
            group_filter=args.group, key_filter=args.key,
            since_override=args.since, dry_run=args.dry_run,
        )
    raise ValueError(f"Unknown provider: {provider}")


def main() -> int:
    args = parse_args()
    setup_logging()
    log = logging.getLogger("fetch")

    conn = get_connection(cfg.DB_PATH)

    if args.status:
        print_status(conn)
        conn.close()
        return 0

    # Decide which providers to run
    if args.provider:
        providers_to_run = [args.provider]
    elif args.group:
        providers_to_run = GROUP_PROVIDERS.get(args.group, [])
    else:
        # Default: daily group
        providers_to_run = GROUP_PROVIDERS["daily"]

    if not providers_to_run:
        log.warning("No providers selected.")
        return 0

    log.info("=" * 60)
    log.info("Fetch start: providers=%s, group=%s, dry_run=%s",
             providers_to_run, args.group or "(default daily)", args.dry_run)

    # Lockfile (skip during dry-run)
    if not args.dry_run:
        try:
            acquire_lock(cfg.FETCH_LOCK)
        except FetchLockError as e:
            log.error(str(e))
            return 2

    t0 = time.time()
    all_results: list[FetchResult] = []
    try:
        watchlist = load_watchlist(cfg.WATCHLIST_YML)
        for provider in providers_to_run:
            log.info("--- provider: %s ---", provider)
            try:
                results = run_provider(conn, provider, watchlist, args)
            except Exception as e:
                log.exception("Provider %s crashed: %s", provider, e)
                results = [FetchResult(provider, "*", 0, "error", str(e))]
            all_results.extend(results)
    finally:
        if not args.dry_run:
            release_lock(cfg.FETCH_LOCK)
        conn.close()

    # Summary
    elapsed = time.time() - t0
    ok        = sum(1 for r in all_results if r.status == "ok")
    skipped   = sum(1 for r in all_results if r.status == "skipped")
    errored   = sum(1 for r in all_results if r.status == "error")
    rows      = sum(r.rows_written for r in all_results)
    log.info("-" * 60)
    log.info("Done in %.1fs — %d ok, %d skipped, %d errored, %d rows written",
             elapsed, ok, skipped, errored, rows)

    return 0 if errored == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
