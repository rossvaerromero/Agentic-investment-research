"""KnowledgeAnalyst — framework citations and mental-model application.

Receives ChromaDB chunks pulled by the Coordinator (rag_tools.search_*) plus
the company/sector context. Returns a KnowledgeAgentOutput mapping relevant
frameworks (Buffett, Graham, Dalio, CFA) onto the situation, with citations.

The "applied finance theory" voice in the room.
"""
from __future__ import annotations

from src.agents._specialist import SpecialistAgent
from src.tools.schemas import KnowledgeAgentOutput


class KnowledgeAnalyst(SpecialistAgent):
    NAME = "knowledge_analyst"
    SCHEMA = KnowledgeAgentOutput
    AGENT_DIR  = "knowledge"
    SKILL_FILE = "knowledge_analyst.md"
    SYSTEM_INTRO = (
        "You are the Knowledge Analyst. Your "
        "specialty is mapping investment frameworks and mental models onto "
        "the situation at hand, with explicit citations to the firm's "
        "knowledge base (Buffett letters, Graham, Dalio, CFA). Apply the "
        "methodology below to the data package and return the schema-"
        "compliant JSON. No prose outside the JSON."
    )
    MAX_OUTPUT_TOKENS = 4000
