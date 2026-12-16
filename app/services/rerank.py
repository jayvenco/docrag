"""Optional second-stage reranking of retrieved chunks (idea from LightRAG's rerank step).

Hybrid search (BM25 + vectors, RRF) gathers a wider candidate pool; a reranker then
scores every candidate against the question and the best ``top_k`` are kept.

Modes (setting ``rerank_mode``):
- ``off``: keep the RRF order.
- ``endpoint``: a rerank HTTP API. Both common shapes are supported without SDKs:
  Cohere/Jina/Infinity/vLLM/llama.cpp style ``POST …/v1/rerank``
  ``{model, query, documents, top_n}`` -> ``{results: [{index, relevance_score}]}`` and
  Hugging Face TEI style ``POST …/rerank`` ``{query, texts}`` -> ``[{index, score}]``.
- ``llm``: the chat model rates every passage 0-10 in one call (no extra service,
  slower and less precise than a dedicated reranker).
"""

from __future__ import annotations

import json
import logging
import re

import httpx

from app.services import settings_store
from app.services.llm import LLMError, complete

log = logging.getLogger("docrag.rerank")

MAX_DOC_CHARS = 2000  # rerankers have small context windows (often 512 tokens)
LLM_PASSAGE_CHARS = 700


class RerankError(Exception):
    pass


def enabled() -> bool:
    return settings_store.get("rerank_mode") != "off"


def candidate_pool(top_k: int) -> int:
    """How many fused candidates to fetch before reranking."""
    return min(50, max(top_k * 3, 20)) if enabled() else top_k


def _parse_scores(data, n: int) -> list[float]:
    items = data.get("results") if isinstance(data, dict) else data
    if isinstance(data, dict) and items is None:
        items = data.get("data")
    if not isinstance(items, list):
        raise RerankError("Unexpected rerank response")
    scores = [float("-inf")] * n
    for it in items:
        if not isinstance(it, dict) or "index" not in it:
            raise RerankError("Unexpected rerank response")
        idx = int(it["index"])
        score = it.get("relevance_score", it.get("score"))
        if 0 <= idx < n and score is not None:
            scores[idx] = float(score)
    if all(s == float("-inf") for s in scores):
        raise RerankError("Rerank response contained no scores")
    return scores


def endpoint_scores(query: str, docs: list[str], url: str | None = None, model: str | None = None,
                    api_key: str | None = None, timeout: float = 30) -> list[float]:
    url = (url if url is not None else settings_store.get("rerank_url")).rstrip("/")
    if not url:
        raise RerankError("No rerank URL configured")
    model = model if model is not None else settings_store.get("rerank_model")
    key = api_key if api_key is not None else settings_store.get("rerank_api_key")
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    docs = [d[:MAX_DOC_CHARS] for d in docs]
    cohere = {"query": query, "documents": docs, "top_n": len(docs), **({"model": model} if model else {})}
    tei = {"query": query, "texts": docs, "truncate": True}
    try:
        with httpx.Client(timeout=timeout) as client:
            r = client.post(url, json=cohere, headers=headers)
            if r.status_code in (400, 404, 413, 422):  # maybe a TEI server: different field names
                r2 = client.post(url, json=tei, headers=headers)
                if r2.status_code < 400:
                    r = r2
            if r.status_code >= 400:
                raise RerankError(f"Reranker returned HTTP {r.status_code}: {r.text[:200]}")
            return _parse_scores(r.json(), len(docs))
    except httpx.HTTPError as exc:
        raise RerankError(f"Reranker is unreachable at {url} ({exc.__class__.__name__})") from None
    except ValueError:
        raise RerankError("Reranker did not return JSON") from None


LLM_PROMPT = """You rate how useful each numbered passage is for answering the question.
Score 0 (irrelevant) to 10 (directly answers it). Reply with JSON only, e.g. {"1": 7, "2": 0, "3": 10},
with one score for every passage number."""


def llm_scores(query: str, docs: list[str], provider: str | None, model: str | None) -> list[float]:
    passages = "\n\n".join(f"[{i}] {d[:LLM_PASSAGE_CHARS]}" for i, d in enumerate(docs, start=1))
    prompt = f"Question: {query}\n\nPassages:\n\n{passages}\n\nJSON scores:"
    try:
        out = complete(LLM_PROMPT, [{"role": "user", "content": prompt}], provider=provider, model=model,
                       temperature=0.0, max_tokens=12 * len(docs) + 60)
    except LLMError as exc:
        raise RerankError(str(exc)) from None
    out = re.sub(r"<think>.*?</think>", "", out, flags=re.S)
    m = re.search(r"\{.*\}", out, flags=re.S)
    scores = [float("-inf")] * len(docs)
    try:
        data = json.loads(m.group(0)) if m else {}
        for k, v in data.items():
            i = int(str(k).strip("[] ")) - 1
            if 0 <= i < len(docs):
                scores[i] = float(v)
    except (ValueError, TypeError, AttributeError):
        pass
    if all(s == float("-inf") for s in scores):  # tolerate "1: 7, 2: 3" style answers
        for k, v in re.findall(r"\[?(\d+)\]?\s*[:=]\s*(-?\d+(?:\.\d+)?)", out):
            i = int(k) - 1
            if 0 <= i < len(docs):
                scores[i] = float(v)
    if all(s == float("-inf") for s in scores):
        raise RerankError("The model did not return usable relevance scores")
    return scores


def rerank(query: str, hits: list[dict], top_k: int, provider: str | None = None,
           model: str | None = None) -> tuple[list[dict], str]:
    """Reorder ``hits`` (dicts with ``text``) and keep ``top_k``. Returns (hits, warning).

    On any failure the original order is kept, so a broken reranker never breaks chat.
    """
    mode = settings_store.get("rerank_mode")
    if mode == "off" or len(hits) <= 1:
        return hits[:top_k], ""
    docs = [h["text"] for h in hits]
    try:
        scores = endpoint_scores(query, docs) if mode == "endpoint" else llm_scores(query, docs, provider, model)
    except RerankError as exc:
        log.warning("rerank failed, keeping search order: %s", exc)
        return hits[:top_k], f"Reranking unavailable, using search order. {exc}"
    order = sorted(range(len(hits)), key=lambda i: (-scores[i], i))  # stable for ties
    out = []
    for n, i in enumerate(order[:top_k], start=1):
        h = dict(hits[i])
        h["rerank_score"] = None if scores[i] == float("-inf") else round(scores[i], 4)
        h["n"] = n
        out.append(h)
    return out, ""
