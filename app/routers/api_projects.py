"""Projects, conversations, search and chat."""

from __future__ import annotations

import json
import re

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import api_principal
from app.models import Chunk, Conversation, Document, Message, Project, Source
from app.services import graph, rag
from app.services import rerank as rerank_service
from app.services.search import hybrid_search
from app.services.vectorstore import Qdrant, VectorStoreError

router = APIRouter(prefix="/api/v1", tags=["Projects"], dependencies=[Depends(api_principal)])
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field("", max_length=4000)
    color: str = "#0f766e"
    llm_provider: str | None = None
    llm_model: str | None = Field(None, max_length=120)
    system_prompt: str = Field("", max_length=8000)
    top_k: int | None = Field(None, ge=1, le=30)
    graph_enabled: bool = False
    query_mode: str = Field("", pattern="^(|naive|local|global|mix)$")

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("name is required")
        return v

    @field_validator("color")
    @classmethod
    def _color(cls, v: str) -> str:
        if not COLOR_RE.match(v):
            raise ValueError("color must be #rrggbb")
        return v.lower()

    @field_validator("llm_provider")
    @classmethod
    def _provider(cls, v: str | None) -> str | None:
        if v in (None, "", "default"):
            return None
        if v not in ("ollama", "openai", "anthropic"):
            raise ValueError("llm_provider must be ollama, openai, anthropic or null")
        return v

    @field_validator("llm_model")
    @classmethod
    def _model(cls, v: str | None) -> str | None:
        return (v or "").strip() or None


class ProjectPatch(ProjectIn):
    name: str | None = Field(None, min_length=1, max_length=120)  # type: ignore[assignment]
    description: str | None = Field(None, max_length=4000)  # type: ignore[assignment]
    color: str | None = None  # type: ignore[assignment]
    system_prompt: str | None = Field(None, max_length=8000)  # type: ignore[assignment]

    @field_validator("color")
    @classmethod
    def _color(cls, v: str | None) -> str | None:
        if v is None:
            return v
        if not COLOR_RE.match(v):
            raise ValueError("color must be #rrggbb")
        return v.lower()

    @field_validator("name")
    @classmethod
    def _name(cls, v: str | None) -> str | None:
        if v is None:
            return v
        v = v.strip()
        if not v:
            raise ValueError("name is required")
        return v


class ChatIn(BaseModel):
    question: str = Field(min_length=1, max_length=8000)
    conversation_id: int | None = None
    stream: bool = False
    query_mode: str | None = Field(None, pattern="^(naive|local|global|mix)$",
                                   description="Override the project's retrieval mode for this question")


def project_or_404(db: Session, project_id: int) -> Project:
    p = db.get(Project, project_id)
    if p is None:
        raise HTTPException(404, "Project not found")
    return p


def project_out(db: Session, p: Project) -> dict:
    docs = db.query(func.count(Document.id)).filter(Document.project_id == p.id).scalar() or 0
    chunks = db.query(func.count(Chunk.id)).filter(Chunk.project_id == p.id).scalar() or 0
    pending = db.query(func.count(Document.id)).filter(Document.project_id == p.id,
                                                       Document.status.in_(("pending", "processing"))).scalar() or 0
    errors = db.query(func.count(Document.id)).filter(Document.project_id == p.id,
                                                      Document.status == "error").scalar() or 0
    convs = db.query(func.count(Conversation.id)).filter(Conversation.project_id == p.id).scalar() or 0
    srcs = db.query(func.count(Source.id)).filter(Source.project_id == p.id).scalar() or 0
    return {
        "id": p.id, "name": p.name, "description": p.description, "color": p.color,
        "llm_provider": p.llm_provider, "llm_model": p.llm_model, "system_prompt": p.system_prompt, "top_k": p.top_k,
        "graph_enabled": bool(p.graph_enabled), "query_mode": p.query_mode or "",
        "created_at": p.created_at.isoformat(), "updated_at": p.updated_at.isoformat(),
        "stats": {"documents": docs, "chunks": chunks, "pending": pending, "errors": errors,
                  "conversations": convs, "sources": srcs},
    }


@router.get("/projects", summary="List projects")
def list_projects(db: Session = Depends(get_db)):
    items = [project_out(db, p) for p in db.query(Project).order_by(Project.name).all()]
    return {"items": items, "total": len(items)}


@router.post("/projects", status_code=201, summary="Create a project")
def create_project(body: ProjectIn, db: Session = Depends(get_db)):
    p = Project(**body.model_dump())
    db.add(p)
    db.commit()
    return project_out(db, p)


@router.get("/projects/{project_id}", summary="Get a project")
def get_project(project_id: int, db: Session = Depends(get_db)):
    return project_out(db, project_or_404(db, project_id))


@router.patch("/projects/{project_id}", summary="Update a project (send only changed fields)")
def update_project(project_id: int, body: ProjectPatch, db: Session = Depends(get_db)):
    p = project_or_404(db, project_id)
    for k, v in body.model_dump(exclude_unset=True).items():
        if k in ("name", "description", "color", "system_prompt", "graph_enabled", "query_mode") and v is None:
            continue
        setattr(p, k, v)
    db.commit()
    if p.graph_enabled:
        graph.enqueue(p.id)  # no-op when nothing is left to extract
    return project_out(db, p)


@router.delete("/projects/{project_id}", summary="Delete a project with all documents and conversations")
def delete_project(project_id: int, db: Session = Depends(get_db)):
    p = project_or_404(db, project_id)
    db.query(Chunk).filter(Chunk.project_id == p.id).delete()
    db.delete(p)
    db.commit()
    try:
        Qdrant().delete_by("project_id", project_id)
    except VectorStoreError:
        pass
    return {"deleted": True, "id": project_id}


# Search & chat -----------------------------------------------------------------
@router.get("/projects/{project_id}/search", summary="Hybrid search (keywords + vectors) in a project")
def search(project_id: int, q: str = Query(min_length=1, max_length=2000), top_k: int = Query(8, ge=1, le=50),
           rerank: bool = Query(True, description="Apply the configured reranker (if any)"),
           db: Session = Depends(get_db)):
    p = project_or_404(db, project_id)
    reranked = rerank and rerank_service.enabled()
    res = hybrid_search(project_id, q, rerank_service.candidate_pool(top_k) if reranked else top_k)
    if reranked:
        res.hits, warning = rerank_service.rerank(q, res.hits, top_k, p.llm_provider or None, p.llm_model or None)
        res.warning = " ".join(w for w in (res.warning, warning) if w)
        reranked = not warning
    return {"query": q, "mode": res.mode, "warning": res.warning, "reranked": reranked, "results": res.hits}


@router.post("/projects/{project_id}/chat", summary="Ask a question; answer cites its sources",
             description="With `stream: true` the response is Server-Sent Events: `meta` (sources), `token`, "
                         "`error`, `done`. Otherwise a JSON object with `answer` and `sources`.")
def chat(project_id: int, body: ChatIn, db: Session = Depends(get_db)):
    project_or_404(db, project_id)
    events = rag.answer_stream(project_id, body.question, body.conversation_id, body.query_mode)
    if body.stream:
        def sse():
            for ev in events:
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
        return StreamingResponse(sse(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
    answer, out = "", {"answer": "", "sources": [], "error": None}
    for ev in events:
        if ev["type"] == "meta":
            out.update(conversation_id=ev["conversation_id"], sources=ev["sources"], mode=ev["mode"],
                       warning=ev["warning"], provider=ev["provider"], model=ev["model"],
                       search_query=ev.get("search_query", ""), reranked=ev.get("reranked", False),
                       query_mode=ev.get("query_mode", "naive"), graph=ev.get("graph"))
        elif ev["type"] == "token":
            answer += ev["text"]
        elif ev["type"] == "error":
            out["error"] = ev["message"]
        elif ev["type"] == "done":
            out["message_id"] = ev["message_id"]
            out["conversation_id"] = ev["conversation_id"]
    out["answer"] = answer
    if out["error"] and "conversation_id" not in out:
        raise HTTPException(400, out["error"])
    return out


# Conversations -----------------------------------------------------------------
def conv_out(c: Conversation, with_messages: bool = False) -> dict:
    d = {"id": c.id, "project_id": c.project_id, "title": c.title, "created_at": c.created_at.isoformat(),
         "updated_at": c.updated_at.isoformat()}
    if with_messages:
        d["messages"] = [{"id": m.id, "role": m.role, "content": m.content, "sources": m.sources or [],
                          "provider": m.provider, "model": m.model, "error": m.error,
                          "created_at": m.created_at.isoformat()} for m in c.messages]
    return d


@router.get("/projects/{project_id}/conversations", tags=["Conversations"], summary="List conversations")
def list_conversations(project_id: int, db: Session = Depends(get_db)):
    project_or_404(db, project_id)
    rows = db.query(Conversation).filter(Conversation.project_id == project_id).order_by(
        Conversation.updated_at.desc()).limit(200).all()
    return {"items": [conv_out(c) for c in rows], "total": len(rows)}


@router.get("/conversations/{conv_id}", tags=["Conversations"], summary="Get a conversation with messages")
def get_conversation(conv_id: int, db: Session = Depends(get_db)):
    c = db.get(Conversation, conv_id)
    if c is None:
        raise HTTPException(404, "Conversation not found")
    return conv_out(c, with_messages=True)


class ConvPatch(BaseModel):
    title: str = Field(min_length=1, max_length=200)


@router.patch("/conversations/{conv_id}", tags=["Conversations"], summary="Rename a conversation")
def rename_conversation(conv_id: int, body: ConvPatch, db: Session = Depends(get_db)):
    c = db.get(Conversation, conv_id)
    if c is None:
        raise HTTPException(404, "Conversation not found")
    c.title = body.title.strip()
    db.commit()
    return conv_out(c)


@router.delete("/conversations/{conv_id}", tags=["Conversations"], summary="Delete a conversation")
def delete_conversation(conv_id: int, db: Session = Depends(get_db)):
    c = db.get(Conversation, conv_id)
    if c is None:
        raise HTTPException(404, "Conversation not found")
    db.query(Message).filter(Message.conversation_id == conv_id).delete()
    db.delete(c)
    db.commit()
    return {"deleted": True, "id": conv_id}
