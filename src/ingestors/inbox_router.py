"""inbox/ router — detects file type and dispatches to the right ingestor."""
from __future__ import annotations

import json
import logging
import re
import shutil
from datetime import date
from pathlib import Path
from typing import Any, Optional

import pandas as pd

from src.database import batch_insert, log_failure, log_success
from src.ingestors.documents import _ingest_file as ingest_document
from src.vector_store import add_chunks, chunk_text

logger = logging.getLogger(__name__)

# JSON classification thresholds
JSON_TEXT_MIN_CHARS    = 1000   # total prose length to qualify as a document
JSON_TEXT_FIELD_MIN    = 50     # individual string field must exceed this to count
JSON_TS_DATE_KEYS      = {"date", "timestamp", "time", "datetime", "day"}
JSON_OHLCV_NUMERIC_KEYS = {"open", "high", "low", "close", "value", "price", "adj_close"}
DATE_REGEX             = re.compile(r"^\d{4}-\d{2}-\d{2}")

PRICE_INSERT = """
INSERT OR IGNORE INTO price_history
    (ticker, date, open, high, low, close, volume, open_int, adjusted_close, source)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

OHLCV_HEADERS = {"date", "open", "high", "low", "close"}


# -- JSON content classification ---------------------------------------------

def _walk_strings(obj: Any, out: list[str]) -> None:
    """Collect all string-valued leaves from a nested JSON structure."""
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            _walk_strings(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _walk_strings(v, out)


def _total_text_chars(obj: Any) -> int:
    """Total length of string fields >= JSON_TEXT_FIELD_MIN chars."""
    strings: list[str] = []
    _walk_strings(obj, strings)
    return sum(len(s) for s in strings if len(s) >= JSON_TEXT_FIELD_MIN)


def _looks_like_yahoo_chart(data: Any) -> bool:
    """Detect Yahoo Finance chart JSON: {chart: {result: [{timestamp, indicators: {quote: [...]}}]}}"""
    try:
        result = data["chart"]["result"][0]
        return ("timestamp" in result) and ("indicators" in result)
    except (KeyError, TypeError, IndexError):
        return False


def _looks_like_ohlcv_list(data: Any) -> bool:
    """Detect a flat list of OHLCV dicts: [{date, open, high, low, close, ...}, ...]"""
    if not isinstance(data, list) or len(data) < 2:
        return False
    sample = data[0]
    if not isinstance(sample, dict):
        return False
    keys = {k.lower() for k in sample.keys()}
    has_date = bool(keys & JSON_TS_DATE_KEYS)
    has_numeric = bool(keys & JSON_OHLCV_NUMERIC_KEYS)
    return has_date and has_numeric


def _looks_like_date_indexed_dict(data: Any) -> bool:
    """Detect {'2024-01-01': 100, '2024-01-02': 101, ...} or {'2024-01-01': {open: ...}, ...}"""
    if not isinstance(data, dict) or len(data) < 5:
        return False
    sample_keys = list(data.keys())[:5]
    return all(DATE_REGEX.match(str(k)) for k in sample_keys)


def classify_json(path: Path) -> tuple[str, str]:
    """
    Inspect JSON content and return (route, reason).
    Routes: 'json_ohlcv' | 'json_doc' | 'unknown'
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        return "unknown", f"invalid JSON: {e}"
    except Exception as e:
        return "unknown", f"could not read JSON: {e}"

    # 1. Time-series shapes
    if _looks_like_yahoo_chart(data):
        return "json_ohlcv", "Yahoo Finance chart JSON (chart.result[0].timestamp+indicators)"
    if _looks_like_ohlcv_list(data):
        n = len(data)
        return "json_ohlcv", f"flat OHLCV list ({n} records with date+numeric fields)"
    if _looks_like_date_indexed_dict(data):
        n = len(data)
        return "json_ohlcv", f"date-indexed dict ({n} entries keyed by ISO date)"

    # 2. Long-text shape
    text_chars = _total_text_chars(data)
    if text_chars >= JSON_TEXT_MIN_CHARS:
        return "json_doc", f"prose content ({text_chars} chars across fields >={JSON_TEXT_FIELD_MIN} chars each)"

    # 3. Ambiguous — describe what we found so the user can fix the file or expand the heuristic
    if isinstance(data, dict):
        shape = f"dict with keys={list(data.keys())[:8]}"
    elif isinstance(data, list):
        shape = f"list of {len(data)} items"
        if data and isinstance(data[0], dict):
            shape += f", first item keys={list(data[0].keys())[:8]}"
    else:
        shape = f"top-level type={type(data).__name__}"
    return "unknown", (
        f"JSON neither time-series nor text-heavy ({text_chars} prose chars, "
        f"need >={JSON_TEXT_MIN_CHARS}). Found: {shape}"
    )


# -- Routing decision --------------------------------------------------------

def detect_route(path: Path, inbox_root: Path) -> tuple[str, str]:
    """
    Return (route_name, reason).
    route_name ∈ {'document', 'price_csv', 'price_hmd', 'shiller', 'worldbank', 'unknown'}
    """
    ext = path.suffix.lower()
    rel = path.relative_to(inbox_root)
    parts = rel.parts

    if ext in (".pdf", ".epub"):
        return "document", "PDF/EPUB -> ChromaDB"

    if "prices" in parts:
        if ext == ".txt":
            return "price_hmd", "HMD-format price file"
        if ext == ".csv":
            return "price_csv", "OHLCV CSV"

    if "worldbank" in parts and ext == ".csv":
        return "worldbank", "World Bank CSV (out of scope for inbox MVP)"

    if ext in (".xls", ".xlsx") and "shiller" in path.stem.lower():
        return "shiller", "Shiller spreadsheet (out of scope for inbox MVP)"

    if ext == ".csv":
        # Sniff headers — if they look OHLCV, route as price_csv
        try:
            head = pd.read_csv(path, nrows=2)
            cols = {c.lower().strip() for c in head.columns}
            if OHLCV_HEADERS.issubset(cols):
                return "price_csv", "Auto-detected OHLCV CSV"
        except Exception:
            pass

    # JSON: classify by content, not extension
    if ext == ".json":
        return classify_json(path)

    return "unknown", f"No rule matched (.{ext}, path={rel})"


# -- Per-route handlers ------------------------------------------------------

def _handle_document(path: Path, conn, collection, cfg) -> int:
    seen: set[str] = set()
    return ingest_document(
        path=path,
        collection=collection,
        conn=conn,
        seen_hashes=seen,
        chunk_size=cfg.CHUNK_SIZE,
        chunk_overlap=cfg.CHUNK_OVERLAP,
        chroma_batch=cfg.CHROMA_BATCH_SIZE,
        metadata_overrides={"source_type": "inbox_doc"},
    )


def _handle_json_doc(path: Path, conn, collection, cfg) -> int:
    """JSON with substantive prose -> chunk all text fields into ChromaDB."""
    data = json.loads(path.read_text(encoding="utf-8"))
    strings: list[str] = []
    _walk_strings(data, strings)
    # Keep only meaningful strings, preserve order so context is somewhat coherent
    text = "\n\n".join(s for s in strings if len(s) >= JSON_TEXT_FIELD_MIN)
    if not text:
        raise ValueError("no text fields long enough to chunk after re-walking")

    chunks = chunk_text(text, size=cfg.CHUNK_SIZE, overlap=cfg.CHUNK_OVERLAP)
    if not chunks:
        raise ValueError("chunker produced 0 chunks")

    file_id = re.sub(r"[^a-zA-Z0-9_-]", "_", path.stem)[:60]
    ids = [f"{file_id}_{i}" for i in range(len(chunks))]
    metas = [{
        "source_type": "inbox_json",
        "title":       path.stem,
        "author":      "Unknown",
        "year":        0,
        "file_path":   str(path),
        "chunk_index": i,
    } for i in range(len(chunks))]
    return add_chunks(collection, chunks, metas, ids, batch_size=cfg.CHROMA_BATCH_SIZE)


def _handle_json_ohlcv(path: Path, conn, cfg) -> int:
    """JSON containing time-series price data -> price_history."""
    data = json.loads(path.read_text(encoding="utf-8"))
    ticker = path.stem.split(".")[0].upper()
    rows: list[tuple] = []

    if _looks_like_yahoo_chart(data):
        result = data["chart"]["result"][0]
        timestamps = result.get("timestamp") or []
        quote = (result.get("indicators", {}).get("quote") or [{}])[0]
        adj = (result.get("indicators", {}).get("adjclose") or [{}])
        adj_list = adj[0].get("adjclose") if adj and isinstance(adj[0], dict) else None
        for i, ts in enumerate(timestamps):
            d = pd.to_datetime(ts, unit="s").date().isoformat()
            rows.append((
                ticker, d,
                _f(quote.get("open", [None])[i] if i < len(quote.get("open", [])) else None),
                _f(quote.get("high", [None])[i] if i < len(quote.get("high", [])) else None),
                _f(quote.get("low",  [None])[i] if i < len(quote.get("low",  [])) else None),
                _f(quote.get("close",[None])[i] if i < len(quote.get("close",[])) else None),
                _i(quote.get("volume",[None])[i] if i < len(quote.get("volume",[])) else None),
                None,
                _f(adj_list[i] if adj_list and i < len(adj_list) else None),
                "inbox_json",
            ))

    elif _looks_like_ohlcv_list(data):
        for entry in data:
            d_raw = entry.get("date") or entry.get("timestamp") or entry.get("time") or entry.get("datetime") or entry.get("day")
            if d_raw is None:
                continue
            d = pd.to_datetime(d_raw, errors="coerce")
            if pd.isna(d):
                continue
            rows.append((
                ticker, d.date().isoformat(),
                _f(entry.get("open")),
                _f(entry.get("high")),
                _f(entry.get("low")),
                _f(entry.get("close") or entry.get("price") or entry.get("value")),
                _i(entry.get("volume")),
                None,
                _f(entry.get("adj_close") or entry.get("adjusted_close")),
                "inbox_json",
            ))

    elif _looks_like_date_indexed_dict(data):
        for d_raw, val in data.items():
            d = pd.to_datetime(d_raw, errors="coerce")
            if pd.isna(d):
                continue
            if isinstance(val, dict):
                rows.append((
                    ticker, d.date().isoformat(),
                    _f(val.get("open")), _f(val.get("high")), _f(val.get("low")),
                    _f(val.get("close") or val.get("value") or val.get("price")),
                    _i(val.get("volume")), None,
                    _f(val.get("adj_close") or val.get("adjusted_close")),
                    "inbox_json",
                ))
            else:
                # scalar: store as close-only
                rows.append((ticker, d.date().isoformat(), None, None, None, _f(val), None, None, None, "inbox_json"))
    else:
        raise ValueError("JSON shape changed between classify and handle")

    if not rows:
        raise ValueError("JSON parsed but yielded 0 valid rows (all dates/values null?)")
    return batch_insert(conn, PRICE_INSERT, rows)


def _f(v) -> Optional[float]:
    try:
        if v is None:
            return None
        f = float(v)
        return None if f != f else f
    except (TypeError, ValueError):
        return None


def _i(v) -> Optional[int]:
    try:
        if v is None:
            return None
        f = float(v)
        return None if f != f else int(f)
    except (TypeError, ValueError):
        return None


def _handle_price_csv(path: Path, conn, cfg, source_tag: str) -> int:
    df = pd.read_csv(path)
    df.columns = [c.strip().lower() for c in df.columns]
    if not OHLCV_HEADERS.issubset(set(df.columns)):
        raise ValueError(f"missing OHLCV columns; got {list(df.columns)}")
    df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.date.astype(str)

    ticker = path.stem.split(".")[0].upper()
    rows = []
    for r in df.itertuples(index=False):
        d = getattr(r, "date")
        if d in (None, "NaT", "nan"):
            continue
        rows.append((
            ticker, d,
            float(r.open)  if pd.notna(r.open)  else None,
            float(r.high)  if pd.notna(r.high)  else None,
            float(r.low)   if pd.notna(r.low)   else None,
            float(r.close) if pd.notna(r.close) else None,
            int(r.volume)  if hasattr(r, "volume") and pd.notna(r.volume) else None,
            int(getattr(r, "openint", 0)) if hasattr(r, "openint") and pd.notna(getattr(r, "openint")) else None,
            float(getattr(r, "adj_close", None)) if hasattr(r, "adj_close") and pd.notna(getattr(r, "adj_close")) else None,
            source_tag,
        ))
    return batch_insert(conn, PRICE_INSERT, rows)


# -- Move helpers ------------------------------------------------------------

def _move_to_processed(path: Path, inbox_root: Path) -> Path:
    dest_dir = inbox_root / "_processed" / date.today().isoformat()
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / path.name
    if dest.exists():
        dest = dest_dir / f"{path.stem}_{int(path.stat().st_mtime)}{path.suffix}"
    shutil.move(str(path), str(dest))
    return dest


def _move_to_failed(path: Path, inbox_root: Path, reason: str) -> Path:
    dest_dir = inbox_root / "_failed"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / path.name
    if dest.exists():
        dest = dest_dir / f"{path.stem}_{int(path.stat().st_mtime)}{path.suffix}"
    shutil.move(str(path), str(dest))
    (dest.parent / f"{dest.name}.reason").write_text(reason, encoding="utf-8")
    return dest


# -- Public entry point ------------------------------------------------------

def run(conn, collection, cfg, dry_run: bool = False, url_queue: Optional[list[str]] = None) -> dict:
    inbox = cfg.INBOX_DIR
    if not inbox.exists():
        logger.warning("Inbox folder %s missing", inbox)
        return {"processed": 0, "failed": 0, "skipped": 0}

    # Walk inbox/, skip _processed/ and _failed/
    files = [
        p for p in inbox.rglob("*")
        if p.is_file()
        and "_processed" not in p.parts
        and "_failed" not in p.parts
    ]

    summary = {"processed": 0, "failed": 0, "skipped": 0, "files": []}
    for path in files:
        route, reason = detect_route(path, inbox)
        entry = {"file": str(path.relative_to(inbox)), "route": route, "reason": reason}
        if dry_run:
            logger.info("  [DRY] %-30s -> %s (%s)", path.name, route, reason)
            summary["files"].append({**entry, "result": "dry_run"})
            continue
        try:
            if route == "document":
                added = _handle_document(path, conn, collection, cfg)
                logger.info("  OK: %s -> %d chunks", path.name, added)
            elif route == "price_csv":
                n = _handle_price_csv(path, conn, cfg, source_tag="inbox_csv")
                logger.info("  OK: %s -> %d price rows", path.name, n)
            elif route == "price_hmd":
                n = _handle_price_csv(path, conn, cfg, source_tag="inbox_hmd")
                logger.info("  OK: %s -> %d price rows", path.name, n)
            elif route == "json_doc":
                added = _handle_json_doc(path, conn, collection, cfg)
                logger.info("  OK: %s -> %d chunks (JSON: %s)", path.name, added, reason)
            elif route == "json_ohlcv":
                n = _handle_json_ohlcv(path, conn, cfg)
                logger.info("  OK: %s -> %d price rows (JSON: %s)", path.name, n, reason)
            elif route in ("shiller", "worldbank"):
                # Out of scope for inbox MVP — fail with clear reason
                raise NotImplementedError(
                    f"{route} files should go in raw_data/manual/ and be processed by ingest.py --source {route}"
                )
            else:
                raise ValueError(f"unknown route: {reason}")

            _move_to_processed(path, inbox)
            log_success(conn, str(path), f"inbox.{route}", 0)
            summary["processed"] += 1
            summary["files"].append({**entry, "result": "processed"})
        except Exception as e:
            err = f"{type(e).__name__}: {e}"
            logger.error("  FAIL: %s — %s", path.name, err)
            try:
                _move_to_failed(path, inbox, err)
            except Exception as move_err:
                logger.error("    (also failed to move to _failed/: %s)", move_err)
            log_failure(conn, str(path), f"inbox.{route}", err)
            summary["failed"] += 1
            summary["files"].append({**entry, "result": "failed", "error": err})

    return summary
