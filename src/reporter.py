"""
Generates reports/data_inventory.md and reports/data_audit.json.
Queries SQLite and ChromaDB for counts, date ranges, and coverage gaps.
"""
import json
import logging
import sqlite3
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)


def _q(conn: sqlite3.Connection, sql: str, params=()) -> list:
    return conn.execute(sql, params).fetchall()


def _scalar(conn: sqlite3.Connection, sql: str, params=()) -> any:
    row = conn.execute(sql, params).fetchone()
    return row[0] if row else None


def build_audit(conn: sqlite3.Connection, collection, cfg) -> dict:
    audit = {
        "generated_at": datetime.now().isoformat(),
        "sqlite": {},
        "chromadb": {},
        "coverage_gaps": [],
        "ingestion_summary": {},
    }

    # ── SQLite table stats ─────────────────────────────────────────────────────

    # price_history
    price_by_source = _q(conn, "SELECT source, COUNT(*) FROM price_history GROUP BY source ORDER BY source")
    price_date_range = _q(conn, "SELECT source, MIN(date), MAX(date) FROM price_history GROUP BY source ORDER BY source")
    audit["sqlite"]["price_history"] = {
        "total_rows": _scalar(conn, "SELECT COUNT(*) FROM price_history"),
        "by_source": {r[0]: r[1] for r in price_by_source},
        "date_ranges": {r[0]: {"min": r[1], "max": r[2]} for r in price_date_range},
    }

    # ticker_metadata
    audit["sqlite"]["ticker_metadata"] = {
        "total_rows": _scalar(conn, "SELECT COUNT(*) FROM ticker_metadata"),
        "by_index": {r[0]: r[1] for r in _q(conn, "SELECT market_index, COUNT(*) FROM ticker_metadata GROUP BY market_index")},
    }

    # crypto_prices
    audit["sqlite"]["crypto_prices"] = {
        "total_rows": _scalar(conn, "SELECT COUNT(*) FROM crypto_prices"),
        "unique_coins": _scalar(conn, "SELECT COUNT(DISTINCT slug) FROM crypto_prices"),
        "date_range": {
            "min": _scalar(conn, "SELECT MIN(date) FROM crypto_prices"),
            "max": _scalar(conn, "SELECT MAX(date) FROM crypto_prices"),
        },
    }

    # financial_news
    audit["sqlite"]["financial_news"] = {
        "total_rows": _scalar(conn, "SELECT COUNT(*) FROM financial_news"),
        "by_sentiment": {r[0]: r[1] for r in _q(conn, "SELECT sentiment, COUNT(*) FROM financial_news GROUP BY sentiment")},
    }

    # social_sentiment
    audit["sqlite"]["social_sentiment"] = {
        "total_rows": _scalar(conn, "SELECT COUNT(*) FROM social_sentiment"),
        "by_split": {r[0]: r[1] for r in _q(conn, "SELECT split, COUNT(*) FROM social_sentiment GROUP BY split")},
    }

    # analyst_ratings
    audit["sqlite"]["analyst_ratings"] = {
        "total_rows": _scalar(conn, "SELECT COUNT(*) FROM analyst_ratings"),
        "unique_stocks": _scalar(conn, "SELECT COUNT(DISTINCT stock) FROM analyst_ratings"),
        "date_range": {
            "min": _scalar(conn, "SELECT MIN(date) FROM analyst_ratings"),
            "max": _scalar(conn, "SELECT MAX(date) FROM analyst_ratings"),
        },
    }

    # tech_employment
    audit["sqlite"]["tech_employment"] = {
        "total_rows": _scalar(conn, "SELECT COUNT(*) FROM tech_employment"),
        "unique_companies": _scalar(conn, "SELECT COUNT(DISTINCT company) FROM tech_employment"),
        "year_range": {
            "min": _scalar(conn, "SELECT MIN(year) FROM tech_employment"),
            "max": _scalar(conn, "SELECT MAX(year) FROM tech_employment"),
        },
    }

    # global_employment_gdp
    audit["sqlite"]["global_employment_gdp"] = {
        "total_rows": _scalar(conn, "SELECT COUNT(*) FROM global_employment_gdp"),
        "unique_countries": _scalar(conn, "SELECT COUNT(DISTINCT country_name) FROM global_employment_gdp"),
        "year_range": {
            "min": _scalar(conn, "SELECT MIN(year) FROM global_employment_gdp"),
            "max": _scalar(conn, "SELECT MAX(year) FROM global_employment_gdp"),
        },
    }

    # worldbank_indicators
    audit["sqlite"]["worldbank_indicators"] = {
        "total_rows": _scalar(conn, "SELECT COUNT(*) FROM worldbank_indicators"),
        "by_indicator": {
            r[0]: r[1]
            for r in _q(conn, "SELECT indicator_code, COUNT(*) FROM worldbank_indicators GROUP BY indicator_code")
        },
    }

    # shiller_data
    audit["sqlite"]["shiller_data"] = {
        "total_rows": _scalar(conn, "SELECT COUNT(*) FROM shiller_data"),
        "date_range": {
            "min": _scalar(conn, "SELECT MIN(date) FROM shiller_data"),
            "max": _scalar(conn, "SELECT MAX(date) FROM shiller_data"),
        },
    }

    # ── ChromaDB ──────────────────────────────────────────────────────────────
    total_vectors = collection.count()
    audit["chromadb"]["total_vectors"] = total_vectors

    # Count by source_type in batches to avoid SQLite variable limit
    try:
        type_counts: dict[str, int] = {}
        batch_size = 5000
        offset = 0
        while offset < total_vectors:
            batch = collection.get(limit=batch_size, offset=offset, include=["metadatas"])
            for m in batch["metadatas"]:
                st = m.get("source_type", "unknown")
                type_counts[st] = type_counts.get(st, 0) + 1
            offset += batch_size
        audit["chromadb"]["by_source_type"] = type_counts
    except Exception as e:
        logger.warning(f"Could not sample ChromaDB metadata: {e}")
        audit["chromadb"]["by_source_type"] = {}

    # ── Ingestion summary ──────────────────────────────────────────────────────
    status_counts = {r[0]: r[1] for r in _q(conn, "SELECT status, COUNT(*) FROM ingestion_log GROUP BY status")}
    audit["ingestion_summary"] = status_counts

    failures = _q(conn, "SELECT file_path, error_message FROM ingestion_log WHERE status='failed' LIMIT 50")
    audit["ingestion_failures"] = [{"file": r[0], "error": r[1]} for r in failures]

    # ── Coverage gaps ──────────────────────────────────────────────────────────
    gaps = []

    # Check for missing Berkshire letter years (1977–2024)
    all_years_expected = set(range(1977, 2025))
    bh_years = set()
    try:
        bh_results = collection.get(
            where={"source_type": "berkshire_letter"},
            include=["metadatas"],
        )
        for m in bh_results["metadatas"]:
            y = m.get("year")
            if y:
                bh_years.add(int(y))
    except Exception:
        pass
    missing_bh = sorted(all_years_expected - bh_years)
    if missing_bh:
        gaps.append({"type": "missing_berkshire_letters", "missing_years": missing_bh})

    # Check tickers in price_history with no ticker_metadata
    no_meta = _scalar(
        conn,
        """SELECT COUNT(DISTINCT ph.ticker) FROM price_history ph
           WHERE NOT EXISTS (SELECT 1 FROM ticker_metadata tm WHERE tm.ticker = ph.ticker)""",
    )
    if no_meta:
        gaps.append({"type": "tickers_without_metadata", "count": no_meta})

    # Shiller data: check for gaps (should be monthly 1871–present)
    shiller_count = audit["sqlite"]["shiller_data"]["total_rows"]
    if shiller_count and shiller_count < 100:
        gaps.append({"type": "shiller_data_sparse", "rows_found": shiller_count})

    audit["coverage_gaps"] = gaps
    return audit


def _md_table(headers: list[str], rows: list[list]) -> str:
    col_widths = [max(len(str(h)), max((len(str(r[i])) for r in rows), default=0)) for i, h in enumerate(headers)]
    sep  = "| " + " | ".join("-" * w for w, _ in zip(col_widths, headers)) + " |"
    head = "| " + " | ".join(str(h).ljust(w) for h, w in zip(headers, col_widths)) + " |"
    body = ["| " + " | ".join(str(r[i]).ljust(col_widths[i]) for i in range(len(headers))) + " |" for r in rows]
    return "\n".join([head, sep] + body)


def write_reports(audit: dict, cfg) -> None:
    # ── JSON ──────────────────────────────────────────────────────────────────
    json_path = cfg.REPORTS_DIR / "data_audit.json"
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(audit, f, indent=2, default=str)
    logger.info(f"Wrote {json_path}")

    # ── Markdown ─────────────────────────────────────────────────────────────
    md_path = cfg.REPORTS_DIR / "data_inventory.md"
    s = audit["sqlite"]
    c = audit["chromadb"]
    lines = [
        "# Investment Research System — Data Inventory",
        f"\n_Generated: {audit['generated_at']}_\n",
        "---",
        "## File Sources",
        "| Folder | Files |",
        "|---|---|",
        f"| Berkshire Hathaway Letters | 48 PDFs (1977–2024) |",
        f"| Books/cfa_book | {sum(1 for _ in cfg.BOOKS_DIR.glob('cfa_book/*.txt'))} TXT files |",
        f"| Books (EPUB/PDF) | {sum(1 for _ in cfg.BOOKS_DIR.iterdir() if _.suffix.lower() in ('.epub','.pdf'))} files |",
        f"| Kaggle (all datasets) | structured CSVs + ~8.5K price files |",
        f"| Worldbank-data | 4 ZIPs |",
        f"| OIther | 1 XLS (Shiller) |",
        "",
        "---",
        "## SQLite Tables",
        "",
        "### price_history",
        f"- **Total rows:** {s['price_history']['total_rows']:,}",
        "- **By source:**",
    ]
    for src, cnt in s["price_history"]["by_source"].items():
        dr = s["price_history"]["date_ranges"].get(src, {})
        lines.append(f"  - `{src}`: {cnt:,} rows  ({dr.get('min','?')} → {dr.get('max','?')})")

    lines += [
        "",
        "### ticker_metadata",
        f"- **Total rows:** {s['ticker_metadata']['total_rows']:,}",
        "- **By market index:** " + ", ".join(f"{k}: {v}" for k, v in s["ticker_metadata"]["by_index"].items()),
        "",
        "### crypto_prices",
        f"- **Total rows:** {s['crypto_prices']['total_rows']:,}",
        f"- **Unique coins:** {s['crypto_prices']['unique_coins']}",
        f"- **Date range:** {s['crypto_prices']['date_range']['min']} → {s['crypto_prices']['date_range']['max']}",
        "",
        "### financial_news",
        f"- **Total rows:** {s['financial_news']['total_rows']:,}",
        "- **By sentiment:** " + ", ".join(f"{k}: {v}" for k, v in s["financial_news"]["by_sentiment"].items()),
        "",
        "### social_sentiment (Twitter)",
        f"- **Total rows:** {s['social_sentiment']['total_rows']:,}",
        "- **By split:** " + ", ".join(f"{k}: {v}" for k, v in s["social_sentiment"]["by_split"].items()),
        "",
        "### analyst_ratings",
        f"- **Total rows:** {s['analyst_ratings']['total_rows']:,}",
        f"- **Unique stocks:** {s['analyst_ratings']['unique_stocks']}",
        f"- **Date range:** {s['analyst_ratings']['date_range']['min']} → {s['analyst_ratings']['date_range']['max']}",
        "",
        "### tech_employment",
        f"- **Total rows:** {s['tech_employment']['total_rows']:,}",
        f"- **Unique companies:** {s['tech_employment']['unique_companies']}",
        f"- **Year range:** {s['tech_employment']['year_range']['min']} → {s['tech_employment']['year_range']['max']}",
        "",
        "### global_employment_gdp",
        f"- **Total rows:** {s['global_employment_gdp']['total_rows']:,}",
        f"- **Unique countries:** {s['global_employment_gdp']['unique_countries']}",
        f"- **Year range:** {s['global_employment_gdp']['year_range']['min']} → {s['global_employment_gdp']['year_range']['max']}",
        "",
        "### worldbank_indicators",
        f"- **Total rows:** {s['worldbank_indicators']['total_rows']:,}",
        "- **By indicator code:**",
    ]
    for code, cnt in s["worldbank_indicators"]["by_indicator"].items():
        lines.append(f"  - `{code}`: {cnt:,} rows")

    lines += [
        "",
        "### shiller_data",
        f"- **Total rows:** {s['shiller_data']['total_rows']:,}",
        f"- **Date range:** {s['shiller_data']['date_range']['min']} → {s['shiller_data']['date_range']['max']}",
        "",
        "---",
        "## ChromaDB Vector Store",
        f"- **Total vectors:** {c['total_vectors']:,}",
        "- **By source type:**",
    ]
    for st, cnt in c.get("by_source_type", {}).items():
        lines.append(f"  - `{st}`: {cnt:,} chunks")

    lines += [
        "",
        "---",
        "## Coverage Gaps",
    ]
    if audit["coverage_gaps"]:
        for gap in audit["coverage_gaps"]:
            lines.append(f"- **{gap['type']}**: {gap}")
    else:
        lines.append("- No significant gaps detected.")

    lines += [
        "",
        "---",
        "## Ingestion Summary",
        f"- **Success:** {audit['ingestion_summary'].get('success', 0)}",
        f"- **Failed:**  {audit['ingestion_summary'].get('failed', 0)}",
        f"- **Skipped:** {audit['ingestion_summary'].get('skipped', 0)}",
    ]

    if audit["ingestion_failures"]:
        lines += ["", "### Failed Files", "| File | Error |", "|---|---|"]
        for item in audit["ingestion_failures"][:20]:
            lines.append(f"| `{Path(item['file']).name}` | {item['error']} |")
        if len(audit["ingestion_failures"]) > 20:
            lines.append(f"| ... | _{len(audit['ingestion_failures']) - 20} more — see data_audit.json_ |")

    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    logger.info(f"Wrote {md_path}")
