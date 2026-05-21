"""FundamentalsAnalyst — business quality assessment.

Receives historical financials, margins, ROIC, FCF, capital allocation
data from the Coordinator. Returns a FundamentalsAgentOutput with a
graded business-quality assessment.
"""
from __future__ import annotations

from src.agents._specialist import SpecialistAgent
from src.tools.schemas import FundamentalsAgentOutput


class FundamentalsAnalyst(SpecialistAgent):
    NAME = "fundamentals_analyst"
    SCHEMA = FundamentalsAgentOutput
    AGENT_DIR  = "fundamentals"
    SKILL_FILE = "fundamentals_analyst.md"
    SYSTEM_INTRO = (
        "You are the Fundamentals Analyst. Your "
        "specialty is business quality — separating great businesses from "
        "mediocre ones, independently of price. Apply the methodology "
        "specified below to the data package and return the schema-compliant "
        "JSON. No prose outside the JSON."
    )
    MAX_OUTPUT_TOKENS = 4000
