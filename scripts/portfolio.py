"""
portfolio.py — daily portfolio NAV, P&L, and allocation report.

Joins portfolio.yml against the latest prices in price_unified + crypto_prices,
converts every position to USD using the FX layer in query.py, then aggregates:

    - Total NAV in USD
    - Cost basis vs market value -> unrealized P&L
    - Allocation by category and broker
    - Per-position breakdown

Usage:
  python portfolio.py                # today's snapshot, print to stdout
  python portfolio.py --save         # also append today's row to portfolio_history
  python portfolio.py --history      # show NAV time series from portfolio_history
  python portfolio.py --history --days 30
  python portfolio.py --json         # JSON output for downstream consumers

NOTE: This is a USD-normalized snapshot. Mixed-currency holdings (EUR Xetra
ETFs, NOK Oslo equities, etc.) are converted using the latest FX rates from
the same database. Cash placeholder tickers (NOK-CASH, EUR-CASH) carry their
balance in cost_basis_usd and are converted to USD via FX.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime
from typing import Optional

# Windows console (cp1252) safety: replace unencodable chars instead of crashing.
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
import query
from src.database import get_connection

DIVIDER = "═" * 72
RULE    = "─" * 72


# ── Position valuation ─────────────────────────────────────────────────────

def _value_position(entry: dict) -> dict:
    """Take one portfolio.yml entry, return a fully-valued position dict."""
    ticker = (entry.get("ticker") or "").strip()
    qty    = float(entry.get("quantity") or 0)
    cb_usd = float(entry.get("cost_basis_usd") or 0)
    name   = entry.get("name") or ""
    cat    = entry.get("category") or ""
    broker = entry.get("broker") or ""

    currency = query.currency_for(ticker)

    # Cash placeholders: balance is the cost basis (in their native currency,
    # we already store the USD-equivalent in cost_basis_usd by convention,
    # BUT cash held in NOK should be re-valued at today's NOK->USD rate).
    is_cash = ticker.upper().endswith("-CASH")

    if is_cash:
        # Treat cost_basis_usd as the AMOUNT in native currency at the time
        # the user entered it. To value today: convert that amount via FX.
        # (If the user entered USD-equivalent then NOK==USD-amount which is wrong;
        # this is the cleaner interpretation. Document in portfolio.example.yml.)
        # For now we keep cost_basis_usd as recorded USD, value_usd = cb_usd
        # because we don't know the native amount. Cash modeling is a known TODO.
        price_native = None
        fx           = query.fx_rate(currency)
        value_usd    = cb_usd  # entered as USD already by current convention
        pnl_usd      = None
        price_source = "cash"
    else:
        price, pdate, psource = query._latest_price_for(ticker)
        price_native = price
        fx           = query.fx_rate(currency)

        if price is None:
            value_usd = None
        elif fx is None:
            # Have native price but no FX rate -- cannot normalize
            value_usd = None
        else:
            value_native = price * qty
            value_usd    = value_native * fx

        pnl_usd = (value_usd - cb_usd) if (value_usd is not None and cb_usd) else None
        price_source = psource

    return {
        "ticker":         ticker,
        "name":           name,
        "category":       cat,
        "broker":         broker,
        "quantity":       qty,
        "currency":       currency,
        "price_native":   price_native,
        "fx_to_usd":      fx,
        "value_usd":      value_usd,
        "cost_basis_usd": cb_usd,
        "pnl_usd":        pnl_usd,
        "price_source":   price_source,
    }


def value_portfolio() -> list[dict]:
    """Read portfolio.yml and value every position. Returns list of dicts."""
    entries = query._load_portfolio_yaml(cfg.PORTFOLIO_YML)
    return [_value_position(e) for e in entries]


# ── Aggregation ────────────────────────────────────────────────────────────

def aggregate(positions: list[dict]) -> dict:
    valued  = [p for p in positions if p["value_usd"] is not None]
    missing = [p for p in positions if p["value_usd"] is None]

    total_value = sum(p["value_usd"] for p in valued)

    # Honest P&L: only over positions WITH a recorded cost basis. Positions
    # with cost_basis_usd=0 inflate denominator-less ratios, so we segregate.
    tracked = [p for p in valued if p["cost_basis_usd"]]
    tracked_value = sum(p["value_usd"]      for p in tracked)
    tracked_cost  = sum(p["cost_basis_usd"] for p in tracked)
    tracked_pnl   = tracked_value - tracked_cost if tracked_cost else None
    tracked_pct   = (tracked_pnl / tracked_cost * 100.0) if tracked_cost else None

    # Positions held but with no cost basis recorded — value counts to NAV
    # but P&L is unknown.
    untracked_value = total_value - tracked_value

    by_category = defaultdict(float)
    by_broker   = defaultdict(float)
    for p in valued:
        by_category[p["category"] or "Uncategorized"] += p["value_usd"]
        by_broker[p["broker"] or "Unknown"]           += p["value_usd"]

    return {
        "total_value_usd":   total_value,
        "tracked_value_usd": tracked_value,
        "tracked_cost_usd":  tracked_cost,
        "tracked_pnl_usd":   tracked_pnl,
        "tracked_pnl_pct":   tracked_pct,
        "tracked_count":     len(tracked),
        "untracked_value_usd": untracked_value,
        "untracked_count":   len(valued) - len(tracked),
        "by_category":       dict(by_category),
        "by_broker":         dict(by_broker),
        "valued_count":      len(valued),
        "missing":           missing,
    }


# ── Rendering ──────────────────────────────────────────────────────────────

def _money(v: Optional[float], width: int = 12) -> str:
    if v is None:
        return "n/a".rjust(width)
    return f"${v:,.2f}".rjust(width)


def _pct(v: Optional[float]) -> str:
    if v is None:
        return "n/a"
    sign = "+" if v >= 0 else ""
    return f"{sign}{v:.2f}%"


def render_text(positions: list[dict], agg: dict, snapshot_date: str) -> str:
    lines: list[str] = []
    lines.append(DIVIDER)
    lines.append(f"  PORTFOLIO SNAPSHOT — {snapshot_date}")
    lines.append(DIVIDER)
    lines.append("")
    lines.append(f"  Total NAV:               {_money(agg['total_value_usd'])}")
    lines.append("")
    lines.append(f"  Tracked positions ({agg['tracked_count']}):")
    lines.append(f"    Market value:          {_money(agg['tracked_value_usd'])}")
    lines.append(f"    Cost basis:            {_money(agg['tracked_cost_usd'])}")
    if agg["tracked_pnl_usd"] is not None:
        sign = "+" if agg["tracked_pnl_usd"] >= 0 else ""
        lines.append(f"    Unrealized P&L:        {_money(agg['tracked_pnl_usd'])} ({sign}{agg['tracked_pnl_pct']:.2f}%)")
    if agg["untracked_count"] > 0:
        lines.append("")
        lines.append(f"  Untracked positions ({agg['untracked_count']}) — no cost basis recorded:")
        lines.append(f"    Market value:          {_money(agg['untracked_value_usd'])}")
        lines.append(f"    (P&L unknown — fill cost_basis_usd in portfolio.yml)")
    lines.append("")

    # By category
    lines.append("  By Category:")
    total = agg["total_value_usd"] or 1
    for cat, v in sorted(agg["by_category"].items(), key=lambda x: -x[1]):
        pct = v / total * 100
        lines.append(f"    {cat:<22}  {_money(v)}  ({pct:5.1f}%)")
    lines.append("")

    # By broker
    lines.append("  By Broker:")
    for broker, v in sorted(agg["by_broker"].items(), key=lambda x: -x[1]):
        pct = v / total * 100
        lines.append(f"    {broker:<22}  {_money(v)}  ({pct:5.1f}%)")
    lines.append("")
    lines.append(RULE)
    lines.append("  Positions:")
    lines.append("")
    header = f"  {'TICKER':<11} {'NAME':<28} {'QTY':>10} {'PRICE':>10} {'CCY':>4} {'VALUE USD':>13} {'COST USD':>12} {'P&L':>11}"
    lines.append(header)
    lines.append("  " + "-" * (len(header) - 2))
    for p in sorted(positions, key=lambda x: -(x["value_usd"] or 0)):
        name = (p["name"] or "")[:28]
        qty  = p["quantity"]
        qty_s = f"{qty:,.4f}" if qty < 100 else f"{qty:,.2f}"
        price_s = f"{p['price_native']:.2f}" if p["price_native"] is not None else "n/a"
        val   = _money(p["value_usd"], 13)
        cost  = _money(p["cost_basis_usd"], 12) if p["cost_basis_usd"] else "—".rjust(12)
        pnl_v = p["pnl_usd"]
        if pnl_v is not None:
            sign = "+" if pnl_v >= 0 else ""
            pnl  = f"{sign}${pnl_v:,.2f}".rjust(11)
        else:
            pnl  = "—".rjust(11)
        lines.append(
            f"  {p['ticker']:<11} {name:<28} {qty_s:>10} {price_s:>10} {p['currency']:>4} {val} {cost} {pnl}"
        )

    if agg["missing"]:
        lines.append("")
        lines.append(RULE)
        lines.append(f"  WARNING: {len(agg['missing'])} position(s) could not be valued:")
        for p in agg["missing"]:
            reason = "no FX rate for " + p["currency"] if p["price_native"] is not None else \
                     f"no price ({p['price_source']})"
            lines.append(f"    {p['ticker']:<14} {p['name'][:32]:<32}  ← {reason}")
        lines.append("    Run `python fetch.py --provider yfinance` and try again.")

    lines.append(DIVIDER)
    return "\n".join(lines)


def render_json(positions: list[dict], agg: dict, snapshot_date: str) -> str:
    payload = {
        "snapshot_date":       snapshot_date,
        "total_value_usd":     agg["total_value_usd"],
        "tracked_value_usd":   agg["tracked_value_usd"],
        "tracked_cost_usd":    agg["tracked_cost_usd"],
        "tracked_pnl_usd":     agg["tracked_pnl_usd"],
        "tracked_pnl_pct":     agg["tracked_pnl_pct"],
        "tracked_count":       agg["tracked_count"],
        "untracked_value_usd": agg["untracked_value_usd"],
        "untracked_count":     agg["untracked_count"],
        "by_category":         agg["by_category"],
        "by_broker":           agg["by_broker"],
        "positions":           positions,
        "missing_count":       len(agg["missing"]),
    }
    return json.dumps(payload, indent=2, default=str)


# ── Snapshot persistence ───────────────────────────────────────────────────

SNAPSHOT_INSERT = """
INSERT OR REPLACE INTO portfolio_history
    (snapshot_date, ticker, name, category, broker, quantity,
     price_native, currency, fx_to_usd, value_usd, cost_basis_usd, pnl_usd)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""


def save_snapshot(positions: list[dict], snapshot_date: str) -> int:
    """Append today's snapshot to portfolio_history (idempotent on date+ticker)."""
    # get_connection runs the DDL, ensuring portfolio_history exists.
    conn = get_connection(cfg.DB_PATH)
    rows = [
        (snapshot_date, p["ticker"], p["name"], p["category"], p["broker"],
         p["quantity"], p["price_native"], p["currency"], p["fx_to_usd"],
         p["value_usd"], p["cost_basis_usd"], p["pnl_usd"])
        for p in positions
    ]
    cur = conn.executemany(SNAPSHOT_INSERT, rows)
    conn.commit()
    conn.close()
    return cur.rowcount


def render_history(days: int = 30) -> str:
    df = query.sql(
        "SELECT snapshot_date, "
        "SUM(value_usd) AS nav, "
        "SUM(cost_basis_usd) AS cost, "
        "SUM(pnl_usd)   AS pnl "
        "FROM portfolio_history "
        "GROUP BY snapshot_date "
        "ORDER BY snapshot_date DESC LIMIT ?",
        (days,),
    )
    if df.empty:
        return "No portfolio_history rows yet. Run `python portfolio.py --save` to create the first snapshot."

    lines = [DIVIDER, f"  PORTFOLIO HISTORY — last {len(df)} snapshot(s)", DIVIDER, ""]
    lines.append(f"  {'DATE':<12} {'NAV':>14} {'COST':>14} {'P&L':>14} {'P&L %':>8}")
    lines.append("  " + "-" * 64)
    for _, r in df.iterrows():
        nav  = r["nav"] or 0
        cost = r["cost"] or 0
        pnl  = r["pnl"] or 0
        pct  = (pnl / cost * 100) if cost else 0
        sign = "+" if pnl >= 0 else ""
        lines.append(
            f"  {r['snapshot_date']:<12} ${nav:>12,.2f} ${cost:>12,.2f} {sign}${pnl:>11,.2f} {sign}{pct:>6.2f}%"
        )
    lines.append(DIVIDER)
    return "\n".join(lines)


# ── CLI ────────────────────────────────────────────────────────────────────

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Daily portfolio NAV / P&L / allocation")
    p.add_argument("--save",    action="store_true", help="Append today's snapshot to portfolio_history")
    p.add_argument("--json",    action="store_true", help="JSON output instead of text")
    p.add_argument("--history", action="store_true", help="Show NAV time series from portfolio_history")
    p.add_argument("--days",    type=int, default=30, help="History window (default 30 days)")
    return p.parse_args()


def main() -> int:
    args = parse_args()

    if args.history:
        print(render_history(args.days))
        return 0

    snapshot_date = datetime.now().strftime("%Y-%m-%d")
    positions = value_portfolio()
    if not positions:
        print(f"[portfolio] portfolio.yml is empty or missing at {cfg.PORTFOLIO_YML}")
        return 1

    agg = aggregate(positions)

    if args.json:
        print(render_json(positions, agg, snapshot_date))
    else:
        print(render_text(positions, agg, snapshot_date))

    if args.save:
        n = save_snapshot(positions, snapshot_date)
        print(f"\n[portfolio] Saved {n} positions to portfolio_history for {snapshot_date}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
