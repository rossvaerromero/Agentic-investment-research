"""RAG tool wrappers around vector_store.get_collection().

All functions:
  - Return clean structured lists (not raw ChromaDB query objects)
  - Cap at 5 results maximum
  - Include source attribution
  - Never crash — return empty list on failure
"""
from __future__ import annotations

import logging
from functools import lru_cache
from typing import Optional

import config as cfg

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _collection():
    """Lazy + cached ChromaDB collection — embedding model only loads once per session."""
    from src.vector_store import get_collection
    return get_collection(cfg.CHROMA_DIR, cfg.CHROMA_COLLECTION, cfg.EMBEDDING_MODEL)


def _format_hits(res, max_chars: int = 800) -> list[dict]:
    """Convert ChromaDB query result into a list of clean dicts."""
    docs = (res.get("documents") or [[]])[0]
    metas = (res.get("metadatas") or [[]])[0]
    dists = (res.get("distances") or [[]])[0]
    out = []
    for i, doc in enumerate(docs):
        m = metas[i] if i < len(metas) else {}
        text = (doc or "").strip()
        if len(text) > max_chars:
            text = text[:max_chars] + "..."
        out.append({
            "text":     text,
            "source":   (m or {}).get("source_type") or "",
            "title":    (m or {}).get("title") or (m or {}).get("file_name") or "",
            "author":   (m or {}).get("author") or "",
            "year":     (m or {}).get("year") or "",
            "domain":   (m or {}).get("domain") or "",
            "distance": float(dists[i]) if i < len(dists) else None,
        })
    return out


def search_knowledge(query: str, n_results: int = 5,
                     source_type: Optional[str] = None) -> list[dict]:
    """Semantic search over the investment_knowledge collection.

    Filters by source_type (berkshire_letter, cfa_material, investment_book,
    schweser_notes, web_document) when provided.
    """
    if not query or not query.strip():
        return []
    n = max(1, min(int(n_results), 5))
    try:
        col = _collection()
        kwargs = {"query_texts": [query], "n_results": n}
        if source_type:
            kwargs["where"] = {"source_type": source_type}
        res = col.query(**kwargs)
        hits = _format_hits(res)
        logger.info("search_knowledge(%r, n=%d, src=%s): %d hits",
                    query, n, source_type, len(hits))
        return hits
    except Exception as e:
        logger.warning("search_knowledge(%r) failed: %s", query, e)
        return []


def search_frameworks(topic: str) -> list[dict]:
    """Search specifically for investment frameworks / mental models / principles.

    Strategy: run two queries — one against 'investment_book' source, one against
    'berkshire_letter' source — and merge. Returns up to 5 results.
    """
    if not topic or not topic.strip():
        return []
    enriched = (
        f"investment framework principle mental model: {topic}"
    )
    out: list[dict] = []
    seen = set()
    for src in ("investment_book", "berkshire_letter", "cfa_material"):
        hits = search_knowledge(enriched, n_results=3, source_type=src)
        for h in hits:
            key = (h["title"], (h["text"] or "")[:80])
            if key in seen:
                continue
            seen.add(key)
            out.append(h)
            if len(out) >= 5:
                break
        if len(out) >= 5:
            break
    logger.info("search_frameworks(%r): %d hits", topic, len(out))
    return out


def search_historical(situation: str) -> list[dict]:
    """Search for historical analogues + past situations.

    Targets investment_book + cfa_material primarily. Returns up to 5 results.
    """
    if not situation or not situation.strip():
        return []
    enriched = (
        f"historical example analogue past situation: {situation}"
    )
    out: list[dict] = []
    seen = set()
    for src in ("investment_book", "cfa_material", None):  # None = no filter as fallback
        hits = search_knowledge(enriched, n_results=3, source_type=src)
        for h in hits:
            key = (h["title"], (h["text"] or "")[:80])
            if key in seen:
                continue
            seen.add(key)
            out.append(h)
            if len(out) >= 5:
                break
        if len(out) >= 5:
            break
    logger.info("search_historical(%r): %d hits", situation, len(out))
    return out


# ── Anthropic tool_use definitions ────────────────────────────────────────

def tool_definitions() -> list[dict]:
    """Tool defs for the Coordinator's ReAct loop."""
    return [
        {
            "name": "search_knowledge",
            "description": ("Semantic search over the local ChromaDB knowledge base "
                            "(typically Buffett letters, Graham Security Analysis, Dalio, "
                            "CFA Institute texts, investor letters). Returns top N chunks "
                            "with source attribution. Use for framework, methodology, historical "
                            "context. Filter by source_type when you know it."),
            "input_schema": {
                "type": "object",
                "properties": {
                    "query":       {"type": "string"},
                    "n_results":   {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
                    "source_type": {"type": "string",
                                    "description": "Optional filter. One of: berkshire_letter, "
                                                   "cfa_material, investment_book, schweser_notes, "
                                                   "web_document, inbox_json."},
                },
                "required": ["query"],
            },
        },
        {
            "name": "search_frameworks",
            "description": ("Specialised search biased toward investment frameworks and mental "
                            "models (Buffett, Graham, CFA). Use when you need a named framework "
                            "or principle to cite."),
            "input_schema": {
                "type": "object",
                "properties": {"topic": {"type": "string"}},
                "required": ["topic"],
            },
        },
        {
            "name": "search_historical",
            "description": ("Search the knowledge base for historical analogues to a present-day "
                            "situation (e.g. previous bubbles, prior debt cycles, comparable "
                            "industry disruptions). Use for context, not for valuation."),
            "input_schema": {
                "type": "object",
                "properties": {"situation": {"type": "string"}},
                "required": ["situation"],
            },
        },
    ]


TOOL_HANDLERS = {
    "search_knowledge":  search_knowledge,
    "search_frameworks": search_frameworks,
    "search_historical": search_historical,
}
