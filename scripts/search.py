"""
research.py — RAG query interface over the ChromaDB knowledge base.

Usage:
  python research.py --query "what does Buffett say about diversification?"
  python research.py --query "margin of safety" --top 10
  python research.py --query "capital allocation" --source berkshire_letter
  python research.py --query "factor investing" --author "Cliff Asness"
  python research.py --interactive
"""
from __future__ import annotations

import argparse
import sys
from typing import Optional

# Windows console (cp1252) safety: replace unencodable chars instead of crashing.
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except (AttributeError, OSError):
    pass

# sys.path shim so this script can be run as: python scripts/<name>.py
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config as cfg
from src.vector_store import get_collection

DIVIDER = "━" * 60
BAR     = "━" * 60

VALID_SOURCES = (
    "berkshire_letter",
    "cfa_material",
    "investment_book",
    "schweser_notes",
    "web_document",
    "inbox_json",
)


def _label(distance: float) -> str:
    """Human-readable strength label for cosine distance."""
    if distance < 0.4:
        return "strong match"
    if distance < 0.6:
        return "good match"
    if distance < 1.5:
        return "weak match"
    return "no relevant results"


def _build_where(source_type: Optional[str], author: Optional[str]) -> Optional[dict]:
    clauses = []
    if source_type:
        clauses.append({"source_type": source_type})
    if author:
        clauses.append({"author": author})
    if not clauses:
        return None
    if len(clauses) == 1:
        return clauses[0]
    return {"$and": clauses}


def search(
    collection,
    query: str,
    top_k: int = 5,
    source_type: Optional[str] = None,
    author: Optional[str] = None,
) -> list[dict]:
    """Return list of {source, title, author, year, distance, text, chunk_index}."""
    if not query or not query.strip():
        return []

    where = _build_where(source_type, author)
    try:
        kwargs = {"query_texts": [query], "n_results": max(1, int(top_k))}
        if where:
            kwargs["where"] = where
        res = collection.query(**kwargs)
    except Exception as e:
        print(f"[error] ChromaDB query failed: {e}")
        return []

    ids       = (res.get("ids") or [[]])[0]
    distances = (res.get("distances") or [[]])[0]
    metadatas = (res.get("metadatas") or [[]])[0]
    documents = (res.get("documents") or [[]])[0]

    out = []
    for i, _id in enumerate(ids):
        meta = metadatas[i] if i < len(metadatas) else {}
        out.append({
            "id":          _id,
            "distance":    distances[i] if i < len(distances) else None,
            "text":        documents[i] if i < len(documents) else "",
            "source":      (meta or {}).get("source_type") or (meta or {}).get("source") or "",
            "title":       (meta or {}).get("title") or (meta or {}).get("file_name") or "",
            "author":      (meta or {}).get("author") or "",
            "year":        (meta or {}).get("year") or "",
            "chunk_index": (meta or {}).get("chunk_index"),
            "domain":      (meta or {}).get("domain") or "",
            "url":         (meta or {}).get("url") or "",
        })
    return out


def format_results(query: str, results: list[dict]) -> None:
    print()
    print(BAR)
    print(f'Query: "{query}"')

    if not results:
        print("No relevant results found. Try a different query.")
        print(BAR)
        return

    # If everything is beyond 1.5 we treat the run as empty.
    distances = [r["distance"] for r in results if isinstance(r.get("distance"), (int, float))]
    if distances and min(distances) > 1.5:
        print("No relevant results found. Try a different query.")
        print(BAR)
        return

    print(f"Found {len(results)} results")
    print()

    for i, r in enumerate(results, 1):
        d = r.get("distance")
        d_str = f"{d:.2f}" if isinstance(d, (int, float)) else "n/a"
        label = _label(d) if isinstance(d, (int, float)) else "unknown"

        title  = r.get("title") or "(untitled)"
        source = r.get("source") or "(unknown)"
        author = r.get("author") or ""
        year   = r.get("year") or ""
        ci     = r.get("chunk_index")
        domain = r.get("domain") or ""
        url    = r.get("url") or ""

        # Header line — include year inline when present.
        head_bits = [title]
        if year:
            head_bits.append(str(year))
        header = " ".join(head_bits)
        print(f"[{i}] {header} | Score: {d_str} ({label})")

        meta_bits = []
        if author:
            meta_bits.append(f"Author: {author}")
        if year:
            meta_bits.append(f"Year: {year}")
        meta_bits.append(f"Source: {source}")
        if ci is not None:
            meta_bits.append(f"Chunk {ci}")
        if domain:
            meta_bits.append(f"Domain: {domain}")
        print("    " + " | ".join(meta_bits))
        if url:
            print(f"    URL: {url}")

        snippet = (r.get("text") or "").strip().replace("\n", " ")
        if len(snippet) > 400:
            snippet = snippet[:400] + "..."
        print()
        print(f'    "{snippet}"')
        print()

    print(BAR)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="RAG query interface over the knowledge base")
    p.add_argument("--query",   help="Search text")
    p.add_argument("--top",     type=int, default=5, help="Top N results (default 5)")
    p.add_argument("--source",  choices=VALID_SOURCES, help="Filter by source_type")
    p.add_argument("--author",  help="Filter by author")
    p.add_argument("--interactive", action="store_true", help="Loop mode — type queries until 'exit'")
    return p.parse_args()


def interactive_loop(collection) -> None:
    print(f"research.py interactive — collection has {collection.count():,} vectors")
    print("Type a query, or 'exit' / Ctrl-C to quit.")
    while True:
        try:
            q = input("research.py> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if not q:
            continue
        if q.lower() in ("exit", "quit", ":q"):
            return
        results = search(collection, q, top_k=5)
        format_results(q, results)


def main() -> int:
    args = parse_args()

    try:
        collection = get_collection(cfg.CHROMA_DIR, cfg.CHROMA_COLLECTION, cfg.EMBEDDING_MODEL)
    except Exception as e:
        print(f"[error] Could not open ChromaDB collection: {e}")
        return 2

    if args.interactive:
        interactive_loop(collection)
        return 0

    if not args.query:
        print("Provide --query TEXT or --interactive. See --help.")
        return 1

    results = search(collection, args.query, top_k=args.top,
                     source_type=args.source, author=args.author)
    format_results(args.query, results)
    return 0


if __name__ == "__main__":
    sys.exit(main())
