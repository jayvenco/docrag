"""Hybrid retrieval: SQLite FTS5 (BM25 keywords) + Qdrant (vectors), fused with RRF."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from sqlalchemy import text

from app.database import SessionLocal
from app.models import Chunk, Document
from app.services.embeddings import EmbeddingError, embed
from app.services.vectorstore import Qdrant, VectorStoreError

log = logging.getLogger("docrag.search")
RRF_K = 60
_WORD = re.compile(r"\w+", re.UNICODE)
STOPWORDS = {"the", "a", "an", "and", "or", "of", "to", "in", "is", "are", "was", "what", "which", "who", "how",
             "for", "on", "with", "does", "do", "it", "this", "that", "be", "by", "as", "at", "from", "about"}


@dataclass
class Hit:
    chunk_id: int
    score: float
    keyword_rank: int | None = None
    vector_rank: int | None = None


@dataclass
class SearchResult:
    hits: list[dict] = field(default_factory=list)
    mode: str = "hybrid"  # hybrid | keyword | vector
    warning: str = ""


def fts_query(q: str) -> str:
    words = [w for w in _WORD.findall(q.lower()) if len(w) > 1]
    keep = [w for w in words if w not in STOPWORDS] or words
    return " OR ".join(f'"{w}"' for w in keep[:24])


def keyword_search(project_id: int, q: str, limit: int = 20) -> list[int]:
    match = fts_query(q)
    if not match:
        return []
    with SessionLocal() as db:
        rows = db.execute(text(
            "SELECT c.id FROM chunks_fts f JOIN chunks c ON c.id = f.rowid "
            "WHERE chunks_fts MATCH :m AND c.project_id = :p ORDER BY bm25(chunks_fts) LIMIT :n"),
            {"m": match, "p": project_id, "n": limit}).all()
    return [r[0] for r in rows]


def vector_search(project_id: int, q: str, limit: int = 20) -> list[int]:
    vec = embed([q], kind="query", timeout=30)[0]
    return [cid for cid, _ in Qdrant().search(vec, project_id, limit)]


def hybrid_search(project_id: int, q: str, top_k: int = 6) -> SearchResult:
    res = SearchResult()
    pool = max(20, top_k * 3)
    kw = keyword_search(project_id, q, pool)
    try:
        vec = vector_search(project_id, q, pool)
    except (EmbeddingError, VectorStoreError) as exc:
        vec = []
        res.mode = "keyword"
        res.warning = f"Vector search unavailable, using keyword search only. {exc}"
        log.warning("vector search unavailable: %s", exc)
    if res.mode == "hybrid" and not kw:
        res.mode = "vector"

    fused: dict[int, Hit] = {}
    for rank, cid in enumerate(kw):
        h = fused.setdefault(cid, Hit(cid, 0.0))
        h.score += 1.0 / (RRF_K + rank + 1)
        h.keyword_rank = rank + 1
    for rank, cid in enumerate(vec):
        h = fused.setdefault(cid, Hit(cid, 0.0))
        h.score += 1.0 / (RRF_K + rank + 1)
        h.vector_rank = rank + 1
    ranked = sorted(fused.values(), key=lambda h: h.score, reverse=True)[:top_k]
    if not ranked:
        return res
    res.hits = load_hits(ranked)
    return res


def load_hits(ranked: list[Hit], start: int = 1) -> list[dict]:
    """Turn ranked chunk ids into source dicts (numbered from ``start``)."""
    out: list[dict] = []
    with SessionLocal() as db:
        chunks = {c.id: c for c in db.query(Chunk).filter(Chunk.id.in_([h.chunk_id for h in ranked])).all()}
        docs = {d.id: d for d in db.query(Document).filter(
            Document.id.in_({c.document_id for c in chunks.values()})).all()}
    for h in ranked:
        c = chunks.get(h.chunk_id)
        if c is None:
            continue
        d = docs.get(c.document_id)
        out.append({
            "n": start + len(out),
            "chunk_id": c.id,
            "document_id": c.document_id,
            "filename": d.filename if d else "?",
            "kind": d.kind if d else "",
            "url": d.source_ref if d and d.kind == "web" else "",
            "page": c.page,
            "location": c.location,
            "chunk_index": c.idx,
            "text": c.text,
            "score": round(h.score, 5),
            "keyword_rank": h.keyword_rank,
            "vector_rank": h.vector_rank,
        })
    return out
