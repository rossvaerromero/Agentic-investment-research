"""
Anthropic native web_search adapter.

The Coordinator uses Anthropic's server-side `web_search_20250305` tool
during its ReAct loop. This module:
  1. Provides the tool definition to register with the Anthropic SDK.
  2. Normalises Anthropic's web_search return into our Citation schema.

Cost: roughly $0.01–0.03 per search depending on result count.
The Coordinator should only invoke this when SQLite + yfinance + FRED +
ChromaDB don't cover what's needed (e.g. very recent news, current
analyst commentary, SEC filings published in the last few days).

Anthropic docs:
  https://docs.claude.com/en/docs/build-with-claude/tool-use/web-search-tool
"""
from __future__ import annotations

import logging
from typing import Optional

from src.tools.schemas import Citation

logger = logging.getLogger("research.web_search")


# Tool name Anthropic recognises server-side. They version it; we pin.
WEB_SEARCH_TOOL_TYPE = "web_search_20250305"


def tool_definition(max_uses: int = 5,
                    allowed_domains: Optional[list[str]] = None,
                    blocked_domains: Optional[list[str]] = None) -> dict:
    """Return the Anthropic web_search tool definition for the messages API.

    The Coordinator passes this in its `tools` parameter. Anthropic executes
    the search server-side and returns results inline.

    Args:
        max_uses: Hard cap per agent turn. Coordinator's cost guard
                  enforces a softer cap via tool counting.
        allowed_domains: If set, only these domains are searched.
                        Use to bias toward IR sites and SEC.
        blocked_domains: Mutually exclusive with allowed_domains.
    """
    defn: dict = {
        "type": WEB_SEARCH_TOOL_TYPE,
        "name": "web_search",
        "max_uses": max_uses,
    }
    if allowed_domains:
        defn["allowed_domains"] = allowed_domains
    elif blocked_domains:
        defn["blocked_domains"] = blocked_domains
    return defn


def normalise_search_result(tool_result_block: dict) -> list[Citation]:
    """Convert an Anthropic web_search tool_result block into Citation objects.

    The Anthropic web_search returns content blocks of type 'web_search_result'
    nested inside the assistant message after the tool call. Each result has
    `url`, `title`, `snippet`, etc.

    We accept either:
      - The raw `tool_result` content block dict
      - The full assistant message dict
      - A list of search-result dicts already extracted
    """
    citations: list[Citation] = []
    if not tool_result_block:
        return citations

    # Walk a few likely shapes; Anthropic sometimes nests, sometimes flattens.
    results = []
    if isinstance(tool_result_block, list):
        results = tool_result_block
    elif isinstance(tool_result_block, dict):
        results = (
            tool_result_block.get("content")
            or tool_result_block.get("results")
            or tool_result_block.get("web_search_results")
            or []
        )

    for r in results:
        if not isinstance(r, dict):
            continue
        url     = r.get("url") or r.get("source") or ""
        title   = r.get("title") or r.get("page_title") or ""
        snippet = r.get("snippet") or r.get("text") or r.get("description") or ""
        if not url:
            continue
        # Trim snippet to 300 chars per the Citation schema.
        if snippet and len(snippet) > 300:
            snippet = snippet[:297] + "..."
        citations.append(Citation(
            source=f"web:{title[:80]}" if title else f"web:{url[:80]}",
            url=url,
            snippet=snippet or None,
        ))

    return citations


def format_search_call_for_log(query: str, max_uses: int) -> str:
    """One-liner suitable for the research log."""
    return f"web_search query={query!r} max_uses={max_uses}"
