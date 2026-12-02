"""Embeddings from a local Ollama server."""

from __future__ import annotations

import httpx

from app.services import settings_store


class EmbeddingError(Exception):
    pass


def _prefix(model: str, kind: str) -> str:
    # nomic-embed-text is trained with task prefixes; other models ignore this.
    if "nomic" in model:
        return "search_query: " if kind == "query" else "search_document: "
    return ""


def embed(texts: list[str], kind: str = "document", model: str | None = None, url: str | None = None,
          timeout: float = 120) -> list[list[float]]:
    if not texts:
        return []
    model = model or settings_store.get("embedding_model")
    url = (url or settings_store.get("ollama_url")).rstrip("/")
    pre = _prefix(model, kind)
    inputs = [pre + t for t in texts]
    try:
        with httpx.Client(timeout=timeout) as client:
            r = client.post(f"{url}/api/embed", json={"model": model, "input": inputs, "truncate": True})
            if r.status_code == 404 and "model" not in r.text.lower():
                # very old Ollama: one prompt per call
                out = []
                for text in inputs:
                    r2 = client.post(f"{url}/api/embeddings", json={"model": model, "prompt": text})
                    r2.raise_for_status()
                    out.append(r2.json()["embedding"])
                return out
            if r.status_code >= 400:
                detail = r.text[:200]
                if "not found" in detail.lower():
                    raise EmbeddingError(f"Embedding model '{model}' is not available in Ollama "
                                         f"(run: ollama pull {model})")
                raise EmbeddingError(f"Ollama returned HTTP {r.status_code}: {detail}")
            data = r.json()
            vectors = data.get("embeddings") or []
            if len(vectors) != len(texts):
                raise EmbeddingError("Ollama returned an unexpected number of embeddings")
            return vectors
    except httpx.HTTPError as exc:
        raise EmbeddingError(f"Ollama is unreachable at {url} ({exc.__class__.__name__})") from None


def probe_dimension(model: str | None = None, url: str | None = None) -> int:
    return len(embed(["dimension probe"], model=model, url=url, timeout=60)[0])


def ollama_status(url: str | None = None) -> dict:
    url = (url or settings_store.get("ollama_url")).rstrip("/")
    try:
        r = httpx.get(f"{url}/api/tags", timeout=4)
        r.raise_for_status()
        models = [m.get("name", "") for m in r.json().get("models", [])]
        return {"ok": True, "url": url, "models": models}
    except Exception as exc:
        return {"ok": False, "url": url, "error": exc.__class__.__name__, "models": []}
