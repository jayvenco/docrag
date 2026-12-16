"""Background indexing worker: extract -> chunk -> store (SQLite + FTS) -> embed -> Qdrant.

Keyword search works as soon as chunks are stored. Embedding is a separate step, so
an unreachable Ollama or Qdrant only delays vector search; the scheduler retries.
"""

from __future__ import annotations

import hashlib
import logging
import queue
import threading
from pathlib import Path

from sqlalchemy import select

from app.config import settings as env
from app.database import SessionLocal
from app.models import Chunk, Document, Source, utcnow
from app.services import settings_store
from app.services.chunking import chunk_segments
from app.services.embeddings import EmbeddingError, embed, probe_dimension
from app.services.extract import ExtractError, extract_bytes, extract_web, fetch_url
from app.services.vectorstore import Qdrant, VectorStoreError

log = logging.getLogger("docrag.ingest")

EMBED_BATCH = 32
SECTIONED_KINDS = ("md", "docx")  # chunk.location holds a heading breadcrumb for these


class ReindexRequired(Exception):
    pass


# Index metadata ----------------------------------------------------------------
def index_state() -> dict:
    current = settings_store.get("embedding_model")
    stored_model = settings_store.get_state("index.embedding_model")
    stored_size = settings_store.get_state("index.vector_size")
    return {
        "embedding_model": current,
        "indexed_model": stored_model,
        "vector_size": stored_size,
        "needs_reindex": (bool(stored_model) and stored_model != current)
        or bool(settings_store.get_state("index.needs_reindex_size")),
    }


def ensure_index() -> Qdrant:
    """Make sure the Qdrant collection matches the configured embedding model."""
    st = index_state()
    if st["needs_reindex"]:
        raise ReindexRequired(f"Embedding model changed from {st['indexed_model']} to {st['embedding_model']}")
    q = Qdrant()
    info = q.collection_info()
    if st["indexed_model"] and info and info.get("vector_size") == st["vector_size"]:
        return q
    size = probe_dimension()
    if st["vector_size"] and info and info.get("vector_size") and size != st["vector_size"]:
        settings_store.set_state("index.needs_reindex_size", size)
        raise ReindexRequired(f"Vector size changed from {st['vector_size']} to {size}")
    q.ensure_collection(size)
    settings_store.set_state("index.embedding_model", st["embedding_model"])
    settings_store.set_state("index.vector_size", size)
    return q


def rebuild_index() -> int:
    """Drop the collection, recreate it for the current model and re-embed all chunks."""
    size = probe_dimension()
    q = Qdrant()
    q.drop_collection()
    q.ensure_collection(size)
    settings_store.set_state("index.embedding_model", settings_store.get("embedding_model"))
    settings_store.set_state("index.vector_size", size)
    settings_store.set_state("index.needs_reindex_size", None)
    with SessionLocal() as db:
        ids = [d.id for d in db.query(Document).filter(Document.status == "indexed").all()]
        db.query(Document).update({Document.embedded: False})
        db.commit()
    for did in ids:
        enqueue(did, "embed")
    return len(ids)


# Reading sources ----------------------------------------------------------------
def read_document_bytes(doc: Document, source: Source | None) -> bytes:
    if doc.storage_path:
        return (env.uploads_dir / doc.storage_path).read_bytes()
    if source is None:
        raise ExtractError("Document has no stored file")
    if source.kind == "folder":
        return Path(doc.source_ref).read_bytes()
    if source.kind == "smb":
        from app.services.sources import smb_read

        return smb_read(source, doc.source_ref)
    raise ExtractError(f"Unknown source kind {source.kind}")


# Worker ----------------------------------------------------------------------
_queue: queue.Queue[tuple[int, str]] = queue.Queue()
_pending: set[tuple[int, str]] = set()
_pending_lock = threading.Lock()
_stop = threading.Event()
_thread: threading.Thread | None = None
_current: dict = {}


def enqueue(doc_id: int, mode: str = "full") -> None:
    key = (doc_id, mode)
    with _pending_lock:
        if key in _pending:
            return
        _pending.add(key)
    _queue.put(key)


def queue_status() -> dict:
    with _pending_lock:
        return {"queued": len(_pending), "current": dict(_current)}


def embedding_text(chunk: Chunk, kind: str) -> str:
    """Text sent to the embedding model: the section heading gives a chunk its context."""
    if kind in SECTIONED_KINDS and chunk.location:
        return f"{chunk.location}\n\n{chunk.text}"
    return chunk.text


def process(doc_id: int, mode: str) -> None:
    """Modes: ``full`` re-extracts, ``sync`` re-extracts only if the content changed, ``embed`` only embeds."""
    if mode in ("full", "sync"):
        if not _extract_and_store(doc_id, skip_unchanged=mode == "sync"):
            _queue_graph(doc_id)
            return
    _embed_document(doc_id)
    _queue_graph(doc_id)


def _queue_graph(doc_id: int) -> None:
    """New or changed chunks of a graph-enabled project go to the knowledge-graph worker."""
    from app.services import graph

    with SessionLocal() as db:
        doc = db.get(Document, doc_id)
        pid = doc.project_id if doc else None
    if pid and graph.is_enabled(pid):
        graph.enqueue(pid)


def _extract_and_store(doc_id: int, skip_unchanged: bool = False) -> bool:
    """Extract, chunk and store a document. Returns True when it should be (re-)embedded."""
    with SessionLocal() as db:
        doc = db.get(Document, doc_id)
        if doc is None:
            return False
        previous_error = doc.error
        doc.status, doc.error = "processing", ""
        db.commit()
        source = db.get(Source, doc.source_id) if doc.source_id else None
        try:
            if doc.kind == "web":
                data, ctype, final = fetch_url(doc.source_ref)
                result = extract_web(data, ctype, final)
                if result.title:
                    doc.filename = result.title[:500]
                doc.size = len(data)
            else:
                data = read_document_bytes(doc, source)
                digest = hashlib.sha256(data).hexdigest()
                if skip_unchanged and digest == doc.sha256 and doc.chunk_count:
                    # Only the timestamp changed (copied, touched, restored): keep chunks and vectors.
                    doc.status, doc.error = "indexed", previous_error
                    db.commit()
                    log.info("unchanged content, kept index for %s", doc.filename)
                    return not doc.embedded
                doc.sha256 = digest
                result = extract_bytes(data, doc.filename, doc.kind)
            chunks = chunk_segments(result.segments, settings_store.get("chunk_size"),
                                    settings_store.get("chunk_overlap"))
            if not chunks:
                raise ExtractError("No text could be extracted")
        except (ExtractError, OSError) as exc:
            doc.status, doc.error, doc.chunk_count = "error", str(exc), 0
            db.query(Chunk).filter(Chunk.document_id == doc.id).delete()
            db.commit()
            _drop_vectors(doc.id)
            log.warning("indexing failed for %s: %s", doc.filename, exc)
            return False
        except Exception as exc:  # parser bugs on odd files must not kill the worker
            log.exception("unexpected error indexing %s", doc.filename)
            doc.status, doc.error = "error", f"Unexpected error: {exc.__class__.__name__}: {exc}"[:500]
            db.commit()
            return False

        db.query(Chunk).filter(Chunk.document_id == doc.id).delete()
        for i, c in enumerate(chunks):
            db.add(Chunk(document_id=doc.id, project_id=doc.project_id, idx=i, text=c.text, page=c.page,
                         char_start=c.char_start, char_end=c.char_end, location=c.location, tokens=c.tokens))
        doc.chunk_count = len(chunks)
        doc.page_count = result.page_count
        doc.status = "indexed"
        doc.embedded = False
        doc.error = result.warning
        doc.indexed_at = utcnow()
        db.commit()
        log.info("extracted %s: %d chunks", doc.filename, len(chunks))
    _drop_vectors(doc_id)
    return True


def _drop_vectors(doc_id: int) -> None:
    try:
        Qdrant().delete_by("document_id", doc_id)
    except VectorStoreError:
        pass


def _embed_document(doc_id: int) -> None:
    with SessionLocal() as db:
        doc = db.get(Document, doc_id)
        if doc is None or doc.status != "indexed":
            return
        chunks = db.execute(select(Chunk).where(Chunk.document_id == doc_id).order_by(Chunk.idx)).scalars().all()
        try:
            q = ensure_index()
            for start in range(0, len(chunks), EMBED_BATCH):
                batch = chunks[start:start + EMBED_BATCH]
                vectors = embed([embedding_text(c, doc.kind) for c in batch])
                q.upsert([{"id": c.id, "vector": v, "payload": {"project_id": c.project_id, "document_id": doc_id}}
                          for c, v in zip(batch, vectors)])
            doc.embedded = True
            if doc.error.startswith("Vector search pending"):
                doc.error = ""
            db.commit()
            log.info("embedded %s (%d chunks)", doc.filename, len(chunks))
        except (EmbeddingError, VectorStoreError, ReindexRequired) as exc:
            doc.embedded = False
            if not doc.error or doc.error.startswith("Vector search pending"):
                doc.error = f"Vector search pending: {exc}"[:500]
            db.commit()
            log.warning("embedding deferred for %s: %s", doc.filename, exc)


def _run() -> None:
    while not _stop.is_set():
        try:
            key = _queue.get(timeout=1)
        except queue.Empty:
            continue
        doc_id, mode = key
        _current.update({"document_id": doc_id, "mode": mode})
        try:
            process(doc_id, mode)
        except Exception:
            log.exception("worker error on document %s", doc_id)
        finally:
            _current.clear()
            with _pending_lock:
                _pending.discard(key)
            _queue.task_done()


def start_worker() -> None:
    global _thread
    if _thread and _thread.is_alive():
        return
    _stop.clear()
    with SessionLocal() as db:
        for doc in db.query(Document).filter(Document.status.in_(("pending", "processing"))).all():
            enqueue(doc.id, "full")
        for doc in db.query(Document).filter(Document.status == "indexed", Document.embedded.is_(False)).all():
            enqueue(doc.id, "embed")
    _thread = threading.Thread(target=_run, name="ingest-worker", daemon=True)
    _thread.start()


def stop_worker(timeout: float = 10) -> None:
    _stop.set()
    if _thread:
        _thread.join(timeout)


def retry_unembedded() -> int:
    if index_state()["needs_reindex"]:
        return 0
    with SessionLocal() as db:
        ids = [d.id for d in db.query(Document).filter(Document.status == "indexed",
                                                       Document.embedded.is_(False)).all()]
    for did in ids:
        enqueue(did, "embed")
    return len(ids)


def drain(timeout: float = 30) -> None:
    """Process the queue synchronously (used by tests)."""
    import time

    end = time.time() + timeout
    while time.time() < end:
        try:
            key = _queue.get_nowait()
        except queue.Empty:
            return
        try:
            process(*key)
        finally:
            with _pending_lock:
                _pending.discard(key)
            _queue.task_done()
