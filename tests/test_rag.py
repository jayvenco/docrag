from app.services import rag
from app.services.chunking import chunk_segments
from app.services.extract import Segment, extract_bytes, html_to_text
from app.services.search import fts_query
from tests.conftest import upload

HANDBOOK = b"""# Handbook
## Leave
Employees receive 26 days of paid annual leave.
## Notice period
The notice period is two months for the employee and three months for the employer.
"""


def test_chunking_overlap_and_positions():
    text = " ".join(f"Sentence number {i} talks about topic {i % 7}." for i in range(400))
    chunks = chunk_segments([Segment(text, page=3, location="page 3")], chunk_tokens=200, overlap_tokens=40)
    assert len(chunks) > 3
    assert all(c.page == 3 and c.location == "page 3" for c in chunks)
    assert all(c.tokens <= 220 for c in chunks)
    assert chunks[1].char_start < chunks[0].char_end  # overlap


def test_csv_and_html_extraction():
    ex = extract_bytes(b"name,city\nAnna,Utrecht\nBram,Gent\n", "people.csv")
    assert "name: Anna; city: Utrecht" in ex.segments[0].text and ex.segments[0].location == "rows 2-3"
    text, title = html_to_text("<html><title>T</title><script>x()</script><p>Hello <b>world</b></p></html>")
    assert title == "T" and "Hello world" in text and "x()" not in text


def test_fts_query_sanitises():
    assert fts_query('notice "period" OR drop;') == '"notice" OR "period" OR "drop"'


def test_upload_index_search_and_chat(client, project, monkeypatch):
    res = upload(client, project["id"], "handbook.md", HANDBOOK)
    doc_id = res["created"][0]["id"]
    doc = client.get(f"/api/v1/documents/{doc_id}").json()
    assert doc["status"] == "indexed" and doc["embedded"] and doc["chunk_count"] >= 1

    s = client.get(f"/api/v1/projects/{project['id']}/search", params={"q": "notice period employer"}).json()
    assert s["mode"] == "hybrid" and s["results"][0]["filename"] == "handbook.md"

    monkeypatch.setattr(rag, "stream_chat", lambda *a, **k: iter(["Three months ", "[1]."]))
    a = client.post(f"/api/v1/projects/{project['id']}/chat", json={"question": "Notice period employer?"}).json()
    assert a["answer"] == "Three months [1]." and a["sources"][0]["filename"] == "handbook.md"
    conv = client.get(f"/api/v1/conversations/{a['conversation_id']}").json()
    assert [m["role"] for m in conv["messages"]] == ["user", "assistant"]


def test_keyword_fallback_when_vectors_unavailable(client, project, qdrant):
    upload(client, project["id"], "handbook.md", HANDBOOK)
    qdrant.online = False
    s = client.get(f"/api/v1/projects/{project['id']}/search", params={"q": "annual leave"}).json()
    assert s["mode"] == "keyword" and s["warning"] and s["results"]


def test_unreachable_llm_is_reported(client, project, monkeypatch):
    upload(client, project["id"], "handbook.md", HANDBOOK)
    from app.services.llm import LLMError

    def boom(*a, **k):
        raise LLMError("Ollama is unreachable")
        yield  # pragma: no cover

    monkeypatch.setattr(rag, "stream_chat", boom)
    a = client.post(f"/api/v1/projects/{project['id']}/chat", json={"question": "annual leave?"}).json()
    assert a["error"] == "Ollama is unreachable" and a["sources"]


def test_duplicate_and_unsupported_uploads(client, project):
    upload(client, project["id"], "a.md", b"hello world document")
    r = upload(client, project["id"], "b.md", b"hello world document")
    assert r["skipped"][0]["reason"].startswith("duplicate")
    r = upload(client, project["id"], "evil.exe", b"MZ")
    assert r["skipped"][0]["reason"] == "unsupported file type"


def test_embedding_model_change_requires_reindex(client, project):
    upload(client, project["id"], "a.md", b"some text about apples")
    client.patch("/api/v1/settings", json={"embedding_model": "other-model"})
    assert client.get("/api/v1/index").json()["needs_reindex"] is True
    r = client.post("/api/v1/index/reindex").json()
    assert r["needs_reindex"] is False and r["indexed_model"] == "other-model"
    client.patch("/api/v1/settings", json={"embedding_model": "nomic-embed-text"})
    client.post("/api/v1/index/reindex")


def test_folder_source_sync(client, project, tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "one.md").write_text("Archive file about bicycles")
    (tmp_path / "sub" / "two.txt").write_text("Nested archive file about trains")
    (tmp_path / "skip.bin").write_bytes(b"\0")
    s = client.post(f"/api/v1/projects/{project['id']}/sources",
                    json={"name": "Archive", "kind": "folder", "path": str(tmp_path), "schedule": "manual"}).json()
    assert client.post(f"/api/v1/sources/{s['id']}/test").json()["files"] == 2
    from app.services import ingest, sources

    assert sources.sync_source(s["id"])["added"] == 2
    ingest.drain()
    (tmp_path / "one.md").unlink()
    assert sources.sync_source(s["id"])["removed"] == 1
    docs = client.get(f"/api/v1/projects/{project['id']}/documents").json()["items"]
    assert [d["filename"] for d in docs] == ["sub/two.txt"]
