"""Knowledge graph: entities and relationships extracted from chunks by an LLM (ideas from LightRAG).

Indexing
    Every chunk of a project with ``graph_enabled`` is sent once to the extraction model, which
    returns entities (name, type, description) and relationships (source, target, keywords,
    description, strength) as JSON. Entities are merged per project by a normalised name; every
    description is stored per mention (per chunk), so deleting or re-indexing a document removes
    exactly its contribution through ON DELETE CASCADE. Results are cached by a hash of the
    chunk text and model, so re-indexing unchanged text costs no model calls. A dedicated
    background thread does the work, chunk by chunk and resumable, so slow local models never
    block normal indexing.

Querying (modes, as in LightRAG)
    ``naive``  text chunks only (hybrid search, the classic DocRag behaviour)
    ``local``  entities: those mentioned in the best chunks plus name matches on the question,
               with their 1-hop relationships - good for questions about specific things
    ``global`` relationships: keyword/description matches plus those around the best chunks -
               good for themes and connections across documents
    ``mix``    chunks + local + global (default when the graph is on)
    Graph context is put in front of the numbered sources, and chunks that support the top
    entities/relationships are added as extra numbered sources, so every claim stays citable.
"""

from __future__ import annotations

import hashlib
import json
import logging
import queue
import re
import threading
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from sqlalchemy import func, select, text

from app.database import SessionLocal
from app.models import (
    Chunk,
    Document,
    GraphCache,
    GraphChunkState,
    GraphEntity,
    GraphMention,
    GraphRelation,
    GraphRelationMention,
    Project,
)
from app.services import settings_store
from app.services.chunking import estimate_tokens
from app.services.llm import LLMError, complete, resolve
from app.services.search import fts_query

log = logging.getLogger("docrag.graph")

PROMPT_VERSION = "g1"
MODES = ("naive", "local", "global", "mix")
ENTITY_TYPES = ("person", "organization", "location", "event", "product", "concept", "date", "document", "other")
MAX_ENTITIES_PER_CHUNK = 25
MAX_RELATIONS_PER_CHUNK = 30

EXTRACT_PROMPT = f"""You extract a knowledge graph from a text passage.
Return JSON only, exactly in this shape:
{{"entities": [{{"name": "...", "type": "...", "description": "..."}}],
 "relations": [{{"source": "...", "target": "...", "keywords": "...", "description": "...", "strength": 1-10}}]}}
Rules:
- entities: the important named things in the passage. type is one of: {", ".join(ENTITY_TYPES)}.
- Use the name as written in the passage (keep its language and capitalisation); no pronouns.
- description: one sentence with what the passage says about the entity.
- relations: clearly stated connections between two of the listed entities. keywords: 1-4 short words for the
  kind of connection (e.g. "employment, contract"). description: one sentence. strength: 1 (weak) to 10 (strong).
- Write descriptions in the language of the passage. At most {MAX_ENTITIES_PER_CHUNK} entities.
- If there is nothing meaningful, return {{"entities": [], "relations": []}}."""


# Helpers ---------------------------------------------------------------------------------------
def normalise(name: str) -> str:
    name = unicodedata.normalize("NFKC", name).casefold()
    name = re.sub(r"^(the|de|het|een|a|an|le|la|der|die|das)\s+", "", name.strip())
    name = re.sub(r"[\s\-_./,;:'\"`’()\[\]]+", " ", name)
    return name.strip()[:200]


def _clip(s, n: int) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()[:n]


def parse_extraction(raw: str) -> dict:
    """Tolerant JSON parsing of the model reply. Raises ValueError when nothing usable is found."""
    raw = re.sub(r"<think>.*?</think>", "", raw, flags=re.S)
    raw = re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.M)
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("no JSON object in the reply")
    data = json.loads(raw[start:end + 1])
    if not isinstance(data, dict):
        raise ValueError("reply is not an object")
    entities, seen = [], set()
    for e in data.get("entities") or []:
        if not isinstance(e, dict):
            continue
        name = _clip(e.get("name"), 200)
        key = normalise(name)
        if not key or len(key) < 2 or key in seen:
            continue
        seen.add(key)
        etype = _clip(e.get("type"), 32).lower() or "other"
        entities.append({"name": name, "type": etype if etype in ENTITY_TYPES else "other",
                         "description": _clip(e.get("description"), 600)})
    relations = []
    for r in data.get("relations") or data.get("relationships") or []:
        if not isinstance(r, dict):
            continue
        src, tgt = _clip(r.get("source"), 200), _clip(r.get("target"), 200)
        if not normalise(src) or not normalise(tgt) or normalise(src) == normalise(tgt):
            continue
        try:
            strength = max(1.0, min(10.0, float(r.get("strength") or 5)))
        except (TypeError, ValueError):
            strength = 5.0
        kw = r.get("keywords")
        relations.append({"source": src, "target": tgt,
                          "keywords": _clip(", ".join(kw) if isinstance(kw, list) else kw, 300),
                          "description": _clip(r.get("description"), 600), "strength": strength})
    return {"entities": entities[:MAX_ENTITIES_PER_CHUNK], "relations": relations[:MAX_RELATIONS_PER_CHUNK]}


def extraction_model() -> tuple[str, str]:
    return resolve(settings_store.get("graph_provider") or None, settings_store.get("graph_model") or None)


def extract_chunk(chunk_text: str, location: str = "") -> dict:
    """Entities and relations for one chunk, from the cache or the extraction model."""
    provider, model = extraction_model()
    key = hashlib.sha256(f"{PROMPT_VERSION}|{provider}|{model}|{location}|{chunk_text}".encode()).hexdigest()
    with SessionLocal() as db:
        hit = db.get(GraphCache, key)
        if hit is not None:
            return hit.result
    passage = f"Section: {location}\n\n{chunk_text}" if location else chunk_text
    raw = complete(EXTRACT_PROMPT, [{"role": "user", "content": f"Passage:\n\n{passage}\n\nJSON:"}],
                   provider=provider, model=model, temperature=0.0, max_tokens=2500)
    try:
        result = parse_extraction(raw)
    except ValueError:  # one retry: small local models sometimes break the JSON
        raw = complete(EXTRACT_PROMPT, [{"role": "user", "content": f"Passage:\n\n{passage}\n\nJSON:"},
                                        {"role": "assistant", "content": raw[:2000]},
                                        {"role": "user", "content": "That was not valid JSON. Reply with the JSON "
                                                                    "object only."}],
                       provider=provider, model=model, temperature=0.0, max_tokens=2500)
        result = parse_extraction(raw)
    with SessionLocal() as db:
        if db.get(GraphCache, key) is None:
            db.add(GraphCache(key=key, result=result))
            db.commit()
    return result


def store_extraction(db, project_id: int, chunk_id: int, result: dict) -> None:
    """Merge one chunk's extraction into the project graph (caller commits)."""
    db.query(GraphMention).filter(GraphMention.chunk_id == chunk_id).delete()
    db.query(GraphRelationMention).filter(GraphRelationMention.chunk_id == chunk_id).delete()
    ids: dict[str, int] = {}

    def entity(name: str, etype: str = "other") -> int:
        key = normalise(name)
        if key in ids:
            return ids[key]
        ent = db.query(GraphEntity).filter(GraphEntity.project_id == project_id, GraphEntity.key == key).first()
        if ent is None:
            ent = GraphEntity(project_id=project_id, key=key, name=name, type=etype)
            db.add(ent)
            db.flush()
        elif ent.type == "other" and etype != "other":
            ent.type = etype
        ids[key] = ent.id
        return ent.id

    for e in result.get("entities", []):
        db.add(GraphMention(entity_id=entity(e["name"], e["type"]), chunk_id=chunk_id, description=e["description"]))
    for r in result.get("relations", []):
        a, b = entity(r["source"]), entity(r["target"])
        if a == b:
            continue
        src, tgt = min(a, b), max(a, b)  # undirected
        rel = db.query(GraphRelation).filter(GraphRelation.project_id == project_id, GraphRelation.src_id == src,
                                             GraphRelation.tgt_id == tgt).first()
        if rel is None:
            rel = GraphRelation(project_id=project_id, src_id=src, tgt_id=tgt)
            db.add(rel)
            db.flush()
        db.add(GraphRelationMention(relation_id=rel.id, chunk_id=chunk_id, keywords=r["keywords"],
                                    description=r["description"], strength=r["strength"]))


def prune(project_id: int) -> None:
    """Remove relations and entities that no chunk mentions any more (after deletes/re-indexing)."""
    with SessionLocal() as db:
        db.execute(text("DELETE FROM graph_relations WHERE project_id = :p AND id NOT IN "
                        "(SELECT relation_id FROM graph_relation_mentions)"), {"p": project_id})
        db.execute(text("DELETE FROM graph_entities WHERE project_id = :p AND id NOT IN "
                        "(SELECT entity_id FROM graph_mentions) AND id NOT IN (SELECT src_id FROM graph_relations) "
                        "AND id NOT IN (SELECT tgt_id FROM graph_relations)"), {"p": project_id})
        db.commit()


def clear(project_id: int) -> None:
    with SessionLocal() as db:
        db.query(GraphChunkState).filter(GraphChunkState.project_id == project_id).delete()
        db.query(GraphEntity).filter(GraphEntity.project_id == project_id).delete()  # cascades
        db.commit()


# Worker ----------------------------------------------------------------------------------------
_queue: queue.Queue[int] = queue.Queue()
_pending: set[int] = set()
_lock = threading.Lock()
_stop = threading.Event()
_thread: threading.Thread | None = None
_current: dict = {}
_last_error: dict[int, str] = {}  # project -> last "model unavailable" error


def enqueue(project_id: int) -> None:
    with _lock:
        if project_id in _pending:
            return
        _pending.add(project_id)
    _queue.put(project_id)


def is_enabled(project_id: int) -> bool:
    with SessionLocal() as db:
        p = db.get(Project, project_id)
        return bool(p and p.graph_enabled)


def _todo(project_id: int, limit: int = 20, retry_failed: bool = False) -> list[tuple[int, str, str]]:
    with SessionLocal() as db:
        q = (select(Chunk.id, Chunk.text, Chunk.location)
             .join(Document, Document.id == Chunk.document_id)
             .outerjoin(GraphChunkState, GraphChunkState.chunk_id == Chunk.id)
             .where(Chunk.project_id == project_id, Document.status == "indexed"))
        q = q.where((GraphChunkState.chunk_id.is_(None)) | (GraphChunkState.ok.is_(False))) if retry_failed \
            else q.where(GraphChunkState.chunk_id.is_(None))
        return [tuple(r) for r in db.execute(q.order_by(Chunk.document_id, Chunk.idx).limit(limit)).all()]


def build(project_id: int, retry_failed: bool = False, stop: threading.Event | None = None) -> int:
    """Extract every chunk of the project that has not been processed yet. Returns chunks processed."""
    done = 0
    failures_in_row = 0
    retried: set[int] = set()
    while not (stop and stop.is_set()) and is_enabled(project_id):
        batch = [c for c in _todo(project_id, retry_failed=retry_failed) if c[0] not in retried]
        if not batch:
            break
        for chunk_id, body, location in batch:
            if stop and stop.is_set():
                break
            _current.update(project_id=project_id, chunk_id=chunk_id)
            retried.add(chunk_id)
            try:
                result, error = extract_chunk(body, location), ""
                failures_in_row = 0
            except LLMError as exc:  # model unreachable/timeout: leave the chunk for a later run
                failures_in_row += 1
                _last_error[project_id] = str(exc)[:300]
                log.warning("graph extraction failed for chunk %s: %s", chunk_id, exc)
                if failures_in_row >= 3:
                    log.warning("graph build for project %s paused: model unavailable", project_id)
                    break
                continue
            except ValueError as exc:  # unusable reply for this chunk: mark it failed
                result, error = None, f"Unusable model reply: {exc}"[:300]
                log.warning("graph extraction gave no usable JSON for chunk %s: %s", chunk_id, exc)
            _last_error.pop(project_id, None)
            with SessionLocal() as db:
                if db.get(Chunk, chunk_id) is None:  # re-indexed meanwhile
                    continue
                if result is not None:
                    store_extraction(db, project_id, chunk_id, result)
                state = db.get(GraphChunkState, chunk_id) or GraphChunkState(chunk_id=chunk_id, project_id=project_id)
                state.ok, state.error = result is not None, error
                db.merge(state)
                db.commit()
            done += 1
        if failures_in_row >= 3:
            break
    prune(project_id)
    return done


def _run() -> None:
    while not _stop.is_set():
        try:
            pid = _queue.get(timeout=1)
        except queue.Empty:
            continue
        try:
            build(pid, stop=_stop)
        except Exception:
            log.exception("graph worker error on project %s", pid)
        finally:
            _current.clear()
            with _lock:
                _pending.discard(pid)
            _queue.task_done()


def start_worker() -> None:
    global _thread
    if _thread and _thread.is_alive():
        return
    _stop.clear()
    resume_all()
    _thread = threading.Thread(target=_run, name="graph-worker", daemon=True)
    _thread.start()


def stop_worker(timeout: float = 10) -> None:
    _stop.set()
    if _thread:
        _thread.join(timeout)


def resume_all() -> None:
    """Queue every graph-enabled project with unprocessed chunks (startup and scheduler)."""
    with SessionLocal() as db:
        pids = [p.id for p in db.query(Project).filter(Project.graph_enabled.is_(True)).all()]
    for pid in pids:
        if _todo(pid, limit=1):
            enqueue(pid)
        else:
            prune(pid)  # documents may have been deleted


def drain() -> None:
    """Process the queue synchronously (tests)."""
    while True:
        try:
            pid = _queue.get_nowait()
        except queue.Empty:
            return
        try:
            build(pid)
        finally:
            with _lock:
                _pending.discard(pid)
            _queue.task_done()


def status(project_id: int) -> dict:
    with SessionLocal() as db:
        p = db.get(Project, project_id)
        total = db.execute(select(func.count(Chunk.id)).join(Document, Document.id == Chunk.document_id)
                           .where(Chunk.project_id == project_id, Document.status == "indexed")).scalar() or 0
        ok = db.query(func.count(GraphChunkState.chunk_id)).filter(GraphChunkState.project_id == project_id,
                                                                   GraphChunkState.ok.is_(True)).scalar() or 0
        failed = db.query(func.count(GraphChunkState.chunk_id)).filter(GraphChunkState.project_id == project_id,
                                                                       GraphChunkState.ok.is_(False)).scalar() or 0
        last_error = db.query(GraphChunkState.error).filter(GraphChunkState.project_id == project_id,
                                                            GraphChunkState.ok.is_(False)).limit(1).scalar() or ""
        entities = db.query(func.count(GraphEntity.id)).filter(GraphEntity.project_id == project_id).scalar() or 0
        relations = db.query(func.count(GraphRelation.id)).filter(
            GraphRelation.project_id == project_id).scalar() or 0
    try:
        provider, model = extraction_model()
    except LLMError:
        provider, model = "", ""
    with _lock:
        queued = project_id in _pending
    return {"enabled": bool(p and p.graph_enabled), "query_mode": effective_mode(p) if p else "naive",
            "chunks": total, "processed": ok, "failed": failed, "remaining": max(0, total - ok - failed),
            "last_error": _last_error.get(project_id) or last_error, "entities": entities, "relations": relations,
            "running": _current.get("project_id") == project_id, "queued": queued,
            "provider": provider, "model": model}


def effective_mode(project: Project, requested: str | None = None) -> str:
    if requested in MODES:
        mode = requested
    elif project.query_mode in MODES:
        mode = project.query_mode
    else:
        mode = "mix" if project.graph_enabled else "naive"
    return mode if project.graph_enabled or mode == "naive" else "naive"


# Querying --------------------------------------------------------------------------------------
@dataclass
class GraphContext:
    entities: list[dict] = field(default_factory=list)
    relations: list[dict] = field(default_factory=list)
    chunk_ids: list[int] = field(default_factory=list)  # supporting chunks, best first

    def text(self, budget_tokens: int) -> str:
        lines, used = [], 0
        if self.entities:
            lines.append("Entities:")
            for e in self.entities:
                line = f"- {e['name']} ({e['type']}): {e['description']}"
                used += estimate_tokens(line)
                if used > budget_tokens:
                    break
                lines.append(line)
        if self.relations and used <= budget_tokens:
            lines.append("Relationships:")
            for r in self.relations:
                kw = f" [{r['keywords']}]" if r["keywords"] else ""
                line = f"- {r['source']} — {r['target']}{kw}: {r['description']}"
                used += estimate_tokens(line)
                if used > budget_tokens:
                    break
                lines.append(line)
        return "\n".join(lines)

    def summary(self) -> dict:
        return {"entities": [{"id": e["id"], "name": e["name"], "type": e["type"]} for e in self.entities],
                "relations": [{"id": r["id"], "source": r["source"], "target": r["target"]} for r in self.relations]}


def _descriptions(rows, limit: int = 3, max_chars: int = 500) -> str:
    out, seen = [], set()
    for d in rows:
        d = (d or "").strip()
        if d and d.lower() not in seen:
            seen.add(d.lower())
            out.append(d)
        if len(out) >= limit:
            break
    return " ".join(out)[:max_chars]


def query_graph(project_id: int, question: str, seed_chunk_ids: list[int], mode: str,
                max_entities: int = 12, max_relations: int = 14) -> GraphContext:
    ctx = GraphContext()
    if mode == "naive":
        return ctx
    match = fts_query(question)
    with SessionLocal() as db:
        ent_score: Counter[int] = Counter()
        rel_score: Counter[int] = Counter()
        # entities mentioned in the best chunks (rank-weighted)
        if seed_chunk_ids:
            rank = {cid: i for i, cid in enumerate(seed_chunk_ids)}
            for eid, cid in db.execute(select(GraphMention.entity_id, GraphMention.chunk_id)
                                       .where(GraphMention.chunk_id.in_(seed_chunk_ids))).all():
                ent_score[eid] += 1.0 / (1 + rank[cid])
            for rid, cid in db.execute(select(GraphRelationMention.relation_id, GraphRelationMention.chunk_id)
                                       .where(GraphRelationMention.chunk_id.in_(seed_chunk_ids))).all():
                rel_score[rid] += 1.0 / (1 + rank[cid])
        if match and mode in ("local", "mix"):
            rows = db.execute(text("SELECT e.id FROM graph_entities_fts f JOIN graph_entities e ON e.id = f.rowid "
                                   "WHERE graph_entities_fts MATCH :m AND e.project_id = :p "
                                   "AND e.id IN (SELECT entity_id FROM graph_mentions) "
                                   "ORDER BY bm25(graph_entities_fts) LIMIT 20"), {"m": match, "p": project_id}).all()
            for i, (eid,) in enumerate(rows):
                ent_score[eid] += 1.5 / (1 + i)
        if match and mode in ("global", "mix"):
            rows = db.execute(text("SELECT m.relation_id FROM graph_rel_fts f "
                                   "JOIN graph_relation_mentions m ON m.id = f.rowid "
                                   "JOIN graph_relations r ON r.id = m.relation_id "
                                   "WHERE graph_rel_fts MATCH :m AND r.project_id = :p "
                                   "ORDER BY bm25(graph_rel_fts) LIMIT 30"), {"m": match, "p": project_id}).all()
            for i, (rid,) in enumerate(rows):
                rel_score[rid] += 1.5 / (1 + i)

        # local: top entities and their strongest neighbourhood
        top_entities = [eid for eid, _ in ent_score.most_common(max_entities)]
        if mode in ("local", "mix") and top_entities:
            for rid, strength in db.execute(
                    select(GraphRelation.id, func.sum(GraphRelationMention.strength))
                    .join(GraphRelationMention, GraphRelationMention.relation_id == GraphRelation.id)
                    .where(GraphRelation.project_id == project_id,
                           (GraphRelation.src_id.in_(top_entities)) | (GraphRelation.tgt_id.in_(top_entities)))
                    .group_by(GraphRelation.id)).all():
                rel_score[rid] += 0.05 * min(float(strength or 0), 20.0)
        top_relations = [rid for rid, _ in rel_score.most_common(max_relations)]
        if mode == "global":
            # entities only as endpoints of the selected relationships
            ent_score = Counter()
        relations = {r.id: r for r in db.query(GraphRelation).filter(GraphRelation.id.in_(top_relations)).all()}
        for r in relations.values():
            for eid in (r.src_id, r.tgt_id):
                if eid not in ent_score:
                    ent_score[eid] = 0.001
        if mode != "global":
            top_entities = [eid for eid, _ in ent_score.most_common(max_entities)]
        else:
            top_entities = list(ent_score)[: max_entities * 2]
        entities = {e.id: e for e in db.query(GraphEntity).filter(GraphEntity.id.in_(
            top_entities + [x for r in relations.values() for x in (r.src_id, r.tgt_id)])).all()}

        ent_desc: dict[int, list[str]] = defaultdict(list)
        ent_chunks: Counter[int] = Counter()
        for eid, desc, cid in db.execute(select(GraphMention.entity_id, GraphMention.description, GraphMention.chunk_id)
                                         .where(GraphMention.entity_id.in_(top_entities))
                                         .order_by(GraphMention.id)).all():
            ent_desc[eid].append(desc)
            ent_chunks[cid] += ent_score.get(eid, 0)
        rel_info: dict[int, dict] = defaultdict(lambda: {"desc": [], "kw": []})
        for rid, kw, desc, cid, strength in db.execute(
                select(GraphRelationMention.relation_id, GraphRelationMention.keywords,
                       GraphRelationMention.description, GraphRelationMention.chunk_id,
                       GraphRelationMention.strength)
                .where(GraphRelationMention.relation_id.in_(top_relations))
                .order_by(GraphRelationMention.strength.desc())).all():
            rel_info[rid]["desc"].append(desc)
            rel_info[rid]["kw"].append(kw)
            ent_chunks[cid] += rel_score.get(rid, 0) * (strength or 1) / 10

    for eid in top_entities:
        e = entities.get(eid)
        if e is not None:
            ctx.entities.append({"id": e.id, "name": e.name, "type": e.type,
                                 "description": _descriptions(ent_desc.get(eid, []))})
    for rid in top_relations:
        r = relations.get(rid)
        if r is None or r.src_id not in entities or r.tgt_id not in entities:
            continue
        kws = ", ".join(dict.fromkeys(k.strip() for kw in rel_info[rid]["kw"] for k in kw.split(",") if k.strip()))
        ctx.relations.append({"id": r.id, "source": entities[r.src_id].name, "target": entities[r.tgt_id].name,
                              "keywords": kws[:120], "description": _descriptions(rel_info[rid]["desc"], 2, 400)})
    ctx.chunk_ids = [cid for cid, _ in ent_chunks.most_common() if cid not in seed_chunk_ids]
    return ctx


# Exploring -------------------------------------------------------------------------------------
def overview(project_id: int, q: str = "", limit: int = 120) -> dict:
    """Nodes and edges for the graph view: the best connected entities, or those matching ``q``."""
    limit = max(10, min(limit, 400))
    with SessionLocal() as db:
        degree = dict(db.execute(text(
            "SELECT e.id, (SELECT COUNT(*) FROM graph_mentions m WHERE m.entity_id = e.id) + "
            "(SELECT COUNT(*) FROM graph_relations r WHERE r.src_id = e.id OR r.tgt_id = e.id) "
            "FROM graph_entities e WHERE e.project_id = :p"), {"p": project_id}).all())
        if q.strip():
            match = fts_query(q)
            seeds = [r[0] for r in db.execute(text(
                "SELECT e.id FROM graph_entities_fts f JOIN graph_entities e ON e.id = f.rowid "
                "WHERE graph_entities_fts MATCH :m AND e.project_id = :p ORDER BY bm25(graph_entities_fts) "
                "LIMIT 30"), {"m": match, "p": project_id}).all()] if match else []
            ids = set(seeds)
            for s, t in db.execute(select(GraphRelation.src_id, GraphRelation.tgt_id).where(
                    GraphRelation.project_id == project_id,
                    (GraphRelation.src_id.in_(seeds)) | (GraphRelation.tgt_id.in_(seeds)))).all():
                ids.update((s, t))
            ids = sorted(ids, key=lambda i: (i not in seeds, -degree.get(i, 0)))[:limit]
        else:
            ids = sorted(degree, key=lambda i: -degree[i])[:limit]
        nodes = [{"id": e.id, "name": e.name, "type": e.type, "degree": degree.get(e.id, 0)}
                 for e in db.query(GraphEntity).filter(GraphEntity.id.in_(ids)).all()]
        idset = set(ids)
        edges = [{"id": rid, "source": s, "target": t, "weight": round(float(w or 1), 1)}
                 for rid, s, t, w in db.execute(
                     select(GraphRelation.id, GraphRelation.src_id, GraphRelation.tgt_id,
                            func.sum(GraphRelationMention.strength))
                     .join(GraphRelationMention, GraphRelationMention.relation_id == GraphRelation.id)
                     .where(GraphRelation.project_id == project_id, GraphRelation.src_id.in_(idset),
                            GraphRelation.tgt_id.in_(idset))
                     .group_by(GraphRelation.id)).all()]
        total = len(degree)
    return {"nodes": nodes, "edges": edges, "total_entities": total}


def entity_detail(project_id: int, entity_id: int) -> dict | None:
    with SessionLocal() as db:
        e = db.get(GraphEntity, entity_id)
        if e is None or e.project_id != project_id:
            return None
        mentions = db.execute(select(GraphMention.description, Chunk.id, Chunk.document_id, Chunk.location,
                                     Document.filename)
                              .join(Chunk, Chunk.id == GraphMention.chunk_id)
                              .join(Document, Document.id == Chunk.document_id)
                              .where(GraphMention.entity_id == entity_id).limit(50)).all()
        rels = db.execute(select(GraphRelation.id, GraphRelation.src_id, GraphRelation.tgt_id)
                          .where((GraphRelation.src_id == entity_id) | (GraphRelation.tgt_id == entity_id))).all()
        other_ids = {s if s != entity_id else t for _, s, t in rels}
        names = {x.id: x for x in db.query(GraphEntity).filter(GraphEntity.id.in_(other_ids)).all()}
        rel_desc: dict[int, list] = defaultdict(list)
        for rid, kw, desc in db.execute(select(GraphRelationMention.relation_id, GraphRelationMention.keywords,
                                               GraphRelationMention.description)
                                        .where(GraphRelationMention.relation_id.in_([r[0] for r in rels]))).all():
            rel_desc[rid].append((kw, desc))
    relations = []
    for rid, s, t in rels:
        other = names.get(t if s == entity_id else s)
        if other is None:
            continue
        kws = ", ".join(dict.fromkeys(k for k, _ in rel_desc[rid] if k))
        relations.append({"id": rid, "entity_id": other.id, "name": other.name, "type": other.type,
                          "keywords": kws[:120], "description": _descriptions([d for _, d in rel_desc[rid]], 2, 400),
                          "mentions": len(rel_desc[rid])})
    relations.sort(key=lambda r: -r["mentions"])
    return {"id": e.id, "name": e.name, "type": e.type,
            "description": _descriptions([m[0] for m in mentions], 5, 1200),
            "mentions": [{"chunk_id": cid, "document_id": did, "filename": fn, "location": loc, "description": d}
                         for d, cid, did, loc, fn in mentions],
            "relations": relations}
