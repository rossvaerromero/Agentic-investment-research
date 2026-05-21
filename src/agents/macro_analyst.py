"""MacroAnalyst — cycle position, real rates, yield curve, sector backdrop.

Receives FRED macro series from the Coordinator (rates, inflation, employment,
spreads, curve points) plus the company's sector context. Returns a
MacroAgentOutput with cycle position, direction enums, and sector
tailwind/headwind assessment.
"""
from __future__ import annotations

from src.agents._specialist import SpecialistAgent
from src.tools.schemas import MacroAgentOutput


class MacroAnalyst(SpecialistAgent):
    NAME = "macro_analyst"
    SCHEMA = MacroAgentOutput
    AGENT_DIR  = "macro"
    SKILL_FILE = "macro_analyst.md"
    SYSTEM_INTRO = (
        "You are the Macro Analyst. Your specialty "
        "is positioning the current macro regime — cycle stage, rate environment, "
        "yield curve shape — and translating it into a tailwind or headwind for "
        "the specific sector under study. Apply the methodology below to the "
        "data package and return the schema-compliant JSON. No prose outside the JSON."
    )
    MAX_OUTPUT_TOKENS = 3000
