"""ValuationAnalyst — multiples, DCF, peer comp, price target.

Receives valuation_tools output (get_valuation_multiples, get_peer_multiples,
get_dcf_inputs) from the Coordinator. Returns a ValuationAgentOutput with a
football-field decomposition and price target range.
"""
from __future__ import annotations

from src.agents._specialist import SpecialistAgent
from src.tools.schemas import ValuationAgentOutput


class ValuationAnalyst(SpecialistAgent):
    NAME = "valuation_analyst"
    SCHEMA = ValuationAgentOutput
    AGENT_DIR  = "valuation"
    SKILL_FILE = "valuation_analyst.md"
    SYSTEM_INTRO = (
        "You are the Valuation Analyst. Your "
        "specialty is intrinsic value — multiples, peer comparables, DCF, "
        "football-field synthesis, and explicit assumption surfacing. Apply "
        "the methodology specified below to the data package and return the "
        "schema-compliant JSON. No prose outside the JSON."
    )
    MAX_OUTPUT_TOKENS = 4000
