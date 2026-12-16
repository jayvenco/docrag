"""Knowledge graph: extraction, merging, cache, deletion, query modes and the API."""

import json

from app.services import graph, rag
from tests.conftest import upload

DOC_A = b"""# Staff
Anna Jansen works for Acme Corp as head of finance. Acme Corp is based in Utrecht."""
DOC_B = b"""# Suppliers
Acme Corp buys steel from Bolt Industries. Bolt Industries is located in Gent."""

FACTS = {
    "Anna Jansen": {"entities": [
        {"name": "Anna Jansen", "type": "person", "description": "Head of finance at Acme Corp."},
        {"name": "Acme Corp", "type": "organization", "description": "Company based in Utrecht."},
        {"name": "Utrecht", "type": "location", "description": "City where Acme Corp is based."}],
        "relations": [
            {"source": "Anna Jansen", "target": "Acme Corp", "keywords": "employment", "description":
             "Anna Jansen is head of finance at Acme Corp.", "strength": 9},
            {"source": "Acme Corp", "target": "Utrecht", "keywords": "location", "description":
             "Acme Corp is based in Utrecht.", "strength": 7}]},
    "Bolt Industries": {"entities": [
        {"name": "acme corp", "type": "other", "description": "Buys steel from Bolt Industries."},
        {"name": "Bolt Industries", "type": "organization", "description": "Steel supplier in Gent."},
        {"name": "Gent", "type": "location", "description": "City of Bolt Industries."}],
        "relations": [
            {"source": "Bolt Industries", "target": "Acme Corp", "keywords": ["supply", "steel"], "description":
             "Bolt Industries supplies steel to Acme Corp.", "strength": 8}]},
}


def fake_extract(calls):
    def complete(system, messages, **kw):
        passage = messages[0]["content"]
        calls.append(passage)
        for key, val in FACTS.items():
            if key in passage:
                return "<think>ok</think>```json\n" + json.dumps(val) + "\n```"
        return '{"entities": [], "relations": []}'
    return complete


def setup_graph(client, project, monkeypatch):
    calls = []
    monkeypatch.setattr(graph, "complete", fake_extract(calls))
    upload(client, project["id"], "staff.md", DOC_A)
    upload(client, project["id"], "suppliers.md", DOC_B)
    r = client.post(f"/api/v1/projects/{project['id']}/graph/build").json()
    assert r["enabled"] and r["remaining"] == 2
    graph.drain()
    return calls


def test_parse_extraction_is_tolerant():
    out = graph.parse_extraction('Here: {"entities": [{"name": "X Corp", "type": "Company", "description": "d"},'
                                 '{"name": "x corp"}, {"name": ""}], "relationships": [{"source": "X Corp", '
                                 '"target": "X Corp"}, {"source": "X Corp", "target": "Y", "strength": "high"}]}')
    assert [e["name"] for e in out["entities"]] == ["X Corp"] and out["entities"][0]["type"] == "other"
    assert out["relations"] == [{"source": "X Corp", "target": "Y", "keywords": "", "description": "",
                                 "strength": 5.0}]
    assert graph.normalise("The  Acme-Corp.") == "acme corp"


def test_build_merges_entities_and_caches(client, project, monkeypatch):
    calls = setup_graph(client, project, monkeypatch)
    assert len(calls) == 2 and "Section: Staff" in calls[0]
    st = client.get(f"/api/v1/projects/{project['id']}/graph/status").json()
    assert st["processed"] == 2 and st["remaining"] == 0 and st["entities"] == 5 and st["relations"] == 3
    assert st["query_mode"] == "mix"

    view = client.get(f"/api/v1/projects/{project['id']}/graph").json()
    acme = next(n for n in view["nodes"] if n["name"] == "Acme Corp")
    assert acme["type"] == "organization" and len(view["edges"]) == 3
    detail = client.get(f"/api/v1/projects/{project['id']}/graph/entities/{acme['id']}").json()
    assert {m["filename"] for m in detail["mentions"]} == {"staff.md", "suppliers.md"}
    assert {r["name"] for r in detail["relations"]} == {"Anna Jansen", "Utrecht", "Bolt Industries"}
    assert "supply" in next(r for r in detail["relations"] if r["name"] == "Bolt Industries")["keywords"]
    focused = client.get(f"/api/v1/projects/{project['id']}/graph", params={"q": "Bolt"}).json()
    assert {n["name"] for n in focused["nodes"]} == {"Acme Corp", "Bolt Industries"}

    # re-indexing a document re-extracts from the cache: no new model calls, same graph
    doc_id = client.get(f"/api/v1/projects/{project['id']}/documents").json()["items"][0]["id"]
    client.post(f"/api/v1/documents/{doc_id}/reindex")
    from app.services import ingest

    ingest.drain()
    graph.drain()
    st = client.get(f"/api/v1/projects/{project['id']}/graph/status").json()
    assert len(calls) == 2 and st["processed"] == 2 and st["entities"] == 5


def test_deleting_a_document_removes_its_facts(client, project, monkeypatch):
    setup_graph(client, project, monkeypatch)
    docs = client.get(f"/api/v1/projects/{project['id']}/documents").json()["items"]
    sup = next(d for d in docs if d["filename"] == "suppliers.md")
    assert client.delete(f"/api/v1/documents/{sup['id']}").status_code == 200
    graph.prune(project["id"])
    names = {n["name"] for n in client.get(f"/api/v1/projects/{project['id']}/graph").json()["nodes"]}
    assert names == {"Anna Jansen", "Acme Corp", "Utrecht"}


def test_query_modes(client, project, monkeypatch):
    setup_graph(client, project, monkeypatch)
    pid = project["id"]
    from app.services.search import hybrid_search

    seeds = [h["chunk_id"] for h in hybrid_search(pid, "Who works at Acme?", 1).hits]
    local = graph.query_graph(pid, "Who works at Acme?", seeds, "local")
    assert "Acme Corp" in [e["name"] for e in local.entities]
    assert any({r["source"], r["target"]} == {"Anna Jansen", "Acme Corp"} for r in local.relations)
    glob = graph.query_graph(pid, "steel supply", [], "global")
    assert glob.relations and glob.relations[0]["keywords"] == "supply, steel"
    assert graph.query_graph(pid, "x", seeds, "naive").entities == []
    text = local.text(2000)
    assert text.startswith("Entities:") and "Relationships:" in text


def test_chat_uses_graph_context(client, project, monkeypatch):
    setup_graph(client, project, monkeypatch)
    prompts = []

    def fake_stream(system, messages, *a, **k):
        prompts.append(messages[-1]["content"])
        return iter(["Bolt Industries [1]"])

    monkeypatch.setattr(rag, "stream_chat", fake_stream)
    a = client.post(f"/api/v1/projects/{project['id']}/chat", json={"question": "Who supplies Acme Corp?"}).json()
    assert a["query_mode"] == "mix" and a["graph"]["entities"]
    assert "Knowledge graph of these documents" in prompts[0] and "Bolt Industries" in prompts[0]
    # graph-supported chunks are added as citable sources
    assert {s["filename"] for s in a["sources"]} == {"staff.md", "suppliers.md"}

    n = client.post(f"/api/v1/projects/{project['id']}/chat",
                    json={"question": "Who supplies Acme Corp?", "query_mode": "naive"}).json()
    assert n["query_mode"] == "naive" and n["graph"] is None and "Knowledge graph" not in prompts[1]

    client.patch(f"/api/v1/projects/{project['id']}", json={"query_mode": "global"})
    assert client.get(f"/api/v1/projects/{project['id']}").json()["query_mode"] == "global"
    client.delete(f"/api/v1/projects/{project['id']}/graph")
    st = client.get(f"/api/v1/projects/{project['id']}/graph/status").json()
    assert not st["enabled"] and st["entities"] == 0 and st["query_mode"] == "naive"


def test_unreachable_model_leaves_chunks_for_later(client, project, monkeypatch):
    from app.services.llm import LLMError

    def down(*a, **k):
        raise LLMError("Ollama is unreachable")

    monkeypatch.setattr(graph, "complete", down)
    # different text than DOC_A, so the extraction cache from other tests cannot answer
    upload(client, project["id"], "staff2.md", DOC_A + b" Anna Jansen joined in 2019.")
    client.post(f"/api/v1/projects/{project['id']}/graph/build")
    graph.drain()
    st = client.get(f"/api/v1/projects/{project['id']}/graph/status").json()
    assert st["remaining"] == 1 and st["failed"] == 0 and "unreachable" in st["last_error"]

    monkeypatch.setattr(graph, "complete", lambda *a, **k: "not json at all")
    client.post(f"/api/v1/projects/{project['id']}/graph/build")
    graph.drain()
    st = client.get(f"/api/v1/projects/{project['id']}/graph/status").json()
    assert st["failed"] == 1 and "Unusable" in st["last_error"]

    monkeypatch.setattr(graph, "complete", fake_extract([]))
    client.post(f"/api/v1/projects/{project['id']}/graph/build", params={"retry_failed": "true"})
    graph.drain()
    st = client.get(f"/api/v1/projects/{project['id']}/graph/status").json()
    assert st["failed"] == 0 and st["processed"] == 1 and st["entities"] == 3
