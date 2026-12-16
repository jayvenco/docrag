"""Live model lists for OpenAI and Anthropic (Settings → Models)."""

import httpx

from app.services import llm, settings_store


class FakeResponse:
    def __init__(self, status: int, data: dict):
        self.status_code, self._data, self.text = status, data, str(data)

    def json(self):
        return self._data


def test_fallback_without_key(client):
    settings_store.set_many({"openai_api_key": ""})
    r = client.get("/api/v1/models/openai").json()
    assert r["source"] == "fallback" and "gpt-5-mini" in r["models"] and "API key" in r["error"]
    assert client.get("/api/v1/models/ollama").status_code == 404


def test_openai_live_list_is_filtered_and_cached(client, monkeypatch):
    calls = []

    def fake_get(url, headers=None, params=None, timeout=None):
        calls.append(url)
        assert url == "https://api.openai.com/v1/models" and headers["Authorization"] == "Bearer sk-test"
        return FakeResponse(200, {"data": [{"id": "text-embedding-3-small"}, {"id": "gpt-5"}, {"id": "whisper-1"},
                                           {"id": "o3"}, {"id": "gpt-5-mini"}, {"id": "ft:custom"}]})

    monkeypatch.setattr(httpx, "get", fake_get)
    llm._model_cache.clear()
    settings_store.set_many({"openai_api_key": "sk-test", "openai_base_url": "https://api.openai.com/v1"})
    r = client.get("/api/v1/models/openai").json()
    assert r == {"provider": "openai", "models": ["gpt-5", "gpt-5-mini", "o3", "ft:custom"], "source": "live"}
    client.get("/api/v1/models/openai")
    assert len(calls) == 1  # cached
    client.get("/api/v1/models/openai?refresh=true")
    assert len(calls) == 2


def test_anthropic_pagination_and_bad_key(client, monkeypatch):
    pages = {None: {"data": [{"id": "claude-opus-5-5"}], "has_more": True, "last_id": "claude-opus-5-5"},
             "claude-opus-5-5": {"data": [{"id": "claude-haiku-5-5"}], "has_more": False,
                                 "last_id": "claude-haiku-5-5"}}

    def fake_get(url, headers=None, params=None, timeout=None):
        if headers["x-api-key"] == "bad":
            return FakeResponse(401, {"error": "invalid"})
        assert headers["anthropic-version"]
        return FakeResponse(200, pages[params.get("after_id")])

    monkeypatch.setattr(httpx, "get", fake_get)
    llm._model_cache.clear()
    settings_store.set_many({"anthropic_api_key": "good"})
    r = client.get("/api/v1/models/anthropic").json()
    assert r["source"] == "live" and r["models"] == ["claude-opus-5-5", "claude-haiku-5-5"]
    settings_store.set_many({"anthropic_api_key": "bad"})
    r = client.get("/api/v1/models/anthropic").json()
    assert r["source"] == "fallback" and "rejected the API key" in r["error"] and r["models"]


def test_unreachable_provider_falls_back(client, monkeypatch):
    def boom(*a, **k):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(httpx, "get", boom)
    llm._model_cache.clear()
    settings_store.set_many({"anthropic_api_key": "x"})
    r = client.get("/api/v1/models/anthropic").json()
    assert r["source"] == "fallback" and "ConnectError" in r["error"]
