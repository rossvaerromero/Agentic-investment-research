"""
Ingests unstructured documents into ChromaDB:
  - Berkshire Hathaway Letters (PDF) → source_type='berkshire_letter'
  - Investment books (EPUB, PDF)     → source_type='investment_book'
  - CFA / Schweser material (TXT)    → source_type='cfa_material' or 'schweser_notes'

Deduplication: SHA-256 hash per file — exact duplicate files are skipped.
Chunking: 1,000 characters with 200-character overlap.
"""
import logging
import re
from pathlib import Path

from tqdm import tqdm

from src.database import log_failure, log_skipped, log_success
from src.vector_store import add_chunks, chunk_text, file_sha256

logger = logging.getLogger(__name__)


# ── Text extractors ────────────────────────────────────────────────────────────

def _extract_pdf(path: Path) -> str:
    from pypdf import PdfReader
    reader = PdfReader(str(path))
    pages = []
    for page in reader.pages:
        try:
            pages.append(page.extract_text() or "")
        except Exception as e:
            logger.debug(f"PDF page extraction error in {path.name}: {e}")
    return "\n".join(pages)


def _extract_epub(path: Path) -> str:
    import ebooklib
    from ebooklib import epub
    from bs4 import BeautifulSoup

    book = epub.read_epub(str(path), options={"ignore_ncx": True})
    parts = []
    for item in book.get_items_of_type(ebooklib.ITEM_DOCUMENT):
        try:
            html = item.get_content().decode("utf-8", errors="replace")
            soup = BeautifulSoup(html, "lxml")
            parts.append(soup.get_text(separator=" ", strip=True))
        except Exception as e:
            logger.debug(f"EPUB item extraction error in {path.name}: {e}")
    return "\n".join(parts)


def _extract_txt(path: Path) -> str:
    for enc in ("utf-8", "latin-1", "cp1252"):
        try:
            return path.read_text(encoding=enc)
        except UnicodeDecodeError:
            continue
    return path.read_text(errors="replace")


def _extract_text(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".pdf":
        return _extract_pdf(path)
    if ext == ".epub":
        return _extract_epub(path)
    if ext == ".txt":
        return _extract_txt(path)
    raise ValueError(f"Unsupported file type: {ext}")


# ── Metadata helpers ───────────────────────────────────────────────────────────

def _year_from_filename(name: str) -> int | None:
    match = re.search(r"(19|20)\d{2}", name)
    return int(match.group()) if match else None


def _source_type_for_book(path: Path) -> str:
    name = path.name.lower()
    if "schweser" in name:
        return "schweser_notes"
    if "cfa" in name or "wiley" in name:
        return "cfa_material"
    return "investment_book"


def _author_for_book(path: Path) -> str:
    name = path.name.lower()
    if "buffett" in name or "berkshire" in name or "chairman" in name:
        return "Warren Buffett"
    if "graham" in name or "security analysis" in name or "inversor" in name:
        return "Benjamin Graham"
    if "dalio" in name or "bridgewater" in name or "principles" in name:
        return "Ray Dalio"
    if "schweser" in name:
        return "Kaplan Schweser"
    if "cfa" in name or "wiley" in name:
        return "CFA Institute"
    return "Unknown"


# ── Core ingestion function ────────────────────────────────────────────────────

def _ingest_file(
    path: Path,
    collection,
    conn,
    seen_hashes: set,
    chunk_size: int,
    chunk_overlap: int,
    chroma_batch: int,
    metadata_overrides: dict | None = None,
) -> int:
    file_hash = file_sha256(path)
    if file_hash in seen_hashes:
        log_skipped(conn, str(path), "duplicate content (same SHA-256)")
        logger.debug(f"Skipping duplicate: {path.name}")
        return 0
    seen_hashes.add(file_hash)

    try:
        text = _extract_text(path)
    except Exception as e:
        logger.error(f"Text extraction failed for {path.name}: {e}")
        log_failure(conn, str(path), "chromadb", str(e))
        return 0

    chunks = chunk_text(text, size=chunk_size, overlap=chunk_overlap)
    if not chunks:
        log_skipped(conn, str(path), "no text extracted")
        return 0

    base_meta = {
        "source_type": _source_type_for_book(path),
        "title":       path.stem,
        "author":      _author_for_book(path),
        "year":        _year_from_filename(path.name) or 0,
        "file_path":   str(path),
    }
    if metadata_overrides:
        base_meta.update(metadata_overrides)

    file_id = re.sub(r"[^a-zA-Z0-9_-]", "_", path.stem)[:60]
    ids      = [f"{file_id}_{i}" for i in range(len(chunks))]
    metas    = [{**base_meta, "chunk_index": i} for i in range(len(chunks))]

    added = add_chunks(collection, chunks, metas, ids, batch_size=chroma_batch)
    log_success(conn, str(path), "chromadb", added)
    return added


# ── Public entry point ─────────────────────────────────────────────────────────

def run(conn, collection, cfg) -> None:
    logger.info("=== Document Ingestion → ChromaDB ===")
    seen_hashes: set[str] = set()
    total_chunks = 0

    kw = dict(
        collection=collection,
        conn=conn,
        seen_hashes=seen_hashes,
        chunk_size=cfg.CHUNK_SIZE,
        chunk_overlap=cfg.CHUNK_OVERLAP,
        chroma_batch=cfg.CHROMA_BATCH_SIZE,
    )

    # 1. Berkshire Hathaway Letters
    bh_files = sorted(cfg.BH_LETTERS_DIR.glob("*.pdf"))
    logger.info(f"Berkshire letters: {len(bh_files)} PDFs")
    for path in tqdm(bh_files, desc="  berkshire_letters", unit="file"):
        year = _year_from_filename(path.name)
        added = _ingest_file(
            path, **kw,
            metadata_overrides={
                "source_type": "berkshire_letter",
                "author":      "Warren Buffett",
                "year":        year or 0,
            },
        )
        total_chunks += added

    # 2. Investment books — EPUBs and PDFs directly in Books/
    book_files = sorted(
        [p for p in cfg.BOOKS_DIR.iterdir() if p.suffix.lower() in (".pdf", ".epub")]
    )
    logger.info(f"Investment books: {len(book_files)} files")
    for path in tqdm(book_files, desc="  investment_books", unit="file"):
        added = _ingest_file(path, **kw, metadata_overrides={"source_type": "investment_book"})
        total_chunks += added

    # 3. CFA / Schweser TXT files
    cfa_files = sorted(cfg.BOOKS_DIR.glob("cfa_book/*.txt"))
    logger.info(f"CFA/Schweser texts: {len(cfa_files)} TXT files")
    for path in tqdm(cfa_files, desc="  cfa_material", unit="file"):
        added = _ingest_file(path, **kw)
        total_chunks += added

    logger.info(f"Documents total: {total_chunks:,} chunks added to ChromaDB")
