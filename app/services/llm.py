"""Generation models: Ollama, OpenAI (ChatGPT) and Anthropic (Claude) over plain HTTP.

All providers stream tokens. No vendor SDKs, to keep the image small.
"""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
from collections.abc import Iterator

import httpx

from app.services import settings_store

PROVIDERS = ("ollama", "openai", "anthropic")
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
ANTHROPIC_MODELS_URL = "https://api.anthropic.com/v1/models"

# Shown when a provider's model list cannot be fetched (no key, offline, ...). Any model id can still be typed.
FALLBACK_MODELS = {
    "openai": ["gpt-5", "gpt-5-mini", "gpt-5-nano", "gpt-4.1", "gpt-4.1-mini", "gpt-4o", "gpt-4o-mini"],
    "anthropic": ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"],
}
# OpenAI's /models lists every model of the account; these are not usable for chat completions.
_OPENAI_NON_CHAT = ("embedding", "whisper", "tts", "dall-e", "davinci", "babbage", "moderation", "realtime",
                    "transcribe", "audio", "image", "search", "computer-use", "codex", "sora")
MODEL_CACHE_SECONDS = 600
_model_cache: dict[str, tuple[float, list[str]]] = {}
_model_lock = threading.Lock()


class LLMError(Exception):
    pass


def resolve(provider: str | None = None, model: str | None = None) -> tuple[str, str]:
    provider = provider or settings_store.get("llm_provider")
    if provider not in PROVIDERS:
        raise LLMError(f"Unknown provider {provider}")
    model = model or settings_store.get(f"{provider}_model")
    return provider, model


def _http_error(provider: str, status: int, body: str, model: str) -> LLMError:
    name = {"ollama": "Ollama", "openai": "OpenAI", "anthropic": "Anthropic"}[provider]
    if status in (401, 403):
        return LLMError(f"{name} rejected the API key (HTTP {status}). Check it in Settings.")
    if status == 404:
        hint = f" (run: ollama pull {model})" if provider == "ollama" else ""
        return LLMError(f"{name}: model '{model}' not found{hint}.")
    if status == 429:
        return LLMError(f"{name}: rate limit or quota exceeded (HTTP 429).")
    return LLMError(f"{name} returned HTTP {status}: {body[:300]}")


def stream_chat(system: str, messages: list[dict], provider: str | None = None, model: str | None = None,
                temperature: float | None = None, max_tokens: int | None = None) -> Iterator[str]:
    provider, model = resolve(provider, model)
    temperature = settings_store.get("temperature") if temperature is None else temperature
    max_tokens = max_tokens or settings_store.get("max_answer_tokens")
    fn = {"ollama": _ollama, "openai": _openai, "anthropic": _anthropic}[provider]
    try:
        yield from fn(system, messages, model, temperature, max_tokens)
    except httpx.TimeoutException:
        raise LLMError(f"{provider}: the model did not respond in time.") from None
    except httpx.HTTPError as exc:
        raise LLMError(f"{provider} is unreachable ({exc.__class__.__name__}). Check the URL/network.") from None


def complete(system: str, messages: list[dict], **kw) -> str:
    return "".join(stream_chat(system, messages, **kw))


def _ollama(system, messages, model, temperature, max_tokens) -> Iterator[str]:
    url = settings_store.get("ollama_url").rstrip("/")
    body = {"model": model, "stream": True, "messages": [{"role": "system", "content": system}, *messages],
            "options": {"temperature": temperature, "num_predict": max_tokens}}
    timeout = httpx.Timeout(10, read=300)
    with httpx.stream("POST", f"{url}/api/chat", json=body, timeout=timeout) as r:
        if r.status_code >= 400:
            raise _http_error("ollama", r.status_code, r.read().decode(errors="replace"), model)
        for line in r.iter_lines():
            if not line.strip():
                continue
            data = json.loads(line)
            if data.get("error"):
                raise LLMError(f"Ollama: {data['error']}")
            piece = data.get("message", {}).get("content", "")
            if piece:
                yield piece
            if data.get("done"):
                break


def _openai(system, messages, model, temperature, max_tokens) -> Iterator[str]:
    key = settings_store.get("openai_api_key")
    if not key:
        raise LLMError("No OpenAI API key configured (Settings → Models).")
    base = settings_store.get("openai_base_url").rstrip("/")
    body = {"model": model, "stream": True, "max_completion_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, *messages]}
    if not model.startswith(("gpt-5", "o1", "o3", "o4")):  # reasoning models only accept the default
        body["temperature"] = temperature
    headers = {"Authorization": f"Bearer {key}"}
    with httpx.stream("POST", f"{base}/chat/completions", json=body, headers=headers,
                      timeout=httpx.Timeout(15, read=300)) as r:
        if r.status_code >= 400:
            raise _http_error("openai", r.status_code, r.read().decode(errors="replace"), model)
        for line in r.iter_lines():
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            data = json.loads(payload)
            for choice in data.get("choices", []):
                piece = (choice.get("delta") or {}).get("content")
                if piece:
                    yield piece


def _anthropic(system, messages, model, temperature, max_tokens) -> Iterator[str]:
    key = settings_store.get("anthropic_api_key")
    if not key:
        raise LLMError("No Anthropic API key configured (Settings → Models).")
    body = {"model": model, "max_tokens": max_tokens, "system": system, "messages": messages, "stream": True,
            "temperature": min(temperature, 1.0)}
    headers = {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION}
    with httpx.stream("POST", ANTHROPIC_URL, json=body, headers=headers, timeout=httpx.Timeout(15, read=300)) as r:
        if r.status_code >= 400:
            raise _http_error("anthropic", r.status_code, r.read().decode(errors="replace"), model)
        for line in r.iter_lines():
            if not line.startswith("data:"):
                continue
            data = json.loads(line[5:].strip() or "{}")
            t = data.get("type")
            if t == "content_block_delta" and data.get("delta", {}).get("type") == "text_delta":
                yield data["delta"]["text"]
            elif t == "error":
                raise LLMError("Anthropic: " + data.get("error", {}).get("message", "unknown error"))
            elif t == "message_stop":
                break


def test_provider(provider: str, model: str | None = None) -> dict:
    try:
        text = complete("Reply with the single word: OK", [{"role": "user", "content": "ping"}],
                        provider=provider, model=model, max_tokens=200)
        return {"ok": True, "provider": provider, "model": resolve(provider, model)[1], "reply": text.strip()[:80]}
    except LLMError as exc:
        return {"ok": False, "provider": provider, "error": str(exc)}


def _fetch_openai_models(key: str, base: str) -> list[str]:
    r = httpx.get(f"{base}/models", headers={"Authorization": f"Bearer {key}"}, timeout=15)
    if r.status_code >= 400:
        raise _http_error("openai", r.status_code, r.text, "")
    ids = [m["id"] for m in r.json().get("data", []) if m.get("id")]
    if "api.openai.com" in base:  # compatible servers (LM Studio, vLLM, ...) only list what they serve
        ids = [i for i in ids if not any(x in i for x in _OPENAI_NON_CHAT)]
    return sorted(set(ids), key=lambda i: (not i.startswith(("gpt-", "o")), i))


def _fetch_anthropic_models(key: str) -> list[str]:
    headers = {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION}
    ids: list[str] = []
    params: dict = {"limit": 1000}
    for _ in range(10):  # pagination guard
        r = httpx.get(ANTHROPIC_MODELS_URL, headers=headers, params=params, timeout=15)
        if r.status_code >= 400:
            raise _http_error("anthropic", r.status_code, r.text, "")
        data = r.json()
        ids += [m["id"] for m in data.get("data", []) if m.get("id")]  # newest first
        if not data.get("has_more") or not data.get("last_id"):
            break
        params["after_id"] = data["last_id"]
    return ids


def list_models(provider: str, refresh: bool = False) -> dict:
    """Models a cloud provider offers to the configured API key, with a fallback list when that fails.

    Returns {"provider", "models", "source": "live"|"fallback", "error"?}. Live results are cached for 10 minutes
    per key/base URL so opening Settings does not hit the provider every time.
    """
    if provider not in FALLBACK_MODELS:
        raise LLMError(f"Unknown provider {provider}")
    key = settings_store.get(f"{provider}_api_key")
    base = settings_store.get("openai_base_url").rstrip("/") if provider == "openai" else ANTHROPIC_MODELS_URL
    fallback = {"provider": provider, "models": FALLBACK_MODELS[provider], "source": "fallback"}
    if not key:
        return {**fallback, "error": "No API key configured; showing common models."}
    cache_key = provider + ":" + hashlib.sha256(f"{key}|{base}".encode()).hexdigest()
    with _model_lock:
        hit = _model_cache.get(cache_key)
        if hit and not refresh and time.monotonic() - hit[0] < MODEL_CACHE_SECONDS:
            return {"provider": provider, "models": hit[1], "source": "live"}
    try:
        models = _fetch_openai_models(key, base) if provider == "openai" else _fetch_anthropic_models(key)
    except LLMError as exc:
        return {**fallback, "error": str(exc)}
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        return {**fallback, "error": f"Could not fetch the model list ({exc.__class__.__name__})."}
    if not models:
        return {**fallback, "error": "The provider returned no models."}
    with _model_lock:
        _model_cache[cache_key] = (time.monotonic(), models)
    return {"provider": provider, "models": models, "source": "live"}


VISION_PROMPT = ("Transcribe all text visible in this image exactly, keeping line breaks and table structure (OCR). "
                 "Then, on a new line starting with 'Description:', briefly describe any charts, diagrams, photos or "
                 "handwriting. Output plain text only, no commentary.")


def describe_image(data: bytes, mime: str) -> str:
    """Read an image with the configured vision model (used instead of OCR by default)."""
    provider = settings_store.get("vision_provider") or settings_store.get("llm_provider")
    model = settings_store.get("vision_model") or settings_store.get(f"{provider}_model")
    b64 = base64.b64encode(data).decode()
    try:
        if provider == "ollama":
            url = settings_store.get("ollama_url").rstrip("/")
            body = {"model": model, "stream": True, "think": False, "options": {"num_predict": 3000},
                    "messages": [{"role": "user", "content": VISION_PROMPT, "images": [b64]}]}
            out = []
            with httpx.stream("POST", f"{url}/api/chat", json=body, timeout=httpx.Timeout(10, read=300)) as r:
                if r.status_code >= 400:
                    text = r.read().decode(errors="replace")
                    if "image" in text.lower() or "vision" in text.lower():
                        raise LLMError(f"Ollama model '{model}' cannot read images; set a vision model "
                                       "(e.g. llama3.2-vision, gemma3, qwen2.5vl) in Settings")
                    raise _http_error("ollama", r.status_code, text, model)
                for line in r.iter_lines():
                    if line.strip():
                        data = json.loads(line)
                        if data.get("error"):
                            raise LLMError(f"Ollama: {data['error']}")
                        out.append(data.get("message", {}).get("content", ""))
            return "".join(out)
        if provider == "openai":
            key = settings_store.get("openai_api_key")
            if not key:
                raise LLMError("No OpenAI API key configured")
            r = httpx.post(f"{settings_store.get('openai_base_url').rstrip('/')}/chat/completions",
                           headers={"Authorization": f"Bearer {key}"}, timeout=httpx.Timeout(15, read=300), json={
                               "model": model, "messages": [{"role": "user", "content": [
                                   {"type": "text", "text": VISION_PROMPT},
                                   {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}]}]})
            if r.status_code >= 400:
                raise _http_error("openai", r.status_code, r.text, model)
            return r.json()["choices"][0]["message"]["content"] or ""
        key = settings_store.get("anthropic_api_key")
        if not key:
            raise LLMError("No Anthropic API key configured")
        if len(data) > 5 * 1024 * 1024:
            raise LLMError("Claude accepts images up to 5 MB")
        r = httpx.post(ANTHROPIC_URL, headers={"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION},
                       timeout=httpx.Timeout(15, read=300), json={
                           "model": model, "max_tokens": 4000, "messages": [{"role": "user", "content": [
                               {"type": "image", "source": {"type": "base64", "media_type": mime, "data": b64}},
                               {"type": "text", "text": VISION_PROMPT}]}]})
        if r.status_code >= 400:
            raise _http_error("anthropic", r.status_code, r.text, model)
        return "".join(b.get("text", "") for b in r.json().get("content", []) if b.get("type") == "text")
    except httpx.HTTPError as exc:
        raise LLMError(f"{provider} is unreachable ({exc.__class__.__name__})") from None
