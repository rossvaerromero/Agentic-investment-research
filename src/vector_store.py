import hashlib
import logging
from pathlib import Path
from typing import Generator

import chromadb
from chromadb.utils import embedding_functions

logger = logging.getLogger(__name__)


def get_collection(chroma_dir: Path, collection_name: str, model_name: str):
    client = chromadb.PersistentClient(path=str(chroma_dir))
    ef = embedding_functions.SentenceTransformerEmbeddingFunction(model_name=model_name)
    collection = client.get_or_create_collection(
        name=collection_name,
        embedding_function=ef,
        metadata={"hnsw:space": "cosine"},
    )
    logger.info(f"ChromaDB collection '{collection_name}' ready — {collection.count()} existing vectors")
    return collection


def chunk_text(text: str, size: int = 1_000, overlap: int = 200) -> list[str]:
    if not text or not text.strip():
        return []
    chunks = []
    start = 0
    while start < len(text):
        end = start + size
        chunks.append(text[start:end])
        start += size - overlap
    return [c for c in chunks if c.strip()]


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def add_chunks(
    collection,
    chunks: list[str],
    metadatas: list[dict],
    ids: list[str],
    batch_size: int = 64,
) -> int:
    added = 0
    for i in range(0, len(chunks), batch_size):
        batch_chunks = chunks[i : i + batch_size]
        batch_meta   = metadatas[i : i + batch_size]
        batch_ids    = ids[i : i + batch_size]
        try:
            collection.upsert(documents=batch_chunks, metadatas=batch_meta, ids=batch_ids)
            added += len(batch_chunks)
        except Exception as e:
            logger.error(f"ChromaDB upsert error at batch {i}: {e}")
    return added
