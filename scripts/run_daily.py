"""
run_daily.py — master orchestrator.

Runs the morning sequence in order:
  1. backup.py
  2. fetch.py --group hourly       (RSS news; cheap and fast)
  3. fetch.py --group daily        (yfinance, FRED daily, CoinGecko)
  4. briefing.py --email           (day-aware briefing + Gmail send)

Step failures are logged and DO NOT abort the rest. The briefing always runs
even if a fetch failed — better to email a slightly-stale briefing than email
nothing.

Usage:
  python run_daily.py            # standard run (Mon-Fri / Sat / Sun-skip)
  python run_daily.py --weekly   # also run fetch.py --group weekly
                                 # (use on Saturdays)
  python run_daily.py --no-email # don't send email; still saves the markdown
  python run_daily.py --no-backup # skip the backup step
"""
from __future__ import annotations

import argparse
import logging
import subprocess
import sys
import time
from datetime import datetime
from typing import Optional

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

logger = logging.getLogger("run_daily")


def _setup_logging() -> None:
    cfg.LOGS_DIR.mkdir(parents=True, exist_ok=True)
    log_path = cfg.LOGS_DIR / "run_daily.log"
    fmt = "%(asctime)s  %(levelname)-7s  %(name)s — %(message)s"
    logger.handlers.clear()
    logger.setLevel(logging.INFO)
    fh = logging.FileHandler(log_path, encoding="utf-8")
    fh.setFormatter(logging.Formatter(fmt))
    logger.addHandler(fh)
    logger.propagate = False


def _run_step(label: str, idx: int, total: int, args: list[str]) -> tuple[bool, float]:
    """Run a subprocess, log it, return (success, elapsed_s). Never raises."""
    cmd = [sys.executable, *args]
    print(f"[{idx}/{total}] {label}...", end=" ", flush=True)
    logger.info("Step %d/%d: %s -> %s", idx, total, label, " ".join(cmd))

    t0 = time.time()
    try:
        result = subprocess.run(
            cmd,
            cwd=str(cfg.PROJECT_DIR),
            capture_output=True,
            text=True,
            check=False,
            timeout=3600,
        )
    except subprocess.TimeoutExpired:
        elapsed = time.time() - t0
        logger.error("Step %s timed out after %.0fs", label, elapsed)
        print(f"TIMEOUT ({elapsed:.0f}s)")
        return (False, elapsed)
    except Exception as e:
        elapsed = time.time() - t0
        logger.error("Step %s failed to spawn: %s", label, e)
        print(f"FAILED to spawn ({e})")
        return (False, elapsed)

    elapsed = time.time() - t0
    ok = (result.returncode == 0)

    # Log the tail of stdout/stderr so the user-facing log has context.
    if result.stdout:
        for line in result.stdout.splitlines()[-20:]:
            logger.info("  [%s stdout] %s", label, line)
    if result.stderr:
        for line in result.stderr.splitlines()[-20:]:
            logger.warning("  [%s stderr] %s", label, line)

    if ok:
        print(f"done ({elapsed:.1f}s)")
    else:
        print(f"FAILED rc={result.returncode} ({elapsed:.1f}s) — see logs/run_daily.log")
        logger.error("Step %s exited with rc=%d", label, result.returncode)
    return (ok, elapsed)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Master orchestrator: backup + fetch + briefing")
    p.add_argument("--weekly",    action="store_true", help="Also run fetch.py --group weekly (Saturdays)")
    p.add_argument("--no-email",  action="store_true", help="Skip the email send")
    p.add_argument("--no-backup", action="store_true", help="Skip the backup step")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    _setup_logging()

    started = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"═══ run_daily.py started {started} ═══")
    logger.info("run_daily started (weekly=%s, email=%s, backup=%s)",
                args.weekly, not args.no_email, not args.no_backup)

    # Build step list dynamically
    steps: list[tuple[str, list[str]]] = []
    if not args.no_backup:
        steps.append(("Running backup",        ["scripts/backup.py"]))
    steps.append((    "Fetching news (hourly)", ["scripts/fetch.py", "--group", "hourly"]))
    steps.append((    "Fetching daily data",    ["scripts/fetch.py", "--group", "daily"]))
    if args.weekly:
        steps.append(("Fetching weekly data",   ["scripts/fetch.py", "--group", "weekly"]))
    briefing_args = ["scripts/briefing.py"] + (["--email"] if not args.no_email else []) + ["--no-fetch"]
    steps.append((    "Building briefing",      briefing_args))

    total = len(steps)
    results = []
    overall_t0 = time.time()
    for i, (label, sargs) in enumerate(steps, 1):
        ok, elapsed = _run_step(label, i, total, sargs)
        results.append((label, ok, elapsed))

    overall = time.time() - overall_t0

    # Summary
    print()
    print(f"═══ run_daily.py finished in {overall:.1f}s ═══")
    n_ok   = sum(1 for _, ok, _ in results if ok)
    n_fail = total - n_ok
    if n_fail:
        print(f"⚠️  {n_fail} of {total} steps failed — see logs/run_daily.log")
    else:
        receiver = getattr(cfg, "GMAIL_RECEIVER", None)
        if not args.no_email and receiver:
            print(f"Briefing sent to {receiver}")
        else:
            print("Briefing saved to reports/briefings/.")

    logger.info("run_daily finished (ok=%d, fail=%d, elapsed=%.1fs)", n_ok, n_fail, overall)
    return 0 if n_fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
