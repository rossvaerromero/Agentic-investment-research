"""
valuation.py: standalone valuation snapshot (no LLM, no cost).

No LLM, no agents, no cost. Just calls the valuation_tools and prints
clean terminal tables. Use for a 2-second "is the multiple stretched?"
check before deciding whether to spend $0.50 on equity_research.py.

Usage:
  python valuation.py AAPL
  python valuation.py AAPL --peers MSFT,GOOGL,META
  python valuation.py AAPL --history 8
  python valuation.py AAPL --peers MSFT,GOOGL --history 4
"""
from __future__ import annotations

import argparse
import sys
from typing import Optional

# Windows console safety
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, OSError):
    pass

from src.tools.valuation_tools import (
    get_valuation_multiples,
    get_peer_multiples,
    get_earnings_history,
)


# ── Formatting helpers ────────────────────────────────────────────────────

def _fmt_num(v, places: int = 2, prefix: str = "") -> str:
    if v is None:
        return "n/a"
    try:
        f = float(v)
        return f"{prefix}{f:,.{places}f}"
    except (TypeError, ValueError):
        return str(v)


def _fmt_pct(v, places: int = 1) -> str:
    if v is None:
        return "n/a"
    try:
        f = float(v)
        return f"{f * 100:+.{places}f}%"
    except (TypeError, ValueError):
        return str(v)


def _fmt_money(v) -> str:
    if v is None:
        return "n/a"
    try:
        f = float(v)
        if abs(f) >= 1e12:
            return f"${f/1e12:.2f}T"
        if abs(f) >= 1e9:
            return f"${f/1e9:.2f}B"
        if abs(f) >= 1e6:
            return f"${f/1e6:.2f}M"
        if abs(f) >= 1e3:
            return f"${f/1e3:.2f}K"
        return f"${f:,.2f}"
    except (TypeError, ValueError):
        return str(v)


# ── Section printers ──────────────────────────────────────────────────────

def print_company_header(m: dict) -> None:
    print()
    print("═" * 72)
    print(f"  {m.get('ticker', '?')} — {m.get('company') or '(unknown name)'}")
    print(f"  {m.get('sector') or '?'} | {m.get('industry') or '?'}")
    print("═" * 72)
    price = m.get("current_price")
    ccy = m.get("currency") or ""
    if price is not None:
        print(f"  Current price: {_fmt_money(price)} {ccy}")
    print()


def print_multiples(m: dict) -> None:
    v = m.get("valuation") or {}
    p = m.get("profitability") or {}
    g = m.get("growth") or {}
    s = m.get("size") or {}
    r = m.get("risk") or {}
    a = m.get("analyst") or {}

    print("  ── Valuation multiples ──")
    print(f"    Trailing P/E:    {_fmt_num(v.get('trailing_pe'))}")
    print(f"    Forward P/E:     {_fmt_num(v.get('forward_pe'))}")
    print(f"    PEG:             {_fmt_num(v.get('peg_ratio'))}")
    print(f"    P/Sales:         {_fmt_num(v.get('price_to_sales'))}")
    print(f"    P/Book:          {_fmt_num(v.get('price_to_book'))}")
    print(f"    EV/EBITDA:       {_fmt_num(v.get('ev_to_ebitda'))}")
    print(f"    EV/Revenue:      {_fmt_num(v.get('ev_to_revenue'))}")
    print(f"    FCF yield:       {_fmt_pct(v.get('fcf_yield'))}")
    print(f"    Dividend yield:  {_fmt_pct(v.get('dividend_yield'))}")
    print()
    print("  ── Profitability ──")
    print(f"    Gross margin:    {_fmt_pct(p.get('gross_margin'))}")
    print(f"    Operating mgn:   {_fmt_pct(p.get('operating_margin'))}")
    print(f"    EBITDA margin:   {_fmt_pct(p.get('ebitda_margin'))}")
    print(f"    Profit margin:   {_fmt_pct(p.get('profit_margin'))}")
    print(f"    ROE:             {_fmt_pct(p.get('roe'))}")
    print(f"    ROA:             {_fmt_pct(p.get('roa'))}")
    print()
    print("  ── Growth ──")
    print(f"    Revenue YoY:     {_fmt_pct(g.get('revenue_growth_yoy'))}")
    print(f"    Earnings YoY:    {_fmt_pct(g.get('earnings_growth_yoy'))}")
    print(f"    Rev qtrly:       {_fmt_pct(g.get('revenue_quarterly_growth'))}")
    print(f"    EPS qtrly:       {_fmt_pct(g.get('earnings_quarterly_growth'))}")
    print()
    print("  ── Size & balance sheet ──")
    print(f"    Market cap:      {_fmt_money(s.get('market_cap'))}")
    print(f"    Enterprise val:  {_fmt_money(s.get('enterprise_value'))}")
    print(f"    Total debt:      {_fmt_money(s.get('total_debt'))}")
    print(f"    Cash:            {_fmt_money(s.get('cash'))}")
    print(f"    Net debt:        {_fmt_money(s.get('net_debt'))}")
    print()
    print("  ── Risk metrics ──")
    print(f"    Beta:            {_fmt_num(r.get('beta'))}")
    print(f"    Debt/Equity:     {_fmt_num(r.get('debt_to_equity'))}")
    print(f"    Current ratio:   {_fmt_num(r.get('current_ratio'))}")
    print()
    print("  ── Analyst consensus ──")
    print(f"    Target mean:     {_fmt_money(a.get('target_mean'))}")
    print(f"    Target high:     {_fmt_money(a.get('target_high'))}")
    print(f"    Target low:      {_fmt_money(a.get('target_low'))}")
    print(f"    Recommendation:  {a.get('recommendation') or 'n/a'}")
    print(f"    # analysts:      {a.get('num_analysts') or 'n/a'}")
    print()


def print_peer_table(p: dict) -> None:
    print("  ── Peer comparison ──")
    rows = p.get("rows") or []
    if not rows:
        print("    No peer data available.")
        print()
        return

    # Header
    hdr = f"    {'TICKER':<10} {'P/E':>8} {'FWD P/E':>8} {'EV/EBITDA':>10} {'P/S':>6} {'FCF YLD':>8} {'REV GR':>8}"
    print(hdr)
    print("    " + "-" * (len(hdr) - 4))
    for r in rows:
        if "error" in r:
            print(f"    {r['ticker']:<10}  ERROR: {r['error'][:50]}")
            continue
        print(f"    {r['ticker']:<10} "
              f"{_fmt_num(r['pe']):>8} "
              f"{_fmt_num(r['forward_pe']):>8} "
              f"{_fmt_num(r['ev_ebitda']):>10} "
              f"{_fmt_num(r['ps']):>6} "
              f"{_fmt_pct(r['fcf_yield']):>8} "
              f"{_fmt_pct(r['rev_growth']):>8}")

    # Stats
    stats = p.get("stats_peers_only") or {}
    if stats:
        print()
        print(f"    {'PEER STATS':<10} {'P/E':>8} {'FWD P/E':>8} {'EV/EBITDA':>10} {'P/S':>6} {'FCF YLD':>8} {'REV GR':>8}")
        print("    " + "-" * (len(hdr) - 4))
        for label, key in (("median", "median"), ("p25", "p25"), ("p75", "p75")):
            row = (f"    {label:<10} "
                   f"{_fmt_num(stats.get('pe', {}).get(key)):>8} "
                   f"{_fmt_num(stats.get('forward_pe', {}).get(key)):>8} "
                   f"{_fmt_num(stats.get('ev_ebitda', {}).get(key)):>10} "
                   f"{_fmt_num(stats.get('ps', {}).get(key)):>6} "
                   f"{_fmt_pct(stats.get('fcf_yield', {}).get(key)):>8} "
                   f"{_fmt_pct(stats.get('rev_growth', {}).get(key)):>8}")
            print(row)

    # Premium/discount
    pd = p.get("premium_discount_vs_peer_median") or {}
    if pd:
        print()
        print(f"    {p['ticker']} vs peer-median:")
        for metric, label in (("pe", "P/E"), ("forward_pe", "Fwd P/E"),
                              ("ev_ebitda", "EV/EBITDA"), ("ps", "P/Sales"),
                              ("fcf_yield", "FCF yield"), ("rev_growth", "Rev growth")):
            v = pd.get(metric)
            print(f"      {label:<12}: {_fmt_pct(v)}")
    print()


def print_earnings_history(h: dict) -> None:
    rows = h.get("history") or []
    if not rows:
        print("  ── Earnings history ──")
        print("    No earnings history available.")
        print()
        return
    print(f"  ── Earnings history (last {len(rows)}) ──")
    print(f"    {'DATE':<12} {'EST':>8} {'ACT':>8} {'SURPRISE':>10} {'NEXT-DAY':>10}")
    print("    " + "-" * 56)
    for r in rows:
        date_s     = (r.get("date") or "?")[:10]
        est        = _fmt_num(r.get("eps_estimate"))
        act        = _fmt_num(r.get("eps_actual"))
        surprise   = _fmt_pct(r.get("surprise_pct"))
        next_day   = _fmt_pct(r.get("next_day_return"))
        print(f"    {date_s:<12} {est:>8} {act:>8} {surprise:>10} {next_day:>10}")
    print()


# ── CLI ────────────────────────────────────────────────────────────────────

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Standalone valuation snapshot from yfinance (no LLM, no cost)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument("ticker", help="Stock ticker, e.g. AAPL")
    p.add_argument("--peers", help="Comma-separated peer tickers (3-8 recommended)",
                   default="")
    p.add_argument("--history", type=int, default=0,
                   help="Add last N quarters of earnings history (default 0 = skip)")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    ticker = args.ticker.upper().strip()

    # 1. Single-ticker multiples
    m = get_valuation_multiples(ticker)
    if "error" in m:
        print(f"[error] {ticker}: {m['error']}", file=sys.stderr)
        return 1
    print_company_header(m)
    print_multiples(m)

    # 2. Peer comparison
    if args.peers.strip():
        peers = [p.strip().upper() for p in args.peers.split(",") if p.strip()]
        if peers:
            p = get_peer_multiples(ticker, peers)
            print_peer_table(p)

    # 3. Earnings history
    if args.history > 0:
        h = get_earnings_history(ticker, quarters=args.history)
        print_earnings_history(h)

    print("═" * 72)
    print(f"  Snapshot complete. No LLM calls made. Cost: $0.00")
    print("═" * 72)
    return 0


if __name__ == "__main__":
    sys.exit(main())
