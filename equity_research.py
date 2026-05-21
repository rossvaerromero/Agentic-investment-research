"""
equity_research.py — main CLI for the agentic research pipeline.

Pipeline:
  Coordinator (Opus, ReAct over tools)
    -> dispatches specialist analysts (Sonnet) as needed
    -> finalizes for Senior
  Senior Analyst (Opus) synthesises the package into a markdown report
  PDF generator renders the report to
  reports/research/{cfg.FIRM.short_name}_{TICKER}_{DATE}.pdf

Usage:
  python equity_research.py AAPL
  python equity_research.py "what does the yield curve signal for 2026?"
  python equity_research.py AAPL --dry-run         # no LLM cost, exercise pipeline
  python equity_research.py AAPL --no-pdf          # markdown only
  python equity_research.py AAPL --no-snapshot     # skip portfolio snapshot
  python equity_research.py --interactive          # prompt for the question
  python equity_research.py AAPL --depth quick     # bias coordinator toward speed
"""
from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

# Windows console safety
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, OSError):
    pass

import config as cfg
from src.agents.base_agent import BaseAgent
from src.agents.coordinator import Coordinator
from src.agents.senior_analyst import SeniorAnalyst
from src.pdf.report_generator import render_report
from src.tools.schemas import SeniorAnalystOutput, Citation


# ── Helpers ────────────────────────────────────────────────────────────────

DIVIDER = "═" * 72
RULE    = "─" * 72


def _looks_like_ticker(arg: str) -> bool:
    """True if arg looks like a single ticker (e.g. AAPL, BRK.B, ^GSPC, BTC-USD)."""
    if not arg or " " in arg.strip():
        return False
    return bool(re.fullmatch(r"\^?[A-Z0-9][A-Z0-9._=\-^]{0,12}", arg.strip().upper()))


def _question_from_arg(arg: str, depth: str) -> str:
    """Build a research question from a CLI arg (ticker or free text)."""
    arg = arg.strip()
    if _looks_like_ticker(arg):
        ticker = arg.upper()
        if depth == "quick":
            return f"Quick valuation snapshot for {ticker}. Is it overvalued, fairly valued, or undervalued today?"
        if depth == "full":
            return (f"Comprehensive equity research note on {ticker}. Cover business quality, "
                    f"valuation with peer comparison and DCF, macro backdrop, sentiment and "
                    f"catalysts, risks, and a rating with price target range.")
        # standard
        return (f"Equity research on {ticker}. Assess valuation, business quality, key risks, "
                f"and produce a rating with price target range.")
    return arg


def _filename_stem(ticker_or_topic: str) -> str:
    """Slug for filenames."""
    if _looks_like_ticker(ticker_or_topic):
        return ticker_or_topic.strip().upper().replace("/", "_").replace("=", "")
    # Free-form question → first 5 alphanumeric words
    words = re.findall(r"[A-Za-z0-9]+", ticker_or_topic.lower())
    return "_".join(words[:5]) or "research"


def _banner(question: str, depth: str) -> None:
    print()
    print(DIVIDER)
    print(f"  {cfg.FIRM.name} — Equity Research")
    print(f"  {getattr(cfg.FIRM, 'tagline', '')}")
    print(DIVIDER)
    print()
    print(f"  Question:       {question[:200]}")
    print(f"  Depth:          {depth}")
    print(f"  Coordinator:    {cfg.FIRM.models.coordinator}")
    print(f"  Specialists:    {cfg.FIRM.models.agents}  ({len(cfg.FIRM.specialists)} available)")
    print(f"  Senior:         {cfg.FIRM.models.senior}")
    print(f"  Cost cap:       ${cfg.FIRM.research.max_cost_per_run:.2f}")
    print()
    print(RULE)
    print()


def _print_cost_summary() -> None:
    print()
    print(RULE)
    print(BaseAgent.cost_summary())
    print(RULE)


# ── Dry-run stub ──────────────────────────────────────────────────────────

def _stub_senior_output(arg: str, question: str) -> SeniorAnalystOutput:
    """Build a canned SeniorAnalystOutput for --dry-run mode (no LLM cost).

    Exercises the file save + PDF render without invoking any agent.
    """
    ticker = arg.upper() if _looks_like_ticker(arg) else "n/a"
    body = f"""## 1. Executive Summary

**This is a dry-run output.** No LLM calls were made. The pipeline wiring,
file save, and PDF render were exercised against this canned content so
the operator can verify infrastructure without spending money.

Question received: _{question}_

## 2. Investment Thesis

In a real run, this section would contain 3–5 thesis pillars derived from
the FundamentalsAnalyst, ValuationAnalyst, and KnowledgeAnalyst outputs,
reconciled by the Senior Analyst.

## 3. Valuation

| Method | Low | High |
|---|---|---|
| DCF base case | $100 | $150 |
| Trading comps | $110 | $145 |
| FCF yield model | $95  | $130 |

Football field midpoint: $122 (stub).

## 4. Risks & Bear Case

The bear case in a dry-run is, of course, that the live run fails. In a real
run, this section would contain the RiskAnalyst's structured bear case.

## 5. Strategic Options

- **Option A**: Run the same command without `--dry-run` to get a real report.
- **Option B**: Inspect this PDF to verify formatting before spending API budget.
- **Option C**: Use `valuation.py {ticker}` for a no-LLM multiples snapshot.
"""
    return SeniorAnalystOutput(
        ticker=ticker,
        rating="n/a",
        conviction="medium",
        one_line_thesis="(dry-run) Pipeline wiring verified. No LLM calls made.",
        price_target_range=(100.0, 150.0),
        markdown_body=body,
        citation_appendix=[
            Citation(source="dry_run:stub", snippet="No real data fetched. Stub output."),
        ],
        cost_summary={"__total__": 0.0, "note": "dry-run, no API calls"},
    )


# ── Save report ───────────────────────────────────────────────────────────

def _save_report(output: SeniorAnalystOutput, stem: str, write_pdf: bool) -> dict:
    """Save markdown + (optional) PDF. Returns paths dict."""
    today = datetime.now().strftime("%Y-%m-%d")
    out_dir = cfg.REPORTS_DIR / "research"
    out_dir.mkdir(parents=True, exist_ok=True)

    prefix = (getattr(cfg.FIRM, "short_name", "FIRM") or "FIRM").upper()
    md_path = out_dir / f"{prefix}_{stem}_{today}.md"
    pdf_path = out_dir / f"{prefix}_{stem}_{today}.pdf"

    # Markdown: full cover header + body for human reading without the PDF
    cover_md = (
        f"# {output.ticker or stem} — {cfg.FIRM.name}\n\n"
        f"**Rating:** {(output.rating or 'n/a').upper()}  |  "
        f"**Conviction:** {output.conviction or 'medium'}  |  "
        f"**Generated:** {today}\n\n"
    )
    if output.price_target_range:
        lo, hi = output.price_target_range
        cover_md += f"**Price target:** ${lo:,.2f} – ${hi:,.2f}\n\n"
    cover_md += f"_{output.one_line_thesis}_\n\n---\n\n"

    md_path.write_text(cover_md + output.markdown_body, encoding="utf-8")

    paths = {"markdown": md_path}
    if write_pdf:
        try:
            render_report(output, pdf_path)
            paths["pdf"] = pdf_path
        except Exception as e:
            print(f"  [warning] PDF render failed: {e}", file=sys.stderr)
            print(f"  Markdown still saved at: {md_path}", file=sys.stderr)
    return paths


# ── CLI ────────────────────────────────────────────────────────────────────

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Agentic equity research pipeline (multi-agent, Claude API).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument("question", nargs="?",
                   help="Ticker (e.g. AAPL) or full research question.")
    p.add_argument("--depth", choices=["quick", "standard", "full"], default="standard",
                   help="Standard for a typical research run; quick for snapshot; "
                        "full for deep initiation note.")
    p.add_argument("--dry-run", action="store_true",
                   help="Skip LLM calls, use stub SeniorAnalystOutput. "
                        "Verifies pipeline + file save + PDF render at zero cost.")
    p.add_argument("--no-pdf", action="store_true",
                   help="Save markdown only; skip PDF render.")
    p.add_argument("--interactive", action="store_true",
                   help="Prompt for the research question instead of accepting positional arg.")
    p.add_argument("--max-iterations", type=int, default=18,
                   help="Cap on Coordinator ReAct iterations (default 18).")
    return p.parse_args()


def main() -> int:
    args = parse_args()

    # Resolve the question
    if args.interactive:
        try:
            raw = input("Research question (ticker or text): ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 1
        if not raw:
            print("[error] no question provided", file=sys.stderr)
            return 1
    else:
        raw = args.question
        if not raw:
            print("[error] provide a ticker or question, or use --interactive", file=sys.stderr)
            return 1

    question = _question_from_arg(raw, args.depth)
    stem = _filename_stem(raw)

    _banner(question, args.depth)

    # ── Dry-run path ──
    if args.dry_run:
        print("  [DRY RUN] Skipping all LLM calls. Building stub output...")
        output = _stub_senior_output(raw, question)
        paths = _save_report(output, stem, write_pdf=not args.no_pdf)
        print()
        for label, path in paths.items():
            print(f"  Saved {label}: {path}")
        print()
        print("  (Dry run complete. No API cost.)")
        return 0

    # ── Live path ──
    BaseAgent.reset_session()

    print("  [1/2] Coordinator gathering data + dispatching specialists...")
    try:
        coord = Coordinator()
        package = coord.run(question, max_iterations=args.max_iterations)
    except Exception as e:
        print(f"  [error] Coordinator crashed: {e}", file=sys.stderr)
        return 2

    print(f"    iterations:   {package.get('iterations_used', '?')}")
    print(f"    finalized:    {package.get('finalized', False)}")
    spec = package.get("specialist_outputs") or {}
    print(f"    specialists:  {', '.join(spec.keys()) if spec else '(none)'}")
    print(f"    tools called: {len(package.get('tool_call_log') or [])}")
    print(f"    cost so far:  ${BaseAgent.session_cost:.4f}")
    print()

    print("  [2/2] Senior Analyst synthesising...")
    try:
        senior = SeniorAnalyst()
        output = senior.run(package, question)
    except Exception as e:
        print(f"  [error] Senior crashed: {e}", file=sys.stderr)
        _print_cost_summary()
        return 2

    if output is None:
        print("  [error] Senior produced no valid output. Falling back to coordinator notes.")
        # Best-effort fallback: build a minimal SeniorAnalystOutput from package
        output = SeniorAnalystOutput(
            ticker=raw.upper() if _looks_like_ticker(raw) else "n/a",
            rating="n/a", conviction="low",
            one_line_thesis="Senior validation failed — partial report only.",
            markdown_body=("# Partial Research Output\n\n"
                           "_The Senior Analyst could not produce a validated output. "
                           "Below is the Coordinator's raw summary._\n\n"
                           + (package.get("coordinator_summary") or "(no notes)")),
            citation_appendix=[],
            cost_summary={},
        )

    print(f"    rating:       {output.rating}")
    print(f"    conviction:   {output.conviction}")
    if output.price_target_range:
        lo, hi = output.price_target_range
        print(f"    price target: ${lo:,.2f} – ${hi:,.2f}")
    print(f"    body length:  {len(output.markdown_body):,} chars")
    print(f"    citations:    {len(output.citation_appendix)}")
    print()

    paths = _save_report(output, stem, write_pdf=not args.no_pdf)
    print()
    for label, path in paths.items():
        print(f"  Saved {label}: {path}")

    _print_cost_summary()
    return 0


if __name__ == "__main__":
    sys.exit(main())
