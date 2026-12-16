"""Retrieval-augmented answering with cited sources."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator

from app.database import SessionLocal
from app.models import Conversation, Message, Project, utcnow
from app.services import graph, rerank, settings_store
from app.services.chunking import estimate_tokens
from app.services.llm import LLMError, complete, resolve, stream_chat
from app.services.search import Hit, hybrid_search, load_hits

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


REWRITE_PROMPT = """You turn the user's latest message into a standalone search query for a document search engine.
Use the conversation only to resolve references such as "it", "they", "the second one" or "and in 2023?".
Keep names, numbers and key terms; keep the language of the latest message.
Reply with the search query only: one line, no quotes, no explanation."""


def rewrite_query(question: str, history: list[dict], provider: str, model: str) -> str:
    """Make a follow-up question searchable on its own (LightRAG-style use of conversation history).

    Falls back to the original question on any error or an implausible reply.
    """
    if not history or not settings_store.get("query_rewrite"):
        return question
    convo = "\n".join(f"{m['role']}: {m['content'][:600]}" for m in history[-4:])
    prompt = f"Conversation:\n{convo}\n\nLatest message: {question}\n\nStandalone search query:"
    try:
        out = complete(REWRITE_PROMPT, [{"role": "user", "content": prompt}], provider=provider, model=model,
                       temperature=0.0, max_tokens=120)
    except LLMError as exc:
        log.info("query rewrite skipped: %s", exc)
        return question
    out = re.sub(r"<think>.*?</think>", "", out, flags=re.S).strip()  # reasoning models (qwen3, deepseek-r1)
    out = out.splitlines()[0] if out else ""
    out = re.sub(r"^(standalone )?(search )?query:\s*", "", out.strip(), flags=re.I).strip().strip('"\'')
    if not out or len(out) > max(400, len(question) * 4):
        return question
    return out


def fit_budget(hits: list[dict], budget: int) -> list[dict]:
    """Keep the best-ranked sources that fit the context token budget (always at least one), renumbered."""
    kept, used = [], 0
    for h in hits:
        cost = estimate_tokens(h["text"]) + 20  # + source header
        if kept and used + cost > budget:
            break
        kept.append(h)
        used += cost
    for n, h in enumerate(kept, start=1):
        h["n"] = n
    return kept


def build_context(hits: list[dict]) -> str:
    parts = []
    for h in hits:
        where = f", {h['location']}" if h.get("location") else ""
        parts.append(f"[{h['n']}] {h['filename']}{where}\n{h['text']}")
    return "\n\n".join(parts)


def public_source(h: dict) -> dict:
    return {k: h[k] for k in ("n", "chunk_id", "document_id", "filename", "kind", "url", "page", "location",
                              "score", "keyword_rank", "vector_rank", "chunk_index")} | {"snippet": h["text"][:400],
                                                                                "rerank_score": h.get("rerank_score")}


GRAPH_SHARE = 0.3  # part of the context budget for knowledge-graph facts


def answer_stream(project_id: int, question: str, conversation_id: int | None = None,
                  query_mode: str | None = None) -> Iterator[dict]:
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
        query_mode = graph.effective_mode(project, query_mode)

    search_query = rewrite_query(question, history, provider, model)
    result = hybrid_search(project_id, search_query, rerank.candidate_pool(top_k))
    result.hits, rerank_warning = rerank.rerank(search_query, result.hits, top_k, provider, model)
    reranked = rerank.enabled() and not rerank_warning and bool(result.hits)
    result.warning = " ".join(w for w in (result.warning, rerank_warning) if w)
    budget = settings_store.get("max_context_tokens")
    graph_text, graph_info = "", None
    if query_mode != "naive":
        ctx = graph.query_graph(project_id, search_query, [h["chunk_id"] for h in result.hits], query_mode)
        graph_text = ctx.text(int(budget * GRAPH_SHARE))
        graph_info = ctx.summary()
        # chunks that back the top entities/relationships become extra citable sources
        extra = max(2, top_k // 2)
        result.hits += load_hits([Hit(cid, 0.0) for cid in ctx.chunk_ids[:extra]], start=len(result.hits) + 1)
        budget -= estimate_tokens(graph_text) if graph_text else 0
    result.hits = fit_budget(result.hits, max(500, budget))
    sources = [public_source(h) for h in result.hits]
    yield {"type": "meta", "conversation_id": conv_id, "sources": sources, "mode": result.mode,
           "warning": result.warning, "provider": provider, "model": model,
           "search_query": search_query if search_query != question else "", "reranked": reranked,
           "query_mode": query_mode, "graph": graph_info}

    answer, error = "", ""
    if not result.hits:
        answer = NO_SOURCES
        yield {"type": "token", "text": answer}
    else:
        prompt = f"Sources:\n\n{build_context(result.hits)}\n\nQuestion: {question}"
        if graph_text:
            prompt = (f"Knowledge graph of these documents (background to connect facts; cite the numbered sources "
                      f"below, not this list):\n{graph_text}\n\n{prompt}")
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
