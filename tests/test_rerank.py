"""Second-stage reranking: endpoint (Cohere-style and TEI-style) and chat-model modes, with safe fallback."""

import httpx

from app.services import rag, rerank
from tests.conftest import upload

HITS = [{"n": i + 1, "text": t} for i, t in enumerate(["bananas", "capital of France is Paris", "weather"])]


class FakeResp:
    def __init__(self, status, data):
        self.status_code, self._data, self.text = status, data, str(data)

    def json(self):
        return self._data


def fake_client(handler):
    class C:
        def __init__(self, *a, **k):
            self.calls = []

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, json=None, headers=None):
            return handler(url, json, headers)
    return C


def test_off_keeps_order(client):
    client.patch("/api/v1/settings", json={"rerank_mode": "off"})
    hits, warn = rerank.rerank("q", HITS, 2)
    assert [h["text"] for h in hits] == ["bananas", "capital of France is Paris"] and warn == ""
    assert rerank.candidate_pool(6) == 6


def test_endpoint_cohere_style(client, monkeypatch):
    client.patch("/api/v1/settings", json={"rerank_mode": "endpoint", "rerank_url": "http://rr:7997/v1/rerank",
                                           "rerank_model": "bge", "rerank_api_key": "k"})
    seen = {}

    def handler(url, body, headers):
        seen.update(body=body, headers=headers)
        return FakeResp(200, {"results": [{"index": 1, "relevance_score": 0.9}, {"index": 0, "relevance_score": 0.1},
                                          {"index": 2, "relevance_score": 0.2}]})

    monkeypatch.setattr(httpx, "Client", fake_client(handler))
    hits, warn = rerank.rerank("capital?", HITS, 2)
    assert warn == "" and [h["text"] for h in hits] == ["capital of France is Paris", "weather"]
    assert [h["n"] for h in hits] == [1, 2] and hits[0]["rerank_score"] == 0.9
    assert seen["body"]["model"] == "bge" and seen["headers"]["Authorization"] == "Bearer k"
    assert rerank.candidate_pool(6) == 20
    client.patch("/api/v1/settings", json={"rerank_mode": "off"})


def test_endpoint_tei_fallback_and_failure(client, monkeypatch):
    client.patch("/api/v1/settings", json={"rerank_mode": "endpoint", "rerank_url": "http://tei/rerank"})

    def handler(url, body, headers):
        if "documents" in body:
            return FakeResp(422, {"error": "missing field texts"})
        return FakeResp(200, [{"index": 2, "score": 5.0}, {"index": 1, "score": 1.0}, {"index": 0, "score": -3.0}])

    monkeypatch.setattr(httpx, "Client", fake_client(handler))
    hits, _ = rerank.rerank("q", HITS, 3)
    assert [h["text"] for h in hits] == ["weather", "capital of France is Paris", "bananas"]

    monkeypatch.setattr(httpx, "Client", fake_client(lambda *a: FakeResp(500, "boom")))
    hits, warn = rerank.rerank("q", HITS, 2)
    assert warn.startswith("Reranking unavailable") and [h["text"] for h in hits] == ["bananas",
                                                                                   "capital of France is Paris"]
    client.patch("/api/v1/settings", json={"rerank_mode": "off", "rerank_url": ""})


def test_llm_mode(client, monkeypatch):
    client.patch("/api/v1/settings", json={"rerank_mode": "llm"})
    monkeypatch.setattr(rerank, "complete", lambda *a, **k: '<think>x</think>Sure: {"1": 0, "2": 9, "3": 2}')
    hits, warn = rerank.rerank("capital?", HITS, 1)
    assert warn == "" and hits[0]["text"] == "capital of France is Paris"
    monkeypatch.setattr(rerank, "complete", lambda *a, **k: "[1]: 1, [2]: 3, [3]: 8")
    assert rerank.rerank("q", HITS, 1)[0][0]["text"] == "weather"
    monkeypatch.setattr(rerank, "complete", lambda *a, **k: "no idea")
    assert rerank.rerank("q", HITS, 1)[1].startswith("Reranking unavailable")
    client.patch("/api/v1/settings", json={"rerank_mode": "off"})


def test_chat_and_search_use_reranker(client, project, monkeypatch):
    upload(client, project["id"], "a.md", b"Bananas are yellow fruit.")
    upload(client, project["id"], "b.md", b"Paris is the capital of France, a fruit-loving country.")
    client.patch("/api/v1/settings", json={"rerank_mode": "llm"})

    def scorer(system, messages, **k):
        text = messages[0]["content"]
        return "{" + ", ".join(f'"{i}": {9 if "Paris" in p else 1}'
                               for i, p in enumerate(text.split("\n\n[")[1:], start=1)) + "}"

    monkeypatch.setattr(rerank, "complete", scorer)
    s = client.get(f"/api/v1/projects/{project['id']}/search", params={"q": "fruit", "top_k": 1}).json()
    assert s["reranked"] and s["results"][0]["filename"] == "b.md"
    raw = client.get(f"/api/v1/projects/{project['id']}/search",
                     params={"q": "fruit", "top_k": 2, "rerank": "false"}).json()
    assert raw["reranked"] is False

    monkeypatch.setattr(rag, "stream_chat", lambda *a, **k: iter(["Paris [1]"]))
    a = client.post(f"/api/v1/projects/{project['id']}/chat", json={"question": "fruit?"}).json()
    assert a["reranked"] and a["sources"][0]["filename"] == "b.md" and a["sources"][0]["rerank_score"] == 9
    client.patch("/api/v1/settings", json={"rerank_mode": "off"})


def test_settings_validation_and_test_endpoint(client, monkeypatch):
    assert client.patch("/api/v1/settings", json={"rerank_mode": "magic"}).status_code == 422
    assert client.patch("/api/v1/settings", json={"rerank_url": "ftp://x"}).status_code == 422
    assert client.patch("/api/v1/settings", json={"rerank_url": ""}).status_code == 200
    r = client.post("/api/v1/settings/test", json={"target": "rerank"}).json()
    assert r["ok"] is False and "No rerank URL" in r["error"]
    client.patch("/api/v1/settings", json={"rerank_mode": "llm"})
    monkeypatch.setattr(rerank, "complete", lambda *a, **k: '{"1": 10, "2": 0}')
    assert client.post("/api/v1/settings/test", json={"target": "rerank"}).json()["ok"] is True
    client.patch("/api/v1/settings", json={"rerank_mode": "off"})
