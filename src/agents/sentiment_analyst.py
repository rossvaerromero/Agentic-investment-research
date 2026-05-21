"""SentimentAnalyst — narrative state, news flow, catalyst proximity.

Receives news_items + (optionally) web_search results + management commentary
from the Coordinator. Returns a SentimentAgentOutput with overall sentiment,
narrative state, catalysts, and a curated headline list.
"""
from __future__ import annotations

from src.agents._specialist import SpecialistAgent
from src.tools.schemas import SentimentAgentOutput


class SentimentAnalyst(SpecialistAgent):
    NAME = "sentiment_analyst"
    SCHEMA = SentimentAgentOutput
    AGENT_DIR  = "sentiment"
    SKILL_FILE = "sentiment_analyst.md"
    SYSTEM_INTRO = (
        "You are the Sentiment Analyst. Your "
        "specialty is reading the room — the dominant narrative, where mood "
        "is leaning, and the catalysts on deck that could shift it. Apply "
        "the methodology below to the data package and return the schema-"
        "compliant JSON. No prose outside the JSON."
    )
    MAX_OUTPUT_TOKENS = 3000
