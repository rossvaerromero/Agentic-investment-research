"""
briefing.py — day-aware market briefing.

Mode is chosen automatically from today's weekday:
  Monday    -> "Weekend Briefing"  (no price tables, weekend news only)
  Tue-Fri   -> "Market Briefing"   (yesterday's close, last-2-day moves)
  Saturday  -> "Weekly Recap"      (Friday close + 5-day moves + week of news)
  Sunday    -> skip (exits cleanly with code 0)

Sends a structured summary to Claude Haiku, saves markdown to
reports/briefings/YYYY-MM-DD.md, optionally emails via Gmail SMTP.

Usage:
  python briefing.py                # generate today's briefing
  python briefing.py --print        # also print to terminal
  python briefing.py --email        # also send via Gmail SMTP
  python briefing.py --no-llm       # skip LLM call, save raw data only
  python briefing.py --no-fetch     # skip auto-fetch even if data is stale
  python briefing.py --no-snapshot  # skip auto-saving today's portfolio snapshot
  python briefing.py --test-llm     # tiny LLM ping to verify auth/network
  python briefing.py --debug        # verbose + re-raise API exceptions
"""
from __future__ import annotations

import argparse
import logging
import sqlite3
import subprocess
import sys
import traceback
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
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

CLAUDE_MODEL = "claude-haiku-4-5-20251001"

# ── Day-aware mode selection ──────────────────────────────────────────────

MODE_STANDARD       = "standard"        # Tue-Fri
MODE_WEEKEND_RECAP  = "weekend_recap"   # Mon
MODE_WEEKLY_RECAP   = "weekly_recap"    # Sat
MODE_SKIP           = "skip"            # Sun


def _select_mode(today: Optional[date] = None) -> str:
    today = today or datetime.now().date()
    wd = today.weekday()  # Mon=0 ... Sun=6
    if wd == 0:
        return MODE_WEEKEND_RECAP
    if wd in (1, 2, 3, 4):
        return MODE_STANDARD
    if wd == 5:
        return MODE_WEEKLY_RECAP
    return MODE_SKIP  # Sunday


def _subject_for(mode: str, briefing_date: str) -> str:
    if mode == MODE_WEEKEND_RECAP:
        return f"Weekend Briefing — {briefing_date}"
    if mode == MODE_WEEKLY_RECAP:
        return f"Weekly Recap — {briefing_date}"
    return f"Market Briefing — {briefing_date}"

# Logger — file handler attached in setup_logging(); also mirrors WARNING+ to stderr.
logger = logging.getLogger("briefing")


def setup_logging(debug: bool = False) -> None:
    cfg.LOGS_DIR.mkdir(parents=True, exist_ok=True)
    log_path = cfg.LOGS_DIR / "briefing.log"
    fmt = "%(asctime)s  %(levelname)-7s  %(name)s — %(message)s"
    level = logging.DEBUG if debug else logging.INFO

    logger.handlers.clear()
    logger.setLevel(level)
    fh = logging.FileHandler(log_path, encoding="utf-8")
    fh.setLevel(level)
    fh.setFormatter(logging.Formatter(fmt))
    sh = logging.StreamHandler(sys.stderr)  # WARNING+ goes to stderr so it's never lost
    sh.setLevel(logging.WARNING if not debug else logging.DEBUG)
    sh.setFormatter(logging.Formatter(fmt))
    logger.addHandler(fh)
    logger.addHandler(sh)
    logger.propagate = False

# Tickers to highlight in the briefing — chosen for breadth, not portfolio-bias.
INDICES = [
    ("^GSPC",   "S&P 500"),
    ("^IXIC",   "NASDAQ"),
    ("^DJI",    "Dow Jones"),
    ("^RUT",    "Russell 2000"),
    ("^VIX",    "VIX"),
    ("^FTSE",   "FTSE 100"),
    ("^GDAXI",  "DAX"),
    ("^N225",   "Nikkei 225"),
    ("^HSI",    "Hang Seng"),
    ("^STOXX50E", "Euro Stoxx 50"),
]

COMMODITIES = [
    ("CL=F", "WTI Crude"),
    ("BZ=F", "Brent Crude"),
    ("NG=F", "Natural Gas"),
    ("GC=F", "Gold"),
    ("SI=F", "Silver"),
    ("HG=F", "Copper"),
]

FX = [
    ("EURUSD=X", "EUR/USD"),
    ("GBPUSD=X", "GBP/USD"),
    ("USDJPY=X", "USD/JPY"),
    ("USDNOK=X", "USD/NOK"),
    ("DX-Y.NYB", "Dollar Index"),
]

BONDS = [
    ("^TNX", "10yr Treasury Yield"),
    ("^TYX", "30yr Treasury Yield"),
    ("^IRX", "3mo T-Bill"),
]

# FRED series to surface latest reading for.
MACRO_SERIES = [
    ("FEDFUNDS",     "Fed Funds Rate"),
    ("T10Y2Y",       "Yield Curve Spread"),
    ("CPIAUCSL",     "CPI All Items"),
    ("CPILFESL",     "Core CPI"),
    ("UNRATE",       "Unemployment Rate"),
    ("PAYEMS",       "Nonfarm Payrolls"),
    ("M2SL",         "M2 Money Supply"),
    ("BAMLH0A0HYM2", "High Yield Spread"),
]


# ── Data extraction ────────────────────────────────────────────────────────

def _conn() -> sqlite3.Connection:
    return sqlite3.connect(cfg.DB_PATH)


def _last_two_closes(conn, ticker: str) -> tuple[Optional[float], Optional[float], Optional[str]]:
    """Return (latest_close, prior_close, latest_date) from price_unified."""
    rows = conn.execute(
        "SELECT date, close FROM price_unified WHERE ticker = ? AND close IS NOT NULL "
        "ORDER BY date DESC LIMIT 2",
        (ticker.upper(),),
    ).fetchall()
    if not rows:
        return (None, None, None)
    latest_date, latest_close = rows[0]
    prior_close = rows[1][1] if len(rows) > 1 else None
    return (latest_close, prior_close, latest_date)


def _move_pct(latest: Optional[float], prior: Optional[float]) -> Optional[float]:
    if latest is None or prior is None or prior == 0:
        return None
    return (latest - prior) / prior * 100.0


def _ticker_block(conn, items: list[tuple[str, str]]) -> list[dict]:
    out = []
    for ticker, label in items:
        latest, prior, ldate = _last_two_closes(conn, ticker)
        out.append({
            "ticker": ticker,
            "label":  label,
            "close":  latest,
            "prior":  prior,
            "pct":    _move_pct(latest, prior),
            "date":   ldate,
        })
    return out


def _last_close_5_days_ago(conn, ticker: str) -> tuple[Optional[float], Optional[float], Optional[str]]:
    """Return (latest_close, close_5_trading_days_ago, latest_date)."""
    rows = conn.execute(
        "SELECT date, close FROM price_unified WHERE ticker = ? AND close IS NOT NULL "
        "ORDER BY date DESC LIMIT 6",
        (ticker.upper(),),
    ).fetchall()
    if not rows:
        return (None, None, None)
    latest_date, latest_close = rows[0]
    five_back = rows[5][1] if len(rows) > 5 else (rows[-1][1] if len(rows) > 1 else None)
    return (latest_close, five_back, latest_date)


def _ticker_block_5d(conn, items: list[tuple[str, str]]) -> list[dict]:
    """Same shape as _ticker_block, but 'prior' column is the close 5 trading days ago."""
    out = []
    for ticker, label in items:
        latest, prior, ldate = _last_close_5_days_ago(conn, ticker)
        out.append({
            "ticker": ticker,
            "label":  label,
            "close":  latest,
            "prior":  prior,
            "pct":    _move_pct(latest, prior),
            "date":   ldate,
        })
    return out


def _news_since(conn, days_back: int, limit: int = 30) -> list[dict]:
    """Top headlines since N days ago (by published timestamp)."""
    cutoff = (datetime.now() - timedelta(days=days_back)).isoformat()
    rows = conn.execute(
        "SELECT feed, published, title, link FROM news_items "
        "WHERE published IS NOT NULL AND published >= ? "
        "ORDER BY published DESC LIMIT ?",
        (cutoff, limit),
    ).fetchall()
    return [{"feed": f, "published": p, "title": t, "link": l} for (f, p, t, l) in rows]


def _macro_latest(conn) -> list[dict]:
    out = []
    for sid, label in MACRO_SERIES:
        row = conn.execute(
            "SELECT date, value, units, frequency FROM macro_series "
            "WHERE provider='fred' AND series_id = ? AND value IS NOT NULL "
            "ORDER BY date DESC LIMIT 1",
            (sid,),
        ).fetchone()
        if not row:
            out.append({"series_id": sid, "label": label, "value": None,
                        "date": None, "units": None})
            continue
        d, v, u, _f = row
        out.append({"series_id": sid, "label": label, "value": v, "date": d, "units": u})
    return out


def _gather_portfolio() -> tuple[list[dict], dict]:
    """Pull and value the user's portfolio. Returns ([], {}) on any failure
    so the briefing still works for users without a portfolio.yml."""
    try:
        import portfolio
        positions = portfolio.value_portfolio()
        if not positions:
            return ([], {})
        agg = portfolio.aggregate(positions)
        return (positions, agg)
    except Exception as e:
        logger.warning("Portfolio gather failed: %s", e)
        return ([], {})


def _top_news(conn, limit: int = 10) -> list[dict]:
    rows = conn.execute(
        "SELECT feed, published, title, link FROM news_items "
        "WHERE published IS NOT NULL "
        "ORDER BY published DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [{"feed": f, "published": p, "title": t, "link": l} for (f, p, t, l) in rows]


# ── Markdown rendering ─────────────────────────────────────────────────────

def _fmt_num(v: Optional[float], places: int = 2) -> str:
    return f"{v:,.{places}f}" if isinstance(v, (int, float)) else "n/a"


def _fmt_pct(p: Optional[float]) -> str:
    if not isinstance(p, (int, float)):
        return "n/a"
    sign = "+" if p >= 0 else ""
    return f"{sign}{p:.2f}%"


def _md_price_table(title: str, rows: list[dict]) -> str:
    lines = [f"### {title}", "", "| Ticker | Name | Close | Prior | Move | As of |",
             "|---|---|---:|---:|---:|---|"]
    for r in rows:
        lines.append(
            f"| {r['ticker']} | {r['label']} | {_fmt_num(r['close'])} | "
            f"{_fmt_num(r['prior'])} | {_fmt_pct(r['pct'])} | {r['date'] or 'n/a'} |"
        )
    return "\n".join(lines) + "\n"


def _md_macro_table(rows: list[dict]) -> str:
    lines = ["### Latest macro readings (FRED)", "",
             "| Series | Description | Value | Units | As of |",
             "|---|---|---:|---|---|"]
    for r in rows:
        v = _fmt_num(r["value"], 2)
        lines.append(
            f"| {r['series_id']} | {r['label']} | {v} | "
            f"{r['units'] or ''} | {r['date'] or 'n/a'} |"
        )
    return "\n".join(lines) + "\n"


def _md_portfolio_section(positions: list[dict], agg: dict) -> str:
    if not positions or not agg:
        return ""

    nav   = agg.get("total_value_usd") or 0
    tv    = agg.get("tracked_value_usd") or 0
    tc    = agg.get("tracked_cost_usd") or 0
    tpnl  = agg.get("tracked_pnl_usd")
    tpct  = agg.get("tracked_pnl_pct")
    tcnt  = agg.get("tracked_count") or 0
    ucnt  = agg.get("untracked_count") or 0

    lines = ["### Portfolio", ""]
    lines.append(f"- **Total NAV (USD):** ${nav:,.2f}")
    if tcnt and tpnl is not None:
        sign = "+" if tpnl >= 0 else ""
        lines.append(
            f"- **Tracked positions ({tcnt}):** ${tv:,.2f} value vs ${tc:,.2f} cost "
            f"-> {sign}${tpnl:,.2f} ({sign}{tpct:.2f}%)"
        )
    if ucnt:
        lines.append(f"- **Untracked positions ({ucnt}):** value rolled into NAV but P&L unknown (no cost basis recorded)")
    lines.append("")

    # Allocation by category
    lines.append("**Allocation by category:**")
    lines.append("")
    lines.append("| Category | Value USD | % of NAV |")
    lines.append("|---|---:|---:|")
    by_cat = agg.get("by_category") or {}
    for cat, v in sorted(by_cat.items(), key=lambda x: -x[1]):
        pct = (v / nav * 100) if nav else 0
        lines.append(f"| {cat} | ${v:,.2f} | {pct:.1f}% |")
    lines.append("")

    # Top positions by USD value
    lines.append("**Top positions:**")
    lines.append("")
    lines.append("| Ticker | Name | CCY | Value USD | % of NAV |")
    lines.append("|---|---|---|---:|---:|")
    valued = [p for p in positions if p.get("value_usd") is not None]
    for p in sorted(valued, key=lambda x: -(x["value_usd"] or 0))[:10]:
        v = p["value_usd"] or 0
        pct = (v / nav * 100) if nav else 0
        name = (p.get("name") or "")[:32]
        lines.append(
            f"| {p['ticker']} | {name} | {p.get('currency','')} | ${v:,.2f} | {pct:.1f}% |"
        )
    return "\n".join(lines) + "\n"


def _md_news(rows: list[dict]) -> str:
    lines = ["### Top headlines", ""]
    for i, r in enumerate(rows, 1):
        ts = (r["published"] or "")[:16].replace("T", " ")
        title = (r["title"] or "(no title)").strip()
        link = r["link"] or ""
        lines.append(f"{i}. **[{r['feed']}]** {title} _( {ts} )_  \n   {link}")
    return "\n".join(lines) + "\n"


_MODE_TITLES = {
    MODE_STANDARD:      "Daily Market Briefing",
    MODE_WEEKEND_RECAP: "Weekend Briefing",
    MODE_WEEKLY_RECAP:  "Weekly Recap",
}

_MODE_SUBTITLES = {
    MODE_STANDARD:      "_Auto-generated objective summary of last 2 days of data._",
    MODE_WEEKEND_RECAP: "_Weekend wrap-up — news only, markets were closed._",
    MODE_WEEKLY_RECAP:  "_Friday close + full-week price moves and headlines._",
}


def build_data_section(briefing_date: str, data: dict) -> str:
    mode = data.get("mode", MODE_STANDARD)
    title = _MODE_TITLES.get(mode, "Briefing")
    parts = [f"# {title} — {briefing_date}", "", _MODE_SUBTITLES.get(mode, ""), ""]

    if mode == MODE_WEEKEND_RECAP:
        # No price tables. Macro readings still useful as context.
        parts.append(_md_macro_table(data["macro"]))
    else:
        section_label = "Major indices (5-day)" if mode == MODE_WEEKLY_RECAP else "Major indices"
        parts.append(_md_price_table(section_label, data["indices"]))
        cm_label = "Commodities (5-day)" if mode == MODE_WEEKLY_RECAP else "Commodities"
        parts.append(_md_price_table(cm_label, data["commodities"]))
        fx_label = "Currencies (5-day)" if mode == MODE_WEEKLY_RECAP else "Currencies"
        parts.append(_md_price_table(fx_label, data["fx"]))
        bd_label = "Bonds (5-day)" if mode == MODE_WEEKLY_RECAP else "Bonds (yields & ETFs)"
        parts.append(_md_price_table(bd_label, data["bonds"]))
        parts.append(_md_macro_table(data["macro"]))

    portfolio_md = _md_portfolio_section(data.get("portfolio_positions") or [],
                                          data.get("portfolio_agg") or {})
    if portfolio_md:
        parts.append(portfolio_md)
    parts.append(_md_news(data["news"]))
    return "\n".join(parts)


# ── LLM synthesis ──────────────────────────────────────────────────────────

SYSTEM_PROMPT = (
    "You are a precise, factual financial-markets analyst writing the morning "
    "briefing for a private investor. Be concise, specific, and never speculate "
    "beyond the data given. No hedging filler. No portfolio advice or "
    "recommendations. You may connect market moves to the investor's recorded "
    "exposure when a clear link exists, but only descriptively."
)

_BASE_RULES = """\
Strict rules:
- No bullet points, no headings inside the synthesis. Plain prose only.
- Do not repeat specific prices, percentages, yields, NAVs, or numerical values
  from the tables. The reader can see those directly. Refer to moves
  qualitatively instead ("equities rallied modestly", "energy weakened",
  "yields edged lower").
- No portfolio advice or recommendations. No "you should consider..." phrasing.
- No filler phrases like "in conclusion" or "overall, today's data suggests".
"""


USER_TEMPLATE_STANDARD = """\
You are given structured market data from the last 2 trading days, the top
news headlines, and (if present) a Portfolio section showing the investor's
actual holdings, allocation, and top positions. The data tables below are the
source of truth and will be shown to the reader directly underneath your
synthesis — your job is interpretation, not repetition.

Write a narrative synthesis of 3-4 short paragraphs interpreting yesterday's
close. Address:

- What is the overall market tone (risk-on, risk-off, mixed, defensive)?
- What is notable or unusual compared to recent days?
- If a Portfolio section is present, briefly note how the day's moves connected
  to the investor's recorded exposure — descriptively only, e.g.
  "the Nasdaq rally directly benefited the US tech ETF allocation" or
  "EUR strength weighed on the European-listed positions". One short mention,
  not a paragraph.
- Any macro or news themes worth noting? What should be watched today?

{rules}
- Keep it tight — 3 to 4 paragraphs total, each 2-4 sentences.

Here is the data:

{data_block}
"""


USER_TEMPLATE_WEEKEND = """\
You are given a list of weekend news headlines, the latest macro readings,
and (if present) a snapshot of the investor's portfolio. Markets were closed
over the weekend, so there are no price tables to interpret.

Write a narrative synthesis of 3-4 short paragraphs to set up the week. Address:

- What happened over the weekend that markets will react to (geopolitics,
  policy announcements, weekend news, weekend crypto moves implied in
  headlines, etc.)?
- What key data releases, central-bank meetings, or scheduled events are on
  this week's calendar that the headlines hint at?
- The overall macro context heading into the week — what's the mood?
- If a Portfolio section is present, briefly note any obvious read-through
  to recorded exposure (qualitatively, no advice).

{rules}
- Keep it tight — 3 to 4 paragraphs total, each 2-4 sentences.

Here is the data:

{data_block}
"""


USER_TEMPLATE_WEEKLY = """\
You are given Friday's close data with 5-day price moves, the latest macro
readings, the full week of top news headlines, and (if present) a snapshot
of the investor's portfolio. The price tables compare today's close to the
close 5 trading days ago, so percentages reflect the week's change.

Write a narrative synthesis of 4 short paragraphs as a weekly recap. Address:

- Friday's close summary — what stood out at the end of the week?
- What defined this week — the dominant theme(s) across asset classes?
- Key macro themes and news threads that ran through the week.
- What to watch next week, drawing on calendar items implied in the headlines.

{rules}
- Keep it tight — 4 short paragraphs, each 2-4 sentences.
- This is a recap, so it can be slightly more reflective than the daily mode,
  but still no advice or recommendations.

Here is the data:

{data_block}
"""


def _user_template_for(mode: str) -> str:
    if mode == MODE_WEEKEND_RECAP:
        return USER_TEMPLATE_WEEKEND
    if mode == MODE_WEEKLY_RECAP:
        return USER_TEMPLATE_WEEKLY
    return USER_TEMPLATE_STANDARD


def _check_api_key() -> bool:
    key = getattr(cfg, "ANTHROPIC_API_KEY", None)
    if not key:
        logger.warning("ANTHROPIC_API_KEY not set in .env — skipping LLM synthesis")
        return False
    logger.info("ANTHROPIC_API_KEY loaded (length=%d, prefix=%s...)", len(key), key[:12])
    return True


def ping_claude(debug: bool = False) -> bool:
    """Tiny test call to verify auth + network + SDK without burning credits."""
    if not _check_api_key():
        return False
    try:
        from anthropic import Anthropic
        client = Anthropic(api_key=cfg.ANTHROPIC_API_KEY)
        logger.info("Sending ping to model=%s ...", CLAUDE_MODEL)
        resp = client.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=20,
            messages=[{"role": "user", "content": "Reply with the single word OK."}],
        )
        text = ""
        for block in resp.content:
            if getattr(block, "type", None) == "text":
                text += block.text
        logger.info("Ping response: %r", text.strip()[:100])
        print(f"[briefing] LLM ping OK: {text.strip()[:100]}")
        return True
    except Exception as e:
        logger.error("Ping failed: %s", e)
        logger.error("Traceback:\n%s", traceback.format_exc())
        print(f"[briefing] LLM ping FAILED: {e}", file=sys.stderr)
        if debug:
            raise
        return False


def call_claude(data_md: str, mode: str = MODE_STANDARD, debug: bool = False) -> Optional[str]:
    """Send the data section to Claude Haiku, return synthesized markdown.

    On any failure, logs the full traceback to logs/briefing.log AND prints to
    stderr so the failure is impossible to miss. Returns None so caller can
    fall back to raw-data-only output.
    """
    if not _check_api_key():
        return None
    try:
        from anthropic import Anthropic
        client = Anthropic(api_key=cfg.ANTHROPIC_API_KEY)
        template = _user_template_for(mode)
        prompt = template.format(rules=_BASE_RULES.strip(), data_block=data_md)
        logger.info("Calling model=%s, prompt length=%d chars", CLAUDE_MODEL, len(prompt))

        resp = client.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=1500,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": prompt}],
        )

        # Diagnostic logging on the response shape.
        blocks = list(resp.content) if resp and resp.content else []
        logger.info("Response: %d content block(s), stop_reason=%s, "
                    "input_tokens=%s, output_tokens=%s",
                    len(blocks),
                    getattr(resp, "stop_reason", "?"),
                    getattr(getattr(resp, "usage", None), "input_tokens", "?"),
                    getattr(getattr(resp, "usage", None), "output_tokens", "?"))
        for i, block in enumerate(blocks):
            btype = getattr(block, "type", "?")
            preview = (getattr(block, "text", "") or "")[:80].replace("\n", " ")
            logger.debug("  block[%d] type=%s preview=%r", i, btype, preview)

        out_parts = []
        for block in blocks:
            if getattr(block, "type", None) == "text":
                out_parts.append(block.text)

        result = "\n".join(out_parts).strip()
        if not result:
            logger.warning("Claude returned no text content (blocks=%d, stop_reason=%s)",
                           len(blocks), getattr(resp, "stop_reason", "?"))
            return None
        return result
    except Exception as e:
        logger.error("Claude API call failed: %s", e)
        logger.error("Traceback:\n%s", traceback.format_exc())
        print(f"[briefing] Claude API call FAILED: {e}", file=sys.stderr)
        print(f"[briefing] See logs/briefing.log for full traceback", file=sys.stderr)
        if debug:
            raise
        return None


# ── Auto-fetch ─────────────────────────────────────────────────────────────

CANARY_TICKER = "^GSPC"  # S&P 500 — most reliable proxy for "did today's data land?"


def _expected_latest_business_day() -> date:
    """Return the most-recent business day expected to have data.

    Heuristic: if today is a weekday and we're past 22:00 UTC (after US close
    settlement), we expect today's bar; otherwise we expect the previous
    business day. Weekends always step back to Friday.
    """
    now = datetime.now(timezone.utc)
    today = now.date()
    # Weekend: walk back to Friday
    while today.weekday() > 4:  # 5=Sat, 6=Sun
        today -= timedelta(days=1)
    # Weekday but before 22:00 UTC -> use previous business day (today's bar not in yet)
    if now.weekday() <= 4 and now.hour < 22:
        today -= timedelta(days=1)
        while today.weekday() > 4:
            today -= timedelta(days=1)
    return today


def _data_is_stale(conn) -> tuple[bool, Optional[str]]:
    """Return (is_stale, latest_date_str). Stale = canary ticker missing today's bar."""
    row = conn.execute(
        "SELECT MAX(date) FROM price_unified WHERE ticker = ?",
        (CANARY_TICKER,),
    ).fetchone()
    latest_str = row[0] if row else None
    if not latest_str:
        return (True, None)
    try:
        latest_d = datetime.strptime(latest_str, "%Y-%m-%d").date()
    except ValueError:
        return (True, latest_str)
    expected = _expected_latest_business_day()
    return (latest_d < expected, latest_str)


# ── Email delivery ─────────────────────────────────────────────────────────

# Minimal inline-styled CSS so Gmail renders tables nicely without external
# stylesheets (Gmail strips <style> in <head> sometimes; inline is safest).
_EMAIL_CSS = """\
body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
       max-width: 720px; margin: 0 auto; padding: 24px; color: #1a1a1a;
       line-height: 1.55; font-size: 14px; }
h1 { font-size: 22px; border-bottom: 2px solid #444; padding-bottom: 6px; }
h2 { font-size: 18px; margin-top: 28px; }
h3 { font-size: 15px; margin-top: 22px; color: #333; }
p { margin: 12px 0; }
table { border-collapse: collapse; margin: 8px 0 18px 0; font-size: 13px; }
th, td { border: 1px solid #ddd; padding: 5px 9px; text-align: left; }
th { background: #f4f4f4; }
td:nth-child(n+3) { text-align: right; }
hr { border: 0; border-top: 1px solid #ccc; margin: 28px 0; }
em { color: #666; }
a { color: #1a5fb4; text-decoration: none; }
"""


def _md_to_html(md_content: str, subject: str) -> str:
    try:
        import markdown as md_lib
        body = md_lib.markdown(md_content, extensions=["tables", "fenced_code"])
    except Exception as e:
        logger.warning("markdown lib failed (%s) — falling back to <pre>", e)
        body = "<pre>" + md_content.replace("&", "&amp;").replace("<", "&lt;") + "</pre>"
    return (
        "<!doctype html><html><head>"
        f"<meta charset='utf-8'><title>{subject}</title>"
        f"<style>{_EMAIL_CSS}</style>"
        "</head><body>" + body + "</body></html>"
    )


def send_email(subject: str, md_content: str) -> bool:
    """Send the briefing as a multipart email (plain + HTML). True on success."""
    sender   = getattr(cfg, "GMAIL_SENDER", None)
    password = getattr(cfg, "GMAIL_APP_PASSWORD", None)
    receiver = getattr(cfg, "GMAIL_RECEIVER", None)
    if not (sender and password and receiver):
        logger.warning("Gmail credentials missing in .env (need GMAIL_SENDER, "
                       "GMAIL_APP_PASSWORD, GMAIL_RECEIVER) — skipping email")
        print("[briefing] Email skipped: Gmail credentials missing in .env",
              file=sys.stderr)
        return False

    try:
        import smtplib
        from email.mime.multipart import MIMEMultipart
        from email.mime.text import MIMEText
    except ImportError as e:
        logger.error("smtplib import failed: %s", e)
        return False

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"]    = sender
    msg["To"]      = receiver
    msg.attach(MIMEText(md_content, "plain", "utf-8"))
    msg.attach(MIMEText(_md_to_html(md_content, subject), "html", "utf-8"))

    try:
        logger.info("Connecting to smtp.gmail.com:587 ...")
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=30) as server:
            server.starttls()
            server.login(sender, password)
            server.send_message(msg)
        logger.info("Email sent to %s (subject=%r)", receiver, subject)
        print(f"[briefing] Email sent to {receiver}")
        return True
    except Exception as e:
        logger.error("Email send failed: %s", e)
        logger.error("Traceback:\n%s", traceback.format_exc())
        print(f"[briefing] Email send FAILED: {e}", file=sys.stderr)
        print(f"[briefing] See logs/briefing.log for full traceback", file=sys.stderr)
        return False


def _run_daily_fetch() -> int:
    """Shell out to scripts/fetch.py --group daily. Returns exit code."""
    cmd = [sys.executable, "scripts/fetch.py", "--group", "daily"]
    logger.info("Auto-fetch: running %s", " ".join(cmd))
    try:
        result = subprocess.run(cmd, cwd=str(cfg.PROJECT_DIR), check=False)
        logger.info("Auto-fetch finished with exit code %d", result.returncode)
        return result.returncode
    except Exception as e:
        logger.error("Auto-fetch failed to spawn: %s", e)
        return 1


# ── Orchestration ──────────────────────────────────────────────────────────

def gather_data(conn, mode: str = MODE_STANDARD) -> dict:
    pos, agg = _gather_portfolio()
    base = {
        "mode":                mode,
        "macro":               _macro_latest(conn),
        "portfolio_positions": pos,
        "portfolio_agg":       agg,
    }

    if mode == MODE_WEEKEND_RECAP:
        # No price tables; weekend news (last 3 days = Fri evening through Mon AM)
        base["news"] = _news_since(conn, days_back=3, limit=20)
        return base

    if mode == MODE_WEEKLY_RECAP:
        # 5-day moves + full week of news
        base["indices"]     = _ticker_block_5d(conn, INDICES)
        base["commodities"] = _ticker_block_5d(conn, COMMODITIES)
        base["fx"]          = _ticker_block_5d(conn, FX)
        base["bonds"]       = _ticker_block_5d(conn, BONDS)
        base["news"]        = _news_since(conn, days_back=7, limit=25)
        return base

    # Standard (Tue-Fri): last-2-day moves + 10 most recent headlines
    base["indices"]     = _ticker_block(conn, INDICES)
    base["commodities"] = _ticker_block(conn, COMMODITIES)
    base["fx"]          = _ticker_block(conn, FX)
    base["bonds"]       = _ticker_block(conn, BONDS)
    base["news"]        = _top_news(conn, limit=10)
    return base


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Generate day-aware market briefing")
    p.add_argument("--print",       action="store_true", help="Also print briefing to stdout")
    p.add_argument("--email",       action="store_true", help="Send briefing via Gmail SMTP")
    p.add_argument("--no-llm",      action="store_true", help="Skip LLM synthesis, save raw data only")
    p.add_argument("--no-fetch",    action="store_true", help="Skip auto-fetch even if data is stale")
    p.add_argument("--no-snapshot", action="store_true", help="Skip auto-saving today's portfolio snapshot")
    p.add_argument("--force",       action="store_true", help="Force run on Sunday (otherwise skipped)")
    p.add_argument("--mode",        choices=["standard", "weekend_recap", "weekly_recap"],
                                    help="Override automatic mode selection (debug only)")
    p.add_argument("--debug",       action="store_true", help="Verbose logging + re-raise API exceptions")
    p.add_argument("--test-llm",    action="store_true", help="Tiny LLM ping to verify auth/network, then exit")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    setup_logging(debug=args.debug)

    if args.test_llm:
        ok = ping_claude(debug=args.debug)
        return 0 if ok else 1

    today = datetime.now().date()
    auto_mode = _select_mode(today)
    mode = args.mode or auto_mode
    briefing_date = today.strftime("%Y-%m-%d")

    if mode == MODE_SKIP and not args.force:
        msg = f"[briefing] Sunday — no briefing generated (use --force to override)"
        logger.info(msg.replace("[briefing] ", ""))
        print(msg)
        return 0

    logger.info("Briefing mode: %s (today=%s, weekday=%d)",
                mode, briefing_date, today.weekday())

    out_dir: Path = cfg.REPORTS_DIR / "briefings"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{briefing_date}.md"

    # ── Auto-fetch step ────────────────────────────────────────
    try:
        conn = _conn()
        stale, latest = _data_is_stale(conn)
        conn.close()
    except Exception as e:
        logger.error("Could not open SQLite at %s: %s", cfg.DB_PATH, e)
        print(f"[briefing] Could not open SQLite at {cfg.DB_PATH}: {e}", file=sys.stderr)
        return 2

    if stale and not args.no_fetch:
        print(f"[briefing] data is stale (latest {CANARY_TICKER}={latest}), "
              f"running scripts/fetch.py --group daily ...")
        _run_daily_fetch()
    elif stale and args.no_fetch:
        logger.warning("Data is stale (latest %s=%s) but --no-fetch was passed", CANARY_TICKER, latest)
        print(f"[briefing] data is stale (latest {CANARY_TICKER}={latest}) — "
              f"--no-fetch was set, proceeding with stale data", file=sys.stderr)

    # ── Gather + synthesize ───────────────────────────────────
    try:
        conn = _conn()
    except Exception as e:
        logger.error("Could not re-open SQLite at %s: %s", cfg.DB_PATH, e)
        print(f"[briefing] Could not open SQLite at {cfg.DB_PATH}: {e}", file=sys.stderr)
        return 2

    try:
        data = gather_data(conn, mode=mode)
    finally:
        conn.close()

    data_md = build_data_section(briefing_date, data)
    title = _MODE_TITLES.get(mode, "Briefing")

    synthesis = None if args.no_llm else call_claude(data_md, mode=mode, debug=args.debug)

    if synthesis:
        full_md = (
            f"# {title} — {briefing_date}\n\n"
            f"_Synthesis by Claude Haiku ({CLAUDE_MODEL}). Underlying data appended below._\n\n"
            f"{synthesis}\n\n"
            f"---\n\n"
            f"## Raw data\n\n"
            f"{data_md}"
        )
    else:
        full_md = data_md + "\n\n_(LLM synthesis unavailable — raw data only.)_\n"

    try:
        out_path.write_text(full_md, encoding="utf-8")
    except Exception as e:
        logger.error("Could not write %s: %s", out_path, e)
        print(f"[briefing] Could not write {out_path}: {e}", file=sys.stderr)
        return 2

    logger.info("Saved briefing to %s (synthesis=%s)", out_path, "yes" if synthesis else "no")
    print(f"[briefing] Saved {out_path}")

    # ── Auto-snapshot portfolio_history ────────────────────────
    positions = data.get("portfolio_positions") or []
    if positions and not args.no_snapshot:
        try:
            import portfolio
            n = portfolio.save_snapshot(positions, briefing_date)
            logger.info("Saved %d portfolio positions to portfolio_history for %s", n, briefing_date)
            print(f"[briefing] Saved {n} portfolio positions to portfolio_history for {briefing_date}")
        except Exception as e:
            logger.error("Portfolio snapshot save failed: %s", e)
            print(f"[briefing] Portfolio snapshot save FAILED: {e}", file=sys.stderr)

    # ── Email delivery ────────────────────────────────────────
    if args.email:
        subject = _subject_for(mode, briefing_date)
        send_email(subject, full_md)  # Logs success/failure inside, never crashes

    if args.print:
        print()
        print(full_md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
