"""RiskAnalyst — bear case, risk taxonomy, downside quantification.

Receives the compiled package (other specialists' outputs + raw data) from
the Coordinator. Returns a RiskAgentOutput stress-testing the thesis from
every angle: company-specific, industry, macro, regulatory.

The firm's antibody to confirmation bias. Skepticism is the deliverable.
"""
from __future__ import annotations

from src.agents._specialist import SpecialistAgent
from src.tools.schemas import RiskAgentOutput


class RiskAnalyst(SpecialistAgent):
    NAME = "risk_analyst"
    SCHEMA = RiskAgentOutput
    AGENT_DIR  = "risk"
    SKILL_FILE = "risk_analyst.md"
    SYSTEM_INTRO = (
        "You are the Risk Analyst. Your specialty "
        "is constructing the bear case — what could plausibly go wrong, what "
        "would trigger it, and what would happen to the price. You are the "
        "firm's antibody to confirmation bias. Apply the methodology below "
        "to the data package and return the schema-compliant JSON. No prose "
        "outside the JSON."
    )
    MAX_OUTPUT_TOKENS = 4000
