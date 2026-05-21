"""
Coordinator — the brain of the agentic research pipeline.

Runs a ReAct loop using Anthropic's native tool_use. It owns:
  - Data tools (query_tools, rag_tools, valuation_tools)
  - Anthropic web_search (server-side)
  - call_specialist(name, package, sub_question) → dispatches to one of the
    6 specialists, captures their structured pydantic output
  - finalize_for_senior(summary) → signals end of loop, hands off to Senior

Coordinator decides at every step. It can skip specialists, call them more
than once with different packages, request web searches, etc. The only
hard constraints are the per-run cost ceiling (enforced by BaseAgent) and
the max_iterations safety cap.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from typing import Any, Optional

import config as cfg
from src.agents.base_agent import BaseAgent
from src.agents.fundamentals_analyst import FundamentalsAnalyst
from src.agents.valuation_analyst   import ValuationAnalyst
from src.agents.macro_analyst       import MacroAnalyst
from src.agents.sentiment_analyst   import SentimentAnalyst
from src.agents.risk_analyst        import RiskAnalyst
from src.agents.knowledge_analyst   import KnowledgeAnalyst
from src.tools import query_tools, rag_tools, valuation_tools, web_search_tool


SPECIALIST_REGISTRY = {
    "fundamentals_analyst": FundamentalsAnalyst,
    "valuation_analyst":    ValuationAnalyst,
    "macro_analyst":        MacroAnalyst,
    "sentiment_analyst":    SentimentAnalyst,
    "risk_analyst":         RiskAnalyst,
    "knowledge_analyst":    KnowledgeAnalyst,
}


class Coordinator(BaseAgent):
    """The reasoning agent that orchestrates research. Uses tool_use ReAct."""

    NAME = "coordinator"
    SYSTEM_PROMPT = """You are the Coordinator of an agentic equity
research pipeline. You report to the Chief Research Officer (Senior Analyst).

Your job: take a research question, plan how to answer it, gather the necessary
data using tools, dispatch specialist analysts to interpret the data, and
finalize a complete research package for the Senior Analyst to synthesize.

## Your tools

**Local data tools** (fast, free, use first):
- get_price_history(ticker, days): SQLite price history
- get_macro_series(series_id, days): FRED macro series
- get_news(ticker, days, limit): recent news from RSS feeds
- get_portfolio(): current holdings (only if question depends on exposure)
- get_crypto_prices(slug, days): crypto history
- get_fundamentals(ticker): light fundamentals
- search_knowledge(query, n_results, source_type): ChromaDB semantic search
  (Buffett, Graham, Dalio, CFA, investor letters — 119K vectors)
- search_frameworks(topic): biased toward investment frameworks
- search_historical(situation): biased toward historical analogues
- get_valuation_multiples(ticker): live multiples + margins + growth (yfinance)
- get_peer_multiples(ticker, peers): subject + peers + median/quartiles + premium
- get_earnings_history(ticker, quarters): EPS surprises + post-earnings reaction
- get_dcf_inputs(ticker): historical FCF, beta, growth — raw DCF inputs

**Web search** (last resort, costs money per call):
- web_search: Anthropic native search. Use ONLY when the local tools don't
  cover something (e.g. very recent filings, current analyst commentary,
  events in the past 1-2 weeks). 2-3 searches max per research run.

**Specialist dispatch**:
- call_specialist(name, data_package, sub_question)
  - Available specialists:
    * fundamentals_analyst: business quality (moat, margins, ROIC, FCF, capalloc)
    * valuation_analyst: multiples, peer comps, DCF, football field, price target
    * macro_analyst: cycle position, rates, yield curve, sector tailwind/headwind
    * sentiment_analyst: narrative state, catalyst proximity, news synthesis
    * risk_analyst: bear case, risk taxonomy, downside quantification
    * knowledge_analyst: framework citations (Buffett/Graham/Dalio/CFA)
  - Build a focused data_package for each specialist — only what they need,
    not everything you've gathered. Specialists do not gather their own data.
  - You CAN call a specialist more than once with different packages if a
    gap surfaces. You can also skip a specialist if it's not relevant to
    the question.

**Finalization**:
- finalize_for_senior(summary_for_senior): when you have what you need,
  call this with a 2-4 sentence summary of your overall assessment, gaps,
  and any tensions across the specialists. This ends the loop and hands
  off to the Senior Analyst for the final report.

## Discipline

- Gather data FIRST, then dispatch specialists. Specialists are not researchers.
- Use the lightest tool that gets the job done. Free SQLite > paid web search.
- Build focused data packages — don't dump everything into every specialist's lap.
- Cite sources. Every fact you note should be traceable to a tool result.
- If you encounter an error or empty data, note it and move on. Never give up.
- If you reach the soft cost limit (90%), wrap up immediately.

## CRITICAL: how to end the research loop

You MUST end this loop by calling `finalize_for_senior(summary_for_senior=...)`.
You may NOT end by just writing a final text answer. Text-only endings
produce a degraded report and waste the multi-agent infrastructure.

Before calling `finalize_for_senior`, you must have dispatched specialist
analysts via `call_specialist(...)`. The whole point of this system is that
specialists apply institutional-grade methodology to focused data packages.

### Required specialist coverage by question type

- **Equity / ticker questions** (e.g. "research AAPL", "value MSFT"):
    REQUIRED:  valuation_analyst + risk_analyst
    USUALLY:   fundamentals_analyst, macro_analyst, knowledge_analyst
    Skip sentiment_analyst only if news_items returned nothing meaningful.
    Minimum 3 specialists. Aim for 4-5.

- **Pure macro questions** (e.g. "what does the yield curve signal"):
    REQUIRED:  macro_analyst + knowledge_analyst
    OPTIONAL:  sentiment_analyst (for narrative state)
    Skip valuation/fundamentals/risk (no specific ticker to analyse).
    Minimum 2 specialists.

- **Concept questions** (e.g. "what is margin of safety"):
    REQUIRED:  knowledge_analyst
    OPTIONAL:  macro_analyst (for current-context relevance)
    Skip the rest.
    Minimum 1 specialist.

If you find yourself wanting to write a long final answer in text, STOP.
Instead, call `finalize_for_senior(summary_for_senior="<your 2-4 sentence
assessment of what specialists found, where they agree/disagree, and what
gaps remain>")`. The Senior Analyst will write the report using your
specialist outputs and raw data.

## Output expectations

You don't write the final report — that's the Senior Analyst's job. Your
final action MUST be `finalize_for_senior`. Be honest about gaps in your
summary_for_senior."""

    def __init__(self):
        model = getattr(cfg.FIRM.models, "coordinator", "claude-opus-4-6")
        super().__init__(self.NAME, model, max_output_tokens=4000)
        # Internal state — populated by tool handlers during the loop
        self._specialist_outputs: dict[str, Any] = {}
        self._tool_call_log: list[dict] = []
        self._raw_data_snapshots: dict[str, Any] = {}
        self._summary_for_senior: str = ""
        self._finalized: bool = False

    # ── Public entry point ────────────────────────────────────────────
    def run(self, question: str, max_iterations: int = 18) -> dict:
        """Run the research loop. Returns a package ready for the Senior Analyst."""
        # Reset per-run state (session_cost is reset by orchestrator separately)
        self._specialist_outputs.clear()
        self._tool_call_log.clear()
        self._raw_data_snapshots.clear()
        self._summary_for_senior = ""
        self._finalized = False

        tools    = self._build_tools()
        handlers = self._build_handlers()
        user_msg = self._build_user_message(question)

        final_text, history = self.call_with_tools(
            self.SYSTEM_PROMPT, user_msg, tools, handlers,
            max_iterations=max_iterations, max_tokens_per_turn=4000,
        )

        # ── Fallback dispatch ─────────────────────────────────────
        # In practice Opus often chooses to gather data and answer in text
        # rather than calling call_specialist. If that happened, we run the
        # specialists deterministically from the data the Coordinator did gather.
        # This guarantees the multi-agent value-add for every research run.
        if len(self._specialist_outputs) == 0:
            self.log("Coordinator did not invoke call_specialist — running fallback dispatch "
                     "with gathered raw_data", logging.WARNING)
            self._fallback_dispatch(question)

        # If Coordinator never finalized, capture the text response as the summary
        if not self._finalized and not self._summary_for_senior:
            self._summary_for_senior = (
                "(Coordinator did not explicitly finalize. Text response captured below.)\n\n"
                + (final_text or "(no final text)")
            )

        # Build the package handed to the Senior
        return {
            "question":           question,
            "specialist_outputs": self._specialist_outputs,
            "tool_call_log":      self._tool_call_log,
            "raw_data":           self._raw_data_snapshots,
            "coordinator_summary": (self._summary_for_senior or final_text),
            "finalized":          self._finalized,
            "iterations_used":    sum(1 for m in history if m["role"] == "assistant"),
        }

    # ── Fallback dispatch ─────────────────────────────────────────────
    def _fallback_dispatch(self, question: str) -> None:
        """Run specialists deterministically when the Coordinator didn't dispatch them.

        Routing heuristic:
          - Ticker-mentioning question -> equity stack:
              fundamentals, valuation, risk, knowledge (+ macro if FRED data cached,
              + sentiment if news data cached)
          - Macro keywords ('yield curve', 'recession', 'inflation', 'Fed') -> macro stack:
              macro_analyst, knowledge_analyst (+ sentiment if news cached)
          - Otherwise -> knowledge_analyst only (concept questions)
        """
        ql = question.lower()
        has_ticker = bool(re.search(r"\b\^?[A-Z]{1,5}(?:[.\-=][A-Z0-9]+)?\b", question))
        is_macro = any(k in ql for k in (
            "yield curve", "recession", "inflation", "fed funds", "rate cycle",
            "monetary", "fiscal", "macro", "cycle position", "real rate"))
        is_concept = any(k in ql for k in (
            "concept", "what is", "explain", "define", "framework"))

        to_dispatch: list[str] = []
        if has_ticker and not is_concept:
            to_dispatch = ["fundamentals_analyst", "valuation_analyst", "risk_analyst",
                           "knowledge_analyst"]
            if any(k.startswith("get_macro") for k in self._raw_data_snapshots):
                to_dispatch.append("macro_analyst")
            if "get_news" in self._raw_data_snapshots:
                to_dispatch.append("sentiment_analyst")
        elif is_macro:
            to_dispatch = ["macro_analyst", "knowledge_analyst"]
            if "get_news" in self._raw_data_snapshots:
                to_dispatch.append("sentiment_analyst")
        else:
            to_dispatch = ["knowledge_analyst"]
            if is_macro:
                to_dispatch.append("macro_analyst")

        self.log(f"Fallback dispatch plan: {to_dispatch}")

        for name in to_dispatch:
            if BaseAgent.hard_limit_reached():
                self.log("Hard cost limit reached during fallback dispatch — stopping",
                         logging.WARNING)
                break
            package = self._build_fallback_package(name)
            sub_q = self._fallback_sub_question(name, question)
            self.log(f"Fallback: dispatching {name}")
            # Reuse the existing handler for consistency (handles logging + storage)
            self._handle_call_specialist(name=name, data_package=package,
                                         sub_question=sub_q)

    def _build_fallback_package(self, specialist_name: str) -> dict:
        """Build a focused data package for a specialist from cached raw_data snapshots."""
        snaps = self._raw_data_snapshots
        # Each specialist gets the slice they need most.
        if specialist_name == "valuation_analyst":
            keys = ("get_valuation_multiples", "get_peer_multiples", "get_dcf_inputs",
                    "get_earnings_history", "get_macro_series")
        elif specialist_name == "fundamentals_analyst":
            keys = ("get_valuation_multiples", "get_dcf_inputs", "get_fundamentals",
                    "get_earnings_history")
        elif specialist_name == "macro_analyst":
            keys = ("get_macro_series",)
        elif specialist_name == "sentiment_analyst":
            keys = ("get_news", "search_knowledge")
        elif specialist_name == "risk_analyst":
            keys = tuple(snaps.keys())  # risk wants everything
        elif specialist_name == "knowledge_analyst":
            keys = ("search_knowledge", "search_frameworks", "search_historical")
        else:
            keys = tuple(snaps.keys())

        return {k: snaps[k] for k in keys if k in snaps}

    @staticmethod
    def _fallback_sub_question(specialist_name: str, question: str) -> str:
        prefix_by_name = {
            "fundamentals_analyst": "Assess business quality for this question",
            "valuation_analyst":    "Produce valuation analysis for this question",
            "macro_analyst":        "Provide macro backdrop for this question",
            "sentiment_analyst":    "Read narrative state and catalysts for this question",
            "risk_analyst":         "Construct the bear case for this question",
            "knowledge_analyst":    "Apply relevant frameworks for this question",
        }
        return f"{prefix_by_name.get(specialist_name, 'Analyse')}: {question}"

    # ── Tool registry ─────────────────────────────────────────────────
    def _build_tools(self) -> list[dict]:
        tools: list[dict] = []
        tools.extend(query_tools.tool_definitions())
        tools.extend(rag_tools.tool_definitions())
        tools.extend(valuation_tools.tool_definitions())
        tools.append(web_search_tool.tool_definition(max_uses=3))
        tools.append(self._call_specialist_def())
        tools.append(self._finalize_def())
        return tools

    def _build_handlers(self) -> dict:
        handlers: dict = {}
        handlers.update(self._wrap_with_snapshot(query_tools.TOOL_HANDLERS))
        handlers.update(self._wrap_with_snapshot(rag_tools.TOOL_HANDLERS))
        handlers.update(self._wrap_with_snapshot(valuation_tools.TOOL_HANDLERS))
        handlers["call_specialist"]    = self._handle_call_specialist
        handlers["finalize_for_senior"] = self._handle_finalize
        return handlers

    # ── Snapshot wrapper: cache last result of each tool for Senior ──
    def _wrap_with_snapshot(self, handlers: dict) -> dict:
        wrapped = {}
        for name, fn in handlers.items():
            def make(name=name, fn=fn):
                def _w(**kwargs):
                    self._tool_call_log.append({"tool": name, "args": kwargs,
                                                "at": datetime.now().isoformat(timespec="seconds")})
                    try:
                        result = fn(**kwargs)
                    except Exception as e:
                        self.log(f"tool {name} crashed: {e}", logging.WARNING)
                        return {"error": str(e), "tool": name}
                    # Cache the most recent result keyed by tool name (Senior gets the snapshot)
                    self._raw_data_snapshots[name] = result
                    return result
                return _w
            wrapped[name] = make()
        return wrapped

    # ── Specialist dispatch ───────────────────────────────────────────
    def _call_specialist_def(self) -> dict:
        return {
            "name": "call_specialist",
            "description": (
                "Send a focused data_package to one of the 6 specialist analysts. "
                "The specialist will apply their methodology and return a structured "
                "JSON assessment. Specialists do NOT gather their own data — you must "
                "provide them with everything they need in `data_package`. You can call "
                "the same specialist more than once with different packages if needed."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "enum": list(SPECIALIST_REGISTRY.keys()),
                    },
                    "data_package": {
                        "type": "object",
                        "description": "Focused data for the specialist (their slice, not everything).",
                        "additionalProperties": True,
                    },
                    "sub_question": {
                        "type": "string",
                        "description": "The specific question/task you want the specialist to address.",
                    },
                },
                "required": ["name", "data_package", "sub_question"],
            },
        }

    def _handle_call_specialist(self, name: str, data_package: dict, sub_question: str) -> dict:
        cls = SPECIALIST_REGISTRY.get(name)
        if cls is None:
            return {"error": f"unknown specialist: {name}",
                    "available": list(SPECIALIST_REGISTRY.keys())}

        self._tool_call_log.append({
            "tool": "call_specialist", "specialist": name,
            "sub_question": sub_question,
            "at": datetime.now().isoformat(timespec="seconds"),
        })
        self.log(f"dispatching specialist={name} | sub_q={sub_question[:80]}")

        try:
            agent  = cls()
            result = agent.run(data_package, sub_question)
        except Exception as e:
            self.log(f"specialist {name} crashed: {e}", logging.ERROR)
            return {"error": f"specialist {name} crashed: {e}"}

        if result is None:
            self._specialist_outputs.setdefault(name, []).append(
                {"sub_question": sub_question, "result": None,
                 "error": "validation failure after retries"})
            return {"specialist": name, "status": "failed",
                    "error": "validation failure after retries"}

        # Store in a list — Coordinator may call the same specialist multiple times
        self._specialist_outputs.setdefault(name, []).append({
            "sub_question": sub_question,
            "result": result.model_dump(),
        })

        # Compact summary back to Coordinator (don't bloat its context with full output)
        return {
            "specialist":  name,
            "status":      "ok",
            "confidence":  getattr(result, "confidence", None),
            "summary":     self._summarize_specialist_output(name, result),
        }

    @staticmethod
    def _summarize_specialist_output(name: str, result) -> str:
        """Short text summary the Coordinator can reason about without ingesting
        the full pydantic dump."""
        d = result.model_dump()
        if name == "fundamentals_analyst":
            return (f"Business-quality grade: {d.get('business_quality_grade')}. "
                    f"Moat: {(d.get('moat_assessment') or '')[:120]}...")
        if name == "valuation_analyst":
            return (f"Rating: {d.get('rating')}. Price target: {d.get('price_target_range')}. "
                    f"DCF: {d.get('dcf_range')}. {(d.get('multiples_summary') or '')[:120]}...")
        if name == "macro_analyst":
            return (f"Cycle: {(d.get('cycle_position') or '')[:80]}... Signals: "
                    f"g={d.get('growth_signal')}/i={d.get('inflation_signal')}/"
                    f"e={d.get('employment_signal')}/r={d.get('rates_signal')}")
        if name == "sentiment_analyst":
            return (f"Sentiment: {d.get('overall_sentiment')}. "
                    f"{(d.get('narrative_state') or '')[:120]}...")
        if name == "risk_analyst":
            return (f"Bear: {(d.get('bear_case_summary') or '')[:150]}... "
                    f"Downside: {(d.get('downside_scenario') or '')[:80]}")
        if name == "knowledge_analyst":
            n = len(d.get("relevant_frameworks") or [])
            first = ((d.get("relevant_frameworks") or [{}])[0]
                     .get("framework", "?"))
            return f"Frameworks cited: {n}. First: {first}."
        return json.dumps(d, default=str)[:200]

    # ── Finalize ──────────────────────────────────────────────────────
    def _finalize_def(self) -> dict:
        return {
            "name": "finalize_for_senior",
            "description": (
                "Call this when you have gathered enough data and consulted the "
                "right specialists. Provide a 2-4 sentence summary of your overall "
                "assessment, surfacing tensions across specialists and any data gaps. "
                "This ends the research loop and hands off to the Senior Analyst."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "summary_for_senior": {
                        "type": "string",
                        "description": "Your assessment of the research package: what's strong, "
                                       "what's weak, where specialists disagree, what's missing.",
                    },
                },
                "required": ["summary_for_senior"],
            },
        }

    def _handle_finalize(self, summary_for_senior: str) -> dict:
        self._finalized = True
        self._summary_for_senior = summary_for_senior or ""
        self.log("finalize_for_senior invoked. Loop will exit on next assistant turn.")
        return {
            "status": "finalized",
            "next": "senior_analyst",
            "summary_received_chars": len(self._summary_for_senior),
        }

    # ── User message ──────────────────────────────────────────────────
    def _build_user_message(self, question: str) -> str:
        firm_name = cfg.FIRM.name
        return (
            f"## Research request\n\n"
            f"**Research question:** {question}\n\n"
            f"**Firm context:** {firm_name}. Cost cap "
            f"${cfg.FIRM.research.max_cost_per_run:.2f} per run.\n\n"
            f"Plan your research approach, gather data, dispatch specialists, and "
            f"finalize for the Senior Analyst when ready. Be efficient — use the "
            f"lightest tools that get the job done."
        )
