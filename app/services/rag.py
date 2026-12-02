"""Retrieval-augmented answering with cited sources."""

from __future__ import annotations

import logging
from collections.abc import Iterator

from app.database import SessionLocal
from app.models import Conversation, Message, Project, utcnow
from app.services import settings_store
from app.services.llm import LLMError, resolve, stream_chat
from app.services.search import hybrid_search

log = logging.getLogger("docrag.rag")

BASE_PROMPT = """You are DocRag, an assistant that answers questions about the user's documents.
Rules:
- Answer only from the numbered sources provided with the question. Do not invent facts.
- Cite every claim with the source number in square brackets, e.g. [1] or [2][3].
- If the sources do not contain the answer, say clearly that the documents do not cover it.
- Be concise and well structured; use Markdown lists or tables when helpful.
- Answer in the language of the question."""

NO_SOURCES = ("I could not find anything relevant in this project's documents. "
              "Try other words, or check that the documents finished indexing.")


def build_context(hits: list[dict]) -> str:
    parts = []
    for h in hits:
        where = f", {h['location']}" if h.get("location") else ""
        parts.append(f"[{h['n']}] {h['filename']}{where}\n{h['text']}")
    return "\n\n".join(parts)


def public_source(h: dict) -> dict:
    return {k: h[k] for k in ("n", "chunk_id", "document_id", "filename", "kind", "url", "page", "location",
                              "score", "keyword_rank", "vector_rank", "chunk_index")} | {"snippet": h["text"][:400]}


def answer_stream(project_id: int, question: str, conversation_id: int | None = None) -> Iterator[dict]:
    question = question.strip()
    with SessionLocal() as db:
        project = db.get(Project, project_id)
        if project is None:
            yield {"type": "error", "message": "Project not found"}
            return
        if conversation_id:
            conv = db.get(Conversation, conversation_id)
            if conv is None or conv.project_id != project_id:
                yield {"type": "error", "message": "Conversation not found"}
                return
        else:
            conv = Conversation(project_id=project_id, title=question[:80] or "New conversation")
            db.add(conv)
            db.commit()
        history = [{"role": m.role, "content": m.content} for m in conv.messages if m.content and not m.error][-6:]
        db.add(Message(conversation_id=conv.id, role="user", content=question))
        conv.updated_at = utcnow()
        db.commit()
        conv_id = conv.id
        top_k = project.top_k or settings_store.get("top_k")
        try:
            provider, model = resolve(project.llm_provider, project.llm_model)
        except LLMError as exc:
            provider, model = project.llm_provider or "", project.llm_model or ""
            yield {"type": "error", "message": str(exc)}
            return
        system = BASE_PROMPT + (f"\n\nProject instructions:\n{project.system_prompt}" if project.system_prompt else "")

    result = hybrid_search(project_id, question, top_k)
    sources = [public_source(h) for h in result.hits]
    yield {"type": "meta", "conversation_id": conv_id, "sources": sources, "mode": result.mode,
           "warning": result.warning, "provider": provider, "model": model}

    answer, error = "", ""
    if not result.hits:
        answer = NO_SOURCES
        yield {"type": "token", "text": answer}
    else:
        prompt = f"Sources:\n\n{build_context(result.hits)}\n\nQuestion: {question}"
        try:
            for piece in stream_chat(system, [*history, {"role": "user", "content": prompt}], provider, model):
                answer += piece
                yield {"type": "token", "text": piece}
        except LLMError as exc:
            error = str(exc)
            log.warning("generation failed: %s", exc)
            yield {"type": "error", "message": error}

    with SessionLocal() as db:
        msg = Message(conversation_id=conv_id, role="assistant", content=answer, sources=sources,
                      provider=provider, model=model, error=error)
        db.add(msg)
        conv = db.get(Conversation, conv_id)
        if conv:
            conv.updated_at = utcnow()
        db.commit()
        yield {"type": "done", "message_id": msg.id, "conversation_id": conv_id}
