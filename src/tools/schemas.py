"""
Agent output schemas.

Every specialist agent returns schema-validated JSON. These pydantic models
are the contract: if the agent's output doesn't validate, the Coordinator
either re-prompts (one retry) or substitutes a fallback marker so the
pipeline can continue.

Centralising the contracts here makes them easy to evolve and lets
agents import only the model they return.
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


# ── Shared primitive types ────────────────────────────────────────────────

class Citation(BaseModel):
    """One source attribution. Used in agent outputs and Senior's appendix."""
    model_config = ConfigDict(extra="forbid")
    source: str = Field(
        ...,
        description="Where this came from. e.g. 'yfinance:AAPL.info', "
                    "'ChromaDB:berkshire_letter_1998', 'web:reuters.com/...'."
    )
    url: Optional[str] = Field(None, description="Direct URL if applicable.")
    snippet: Optional[str] = Field(None, max_length=800,
                                   description="≤800 chars of the original.")


GradeLetter = Literal["A", "B", "C", "D", "F"]
Confidence = float  # 0.0 to 1.0, validated per-field
Direction = Literal["positive", "neutral", "negative", "mixed", "unknown"]


# ── Specialist outputs ────────────────────────────────────────────────────

class FundamentalsAgentOutput(BaseModel):
    """Business quality assessment. Returned by FundamentalsAnalyst."""
    model_config = ConfigDict(extra="forbid")

    business_quality_grade: GradeLetter = Field(
        ..., description="Overall A-F grade of business quality.")
    moat_assessment: str = Field(
        ..., max_length=2500,
        description="Type and durability of competitive moat (or absence). 2-4 paragraphs.")
    margin_trend: str = Field(
        ..., max_length=1500,
        description="Direction and pattern of gross/operating margins over 3-5yrs.")
    roic_pattern: str = Field(
        ..., max_length=1500,
        description="ROIC level and trend; capital efficiency commentary.")
    fcf_discipline: str = Field(
        ..., max_length=1500,
        description="Free-cash-flow quality, conversion rate, growth.")
    capital_allocation: str = Field(
        ..., max_length=2000,
        description="Management's track record deploying capital "
                    "(buybacks, dividends, M&A, R&D, capex).")
    framework_citations: list[Citation] = Field(
        default_factory=list, max_length=6,
        description="Relevant Buffett/Graham/CFA framework citations from ChromaDB.")
    confidence: float = Field(..., ge=0.0, le=1.0,
                              description="Self-assessed confidence (0-1).")


class FootballFieldEntry(BaseModel):
    """One bar of the valuation football field chart."""
    model_config = ConfigDict(extra="forbid")
    method: str = Field(..., description="e.g. 'DCF base', 'Trading comps P/E', 'Precedent transactions'.")
    low: float
    high: float


class ValuationAgentOutput(BaseModel):
    """Multiples + DCF + price target. Returned by ValuationAnalyst."""
    model_config = ConfigDict(extra="forbid")

    current_price: Optional[float] = Field(None, description="Spot price (native ccy).")
    currency: str = Field("USD", description="Quote currency.")

    multiples_summary: str = Field(
        ..., max_length=2000,
        description="P/E, EV/EBITDA, FCF yield in plain English. Note premium/discount vs peers.")
    peer_comparison: str = Field(
        ..., max_length=1500,
        description="Where the company sits relative to its peer median on key multiples.")
    dcf_range: Optional[tuple[float, float]] = Field(
        None,
        description="(low, high) intrinsic value estimate per share. None if DCF not computed.")
    football_field: list[FootballFieldEntry] = Field(
        default_factory=list, max_length=8,
        description="Football-field valuation bars for the report chart.")
    price_target_range: Optional[tuple[float, float]] = Field(
        None,
        description="(low, high) 12-month price target. None if not assessable.")
    key_assumptions: list[str] = Field(
        default_factory=list, max_length=8,
        description="The 3-8 assumptions that drive the valuation; if any breaks, target breaks.")
    rating: Literal["buy", "hold", "sell", "n/a"] = Field("n/a")
    confidence: float = Field(..., ge=0.0, le=1.0)


class MacroAgentOutput(BaseModel):
    """Cycle position + rates context. Returned by MacroAnalyst."""
    model_config = ConfigDict(extra="forbid")

    cycle_position: str = Field(
        ..., max_length=2500,
        description="Where we are: early expansion / mid-cycle / late-cycle / recession / recovery. "
                    "Justify with 1-2 data points.")
    growth_signal: Direction
    inflation_signal: Direction
    employment_signal: Direction
    rates_signal: Direction
    real_rate_assessment: str = Field(
        ..., max_length=1500,
        description="Real rate level (nominal − breakeven) and what it implies for risk assets.")
    yield_curve_shape: str = Field(
        ..., max_length=1200,
        description="Slope (2s10s / 3M-10Y) and shape interpretation.")
    sector_tailwind_or_headwind: str = Field(
        ..., max_length=2500,
        description="How the macro backdrop affects the company's sector specifically.")
    confidence: float = Field(..., ge=0.0, le=1.0)


class SentimentAgentOutput(BaseModel):
    """News + narrative state. Returned by SentimentAnalyst."""
    model_config = ConfigDict(extra="forbid")

    overall_sentiment: Direction
    narrative_state: str = Field(
        ..., max_length=1500,
        description="What is the dominant story being told about this name right now? 2-4 sentences.")
    catalyst_proximity: str = Field(
        ..., max_length=1200,
        description="Upcoming catalysts and rough timing (earnings, product launches, "
                    "regulatory decisions, macro events).")
    key_headlines: list[Citation] = Field(
        default_factory=list, max_length=10,
        description="Most important headlines surfaced; each with source/url.")
    management_signals: str = Field(
        "", max_length=800,
        description="Recent management changes, insider trading, guidance shifts. Empty if none.")
    confidence: float = Field(..., ge=0.0, le=1.0)


class RiskAgentOutput(BaseModel):
    """Bear-case stress test. Returned by RiskAnalyst."""
    model_config = ConfigDict(extra="forbid")

    bear_case_summary: str = Field(
        ..., max_length=4000,
        description="What goes wrong, what triggers it, and how the thesis breaks. 4-6 sentences.")
    company_specific_risks: list[str] = Field(
        ..., min_length=2, max_length=10,
        description="Risks unique to this company (customer concentration, execution, balance sheet).")
    industry_risks: list[str] = Field(
        default_factory=list, max_length=8,
        description="Industry / competitive risks (regulation, disruption, secular decline).")
    macro_risks: list[str] = Field(
        default_factory=list, max_length=8,
        description="Macro risks (rates, FX, commodity prices, recession exposure).")
    regulatory_risks: list[str] = Field(
        default_factory=list, max_length=8,
        description="Regulatory / political / litigation risks.")
    downside_scenario: str = Field(
        ..., max_length=2000,
        description="Plausible downside price target or range; the math behind it.")
    confidence: float = Field(..., ge=0.0, le=1.0)


class FrameworkApplication(BaseModel):
    """One framework citation with how it applies to this case."""
    model_config = ConfigDict(extra="forbid")
    framework: str = Field(..., description="e.g. 'Margin of Safety', 'Economic Moat', 'Debt Cycle Stage'.")
    source: str = Field(..., description="e.g. 'Graham, Security Analysis', 'Berkshire 1992 letter'.")
    snippet: Optional[str] = Field(None, max_length=500, description="Short quote if available.")
    application: str = Field(..., max_length=1200,
                             description="How this framework applies to the company under study.")


class KnowledgeAgentOutput(BaseModel):
    """Framework / mental-model citations from ChromaDB. Returned by KnowledgeAnalyst."""
    model_config = ConfigDict(extra="forbid")

    relevant_frameworks: list[FrameworkApplication] = Field(
        ..., min_length=1, max_length=8,
        description="The most relevant frameworks for this thesis, with citation + application.")
    historical_analogues: str = Field(
        "", max_length=1500,
        description="Past situations or companies that mirror this one. Empty if none meaningful.")
    principle_alignment_note: str = Field(
        "", max_length=1200,
        description="How this opportunity sits relative to the firm's stated principles "
                    "(margin of safety, low frequency, what-I-avoid list).")
    confidence: float = Field(..., ge=0.0, le=1.0)


# ── Senior synthesis output ───────────────────────────────────────────────

class SeniorAnalystOutput(BaseModel):
    """The final research note produced by SeniorAnalyst. Markdown body + extracted fields."""
    model_config = ConfigDict(extra="forbid")

    ticker: str
    rating: Literal["buy", "hold", "sell", "n/a"]
    price_target_range: Optional[tuple[float, float]] = None
    conviction: Literal["high", "medium", "low"] = "medium"
    one_line_thesis: str = Field(..., max_length=200)
    markdown_body: str = Field(..., description="Full markdown report body for PDF rendering.")
    citation_appendix: list[Citation] = Field(default_factory=list)
    cost_summary: dict = Field(default_factory=dict,
                               description="{agent_name: cost_usd, total: float}")


# ── Coordinator scratch state (not validated; for convenience) ────────────

class CoordinatorState(BaseModel):
    """Running state the Coordinator passes along (NOT a hard contract)."""
    model_config = ConfigDict(extra="allow")
    ticker: Optional[str] = None
    question: str
    gathered_data: dict = Field(default_factory=dict)
    specialist_outputs: dict = Field(default_factory=dict)
    citations: list[Citation] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


# ── Validation helper ─────────────────────────────────────────────────────

def validate_or_none(json_payload, model_cls):
    """Try to parse `json_payload` into `model_cls`. Return None on failure.

    `json_payload` may be a dict, a JSON string, or already a model instance.
    Caller decides what to do with None (retry, fallback, log).
    """
    if json_payload is None:
        return None
    if isinstance(json_payload, model_cls):
        return json_payload
    try:
        if isinstance(json_payload, str):
            return model_cls.model_validate_json(json_payload)
        return model_cls.model_validate(json_payload)
    except Exception:
        return None
