"""
Valuation data tools.

Wrappers around yfinance that the Coordinator and ValuationAnalyst use to
gather multiples, peer comparisons, and earnings history.

Design rules:
  - Return clean nested dicts (never DataFrames) so they serialise into
    agent context cleanly.
  - Cap field counts and string lengths so a single call stays under
    ~1.5K tokens of context.
  - Never crash. On any failure (network, ticker not found, missing field)
    return a dict with `{'error': '<reason>', 'partial': {...}}`.
  - Log every fetch via the shared research logger.

These functions can also be exposed to the Coordinator as Anthropic
tool_use definitions — see `tool_definitions()` at the bottom.
"""
from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta
from typing import Optional

logger = logging.getLogger("research.valuation")


# ── Helpers ───────────────────────────────────────────────────────────────

def _safe_get(info: dict, key: str, default=None):
    """yfinance .info returns weird types (NaN, 'None', missing). Normalise."""
    v = info.get(key, default) if info else default
    if v is None:
        return None
    if isinstance(v, float) and math.isnan(v):
        return None
    if isinstance(v, str) and v.strip().lower() in ("none", "n/a", "nan", ""):
        return None
    return v


def _round(v, ndigits: int = 4):
    """Round floats for compact context, pass through None."""
    if v is None or isinstance(v, str):
        return v
    try:
        return round(float(v), ndigits)
    except (TypeError, ValueError):
        return None


# ── 1. Multiples for a single ticker ──────────────────────────────────────

def get_valuation_multiples(ticker: str) -> dict:
    """Single-ticker valuation snapshot.

    Returns dict with: trailing/forward P/E, P/Sales, P/Book, EV/EBITDA,
    EV/Revenue, FCF yield, market cap, EV, net debt, margins, ROE,
    growth rates, dividend yield, beta. None for missing fields.
    """
    logger.info("get_valuation_multiples(%s)", ticker)
    try:
        import yfinance as yf
        t = yf.Ticker(ticker.upper())
        info = t.info or {}
    except Exception as e:
        logger.warning("yfinance fetch failed for %s: %s", ticker, e)
        return {"ticker": ticker.upper(), "error": str(e)}

    market_cap = _safe_get(info, "marketCap")
    enterprise_value = _safe_get(info, "enterpriseValue")
    total_debt = _safe_get(info, "totalDebt")
    cash = _safe_get(info, "totalCash")
    net_debt = (total_debt - cash) if (total_debt is not None and cash is not None) else None

    # FCF yield = trailing free cash flow / market cap
    fcf = _safe_get(info, "freeCashflow")
    fcf_yield = (fcf / market_cap) if (fcf and market_cap) else None

    out = {
        "ticker":       ticker.upper(),
        "company":      _safe_get(info, "longName") or _safe_get(info, "shortName"),
        "sector":       _safe_get(info, "sector"),
        "industry":     _safe_get(info, "industry"),
        "currency":     _safe_get(info, "currency"),
        "current_price": _safe_get(info, "currentPrice") or _safe_get(info, "regularMarketPrice"),

        "valuation": {
            "trailing_pe":   _round(_safe_get(info, "trailingPE"), 2),
            "forward_pe":    _round(_safe_get(info, "forwardPE"), 2),
            "peg_ratio":     _round(_safe_get(info, "pegRatio"), 2),
            "price_to_sales": _round(_safe_get(info, "priceToSalesTrailing12Months"), 2),
            "price_to_book": _round(_safe_get(info, "priceToBook"), 2),
            "ev_to_ebitda":  _round(_safe_get(info, "enterpriseToEbitda"), 2),
            "ev_to_revenue": _round(_safe_get(info, "enterpriseToRevenue"), 2),
            "fcf_yield":     _round(fcf_yield, 4),
            "dividend_yield": _round(_safe_get(info, "dividendYield"), 4),
        },

        "size": {
            "market_cap":       market_cap,
            "enterprise_value": enterprise_value,
            "shares_outstanding": _safe_get(info, "sharesOutstanding"),
            "total_debt":       total_debt,
            "cash":             cash,
            "net_debt":         net_debt,
        },

        "profitability": {
            "gross_margin":      _round(_safe_get(info, "grossMargins"), 4),
            "operating_margin":  _round(_safe_get(info, "operatingMargins"), 4),
            "profit_margin":     _round(_safe_get(info, "profitMargins"), 4),
            "ebitda_margin":     _round(_safe_get(info, "ebitdaMargins"), 4),
            "roe":               _round(_safe_get(info, "returnOnEquity"), 4),
            "roa":               _round(_safe_get(info, "returnOnAssets"), 4),
        },

        "growth": {
            "revenue_growth_yoy": _round(_safe_get(info, "revenueGrowth"), 4),
            "earnings_growth_yoy": _round(_safe_get(info, "earningsGrowth"), 4),
            "earnings_quarterly_growth": _round(_safe_get(info, "earningsQuarterlyGrowth"), 4),
            "revenue_quarterly_growth": _round(_safe_get(info, "revenueQuarterlyGrowth"), 4),
        },

        "risk": {
            "beta":              _round(_safe_get(info, "beta"), 2),
            "debt_to_equity":    _round(_safe_get(info, "debtToEquity"), 2),
            "current_ratio":     _round(_safe_get(info, "currentRatio"), 2),
        },

        "analyst": {
            "target_mean":       _safe_get(info, "targetMeanPrice"),
            "target_high":       _safe_get(info, "targetHighPrice"),
            "target_low":        _safe_get(info, "targetLowPrice"),
            "recommendation":    _safe_get(info, "recommendationKey"),
            "num_analysts":      _safe_get(info, "numberOfAnalystOpinions"),
        },
    }
    return out


# ── 2. Peer comparison ────────────────────────────────────────────────────

def _summary_stats(values: list[Optional[float]]) -> dict:
    """min / 25th / median / 75th / max for a list of optional floats."""
    clean = sorted(v for v in values if v is not None)
    if not clean:
        return {"n": 0, "min": None, "p25": None, "median": None, "p75": None, "max": None}
    n = len(clean)
    def _q(p):
        # nearest-rank percentile, fine for our small peer sets
        idx = max(0, min(n - 1, int(p * (n - 1))))
        return _round(clean[idx])
    return {
        "n": n,
        "min": _round(clean[0]),
        "p25": _q(0.25),
        "median": _q(0.50),
        "p75": _q(0.75),
        "max": _round(clean[-1]),
    }


def get_peer_multiples(ticker: str, peers: list[str]) -> dict:
    """Pull the same multiples for ticker + peers and produce a comparison table.

    Returns:
      {
        ticker, peers_used,
        rows: [{ticker, pe, ev_ebitda, ps, pb, fcf_yield, rev_growth}, ...],
        stats: {pe: {min, p25, median, p75, max, n}, ev_ebitda: {...}, ...},
        premium_discount: {pe: %, ev_ebitda: %, ...}  # ticker vs peer median
      }
    """
    logger.info("get_peer_multiples(%s, peers=%s)", ticker, peers)

    all_tickers = [ticker.upper()] + [p.upper() for p in peers if p.upper() != ticker.upper()]
    rows = []
    for t in all_tickers:
        m = get_valuation_multiples(t)
        if "error" in m:
            rows.append({"ticker": t, "error": m["error"]})
            continue
        v = m.get("valuation") or {}
        g = m.get("growth") or {}
        rows.append({
            "ticker":       t,
            "company":      m.get("company"),
            "pe":           v.get("trailing_pe"),
            "forward_pe":   v.get("forward_pe"),
            "ev_ebitda":    v.get("ev_to_ebitda"),
            "ps":           v.get("price_to_sales"),
            "pb":           v.get("price_to_book"),
            "fcf_yield":    v.get("fcf_yield"),
            "rev_growth":   g.get("revenue_growth_yoy"),
        })

    # Compute stats over PEERS only (exclude main ticker so we can compute its premium/discount)
    peer_rows = [r for r in rows if r["ticker"] != ticker.upper() and "error" not in r]
    stats = {}
    for metric in ("pe", "forward_pe", "ev_ebitda", "ps", "pb", "fcf_yield", "rev_growth"):
        stats[metric] = _summary_stats([r.get(metric) for r in peer_rows])

    # Premium / discount: subject vs peer median
    main = next((r for r in rows if r["ticker"] == ticker.upper()), None) or {}
    premium = {}
    for metric, s in stats.items():
        med = s.get("median")
        subj = main.get(metric)
        if med is None or subj is None or med == 0:
            premium[metric] = None
        else:
            premium[metric] = _round((subj - med) / med, 4)

    return {
        "ticker": ticker.upper(),
        "peers_used": [r["ticker"] for r in rows if r["ticker"] != ticker.upper()],
        "rows": rows,
        "stats_peers_only": stats,
        "premium_discount_vs_peer_median": premium,
    }


# ── 3. Earnings history ───────────────────────────────────────────────────

def get_earnings_history(ticker: str, quarters: int = 8) -> dict:
    """Last N quarters of earnings vs estimates, plus next-day stock reaction.

    yfinance's earnings_dates is the cleanest source. We slice to past
    `quarters` reported rows, compute surprise %, and look up the next
    trading-day close in price_unified for the reaction.
    """
    logger.info("get_earnings_history(%s, quarters=%d)", ticker, quarters)
    try:
        import yfinance as yf
        t = yf.Ticker(ticker.upper())
        ed = t.earnings_dates  # DataFrame
    except Exception as e:
        logger.warning("earnings_dates fetch failed for %s: %s", ticker, e)
        return {"ticker": ticker.upper(), "error": str(e), "history": []}

    if ed is None or ed.empty:
        return {"ticker": ticker.upper(), "history": []}

    # Reported rows = where EPS Estimate AND Reported EPS both exist
    reported = ed.dropna(subset=["EPS Estimate", "Reported EPS"]).head(quarters)
    rows = []
    for ts, r in reported.iterrows():
        est = r.get("EPS Estimate")
        act = r.get("Reported EPS")
        surprise_pct = ((act - est) / abs(est)) if (est and not math.isnan(est) and est != 0) else None
        # Stock reaction: next session close vs previous session close
        reaction = _next_day_reaction(ticker.upper(), ts.date())
        rows.append({
            "date":            ts.date().isoformat() if hasattr(ts, "date") else str(ts)[:10],
            "eps_estimate":    _round(est, 3) if est is not None else None,
            "eps_actual":      _round(act, 3) if act is not None else None,
            "surprise_pct":    _round(surprise_pct, 4) if surprise_pct is not None else None,
            "next_day_return": _round(reaction, 4) if reaction is not None else None,
        })

    return {"ticker": ticker.upper(), "history": rows}


def _next_day_reaction(ticker: str, earnings_date) -> Optional[float]:
    """Return the day-after close-to-close return around an earnings event.

    Looks up the closest two trading days in `price_unified` (which lives in
    the shared SQLite DB) and computes the % change.
    """
    try:
        import config as cfg
        import sqlite3
        with sqlite3.connect(str(cfg.DB_PATH)) as conn:
            # The session BEFORE the earnings date
            before = conn.execute(
                "SELECT close FROM price_unified WHERE ticker=? AND date<=? "
                "AND close IS NOT NULL ORDER BY date DESC LIMIT 1",
                (ticker, earnings_date.isoformat())
            ).fetchone()
            # The session AFTER
            after_date = (earnings_date + timedelta(days=1)).isoformat()
            after = conn.execute(
                "SELECT close FROM price_unified WHERE ticker=? AND date>? "
                "AND close IS NOT NULL ORDER BY date ASC LIMIT 1",
                (ticker, earnings_date.isoformat())
            ).fetchone()
        if not (before and after and before[0] and after[0]):
            return None
        return (float(after[0]) - float(before[0])) / float(before[0])
    except Exception as e:
        logger.debug("next-day reaction lookup failed for %s @ %s: %s", ticker, earnings_date, e)
        return None


# ── 4. DCF inputs (light — Coordinator can compute full DCF if needed) ────

def get_dcf_inputs(ticker: str, years: int = 5) -> dict:
    """Pull the inputs needed for a quick DCF: historical FCF, growth, debt, beta.

    Doesn't compute the DCF itself; provides the raw numbers so the
    ValuationAnalyst (or a future calc_tools.dcf) can do the math.
    """
    logger.info("get_dcf_inputs(%s)", ticker)
    try:
        import yfinance as yf
        t = yf.Ticker(ticker.upper())
        info = t.info or {}
        cashflow = t.cashflow  # DataFrame
    except Exception as e:
        logger.warning("dcf inputs fetch failed for %s: %s", ticker, e)
        return {"ticker": ticker.upper(), "error": str(e)}

    # Historical FCF from cashflow statement
    fcf_history = []
    try:
        if cashflow is not None and not cashflow.empty:
            if "Free Cash Flow" in cashflow.index:
                series = cashflow.loc["Free Cash Flow"].head(years)
                fcf_history = [{"period": str(d.date()), "fcf": _round(float(v), 0)}
                               for d, v in series.items() if v is not None]
    except Exception as e:
        logger.debug("FCF history extraction failed: %s", e)

    return {
        "ticker":           ticker.upper(),
        "fcf_history":      fcf_history,
        "current_fcf":      _safe_get(info, "freeCashflow"),
        "shares_out":       _safe_get(info, "sharesOutstanding"),
        "net_debt":         (_safe_get(info, "totalDebt") or 0) - (_safe_get(info, "totalCash") or 0),
        "beta":             _round(_safe_get(info, "beta"), 2),
        "revenue_growth":   _round(_safe_get(info, "revenueGrowth"), 4),
        "earnings_growth":  _round(_safe_get(info, "earningsGrowth"), 4),
        "current_price":    _safe_get(info, "currentPrice") or _safe_get(info, "regularMarketPrice"),
        "currency":         _safe_get(info, "currency"),
        # Macro discount rate inputs come from FRED (10y, equity risk premium)
        # — Coordinator pulls those separately via query_tools.get_macro_series.
    }


# ── 5. Tool definitions for Anthropic tool_use ────────────────────────────

def tool_definitions() -> list[dict]:
    """Return Anthropic tool_use definitions for the Coordinator to call these.

    Used by `src/agents/coordinator.py` when registering tools.
    """
    return [
        {
            "name": "get_valuation_multiples",
            "description": ("Get current valuation multiples (P/E, EV/EBITDA, FCF yield, "
                            "P/Sales, P/Book, dividend yield) plus margins, growth rates, "
                            "and analyst targets for a single ticker. Source: yfinance."),
            "input_schema": {
                "type": "object",
                "properties": {
                    "ticker": {"type": "string",
                               "description": "Stock ticker, e.g. 'AAPL'."}
                },
                "required": ["ticker"],
            },
        },
        {
            "name": "get_peer_multiples",
            "description": ("Compare a ticker's multiples against a peer list. Returns "
                            "per-ticker rows, peer-only summary statistics (median, "
                            "quartiles), and the subject's premium/discount vs peer median."),
            "input_schema": {
                "type": "object",
                "properties": {
                    "ticker": {"type": "string"},
                    "peers":  {"type": "array", "items": {"type": "string"},
                               "description": "List of peer tickers (3-8 recommended).",
                               "minItems": 1, "maxItems": 12},
                },
                "required": ["ticker", "peers"],
            },
        },
        {
            "name": "get_earnings_history",
            "description": ("Get the last N quarters of earnings (EPS estimate, actual, "
                            "surprise %) plus next-day stock reaction. Source: yfinance "
                            "for estimates/actuals; local SQLite for reactions."),
            "input_schema": {
                "type": "object",
                "properties": {
                    "ticker":   {"type": "string"},
                    "quarters": {"type": "integer", "minimum": 1, "maximum": 20, "default": 8},
                },
                "required": ["ticker"],
            },
        },
        {
            "name": "get_dcf_inputs",
            "description": ("Get the raw inputs needed for a DCF: historical free cash "
                            "flow, current FCF, shares outstanding, net debt, beta, "
                            "growth rates. Does not compute the DCF itself."),
            "input_schema": {
                "type": "object",
                "properties": {
                    "ticker": {"type": "string"},
                    "years":  {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
                },
                "required": ["ticker"],
            },
        },
    ]


# Tool name → callable, for the Coordinator's dispatcher.
TOOL_HANDLERS = {
    "get_valuation_multiples": get_valuation_multiples,
    "get_peer_multiples":      get_peer_multiples,
    "get_earnings_history":    get_earnings_history,
    "get_dcf_inputs":          get_dcf_inputs,
}
