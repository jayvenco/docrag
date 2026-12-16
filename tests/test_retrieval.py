"""Retrieval improvements inspired by LightRAG: section headings, follow-up rewriting, context budget,
content-hash based incremental re-indexing."""

import io
import os

from app.services import rag
from app.services.chunking import chunk_segments
from app.services.extract import extract_bytes, heading_marks
from tests.conftest import upload

GUIDE = b"""Intro text before any heading.

# Install
Download the image.

## Docker
```
# not a heading inside a code fence
docker run docrag
```
Run the container on port 4949.

# Backups
Backups run nightly.
"""


def test_markdown_heading_breadcrumbs():
    marks = heading_marks(GUIDE.decode())
    assert [m[1] for m in marks] == ["Install", "Install › Docker", "Backups"]
    ex = extract_bytes(GUIDE, "guide.md")
    chunks = chunk_segments(ex.segments, chunk_tokens=200, overlap_tokens=0)
    # one small chunk that starts before the first heading: labelled with the first heading inside it
    assert len(chunks) == 1 and chunks[0].location == "Install"


def test_chunks_carry_their_section():
    body = "\n".join(f"# Chapter {c}\n" + " ".join(f"Fact {c}-{i} is stated here." for i in range(60))
                     for c in range(3))
    ex = extract_bytes(body.encode(), "book.md")
    chunks = chunk_segments(ex.segments, chunk_tokens=200, overlap_tokens=20)
    assert len(chunks) > 3
    for c in chunks:
        first_fact = c.text.split("Fact ", 1)[1].split("-")[0] if "Fact " in c.text else None
        assert c.location.startswith("Chapter ")
        if first_fact and not c.text.startswith("# "):
            assert c.location == f"Chapter {first_fact}"


def test_docx_headings_become_locations():
    import docx

    d = docx.Document()
    d.add_heading("Policies", level=1)
    d.add_heading("Leave", level=2)
    d.add_paragraph("Employees receive 26 days of paid annual leave.")
    d.add_table(rows=1, cols=2).rows[0].cells[0].text = "cell"
    buf = io.BytesIO()
    d.save(buf)
    ex = extract_bytes(buf.getvalue(), "hr.docx")
    assert [m[1] for m in ex.segments[0].headings] == ["Policies", "Policies › Leave", "Tables"]
    chunks = chunk_segments(ex.segments, chunk_tokens=600)
    assert chunks[0].location == "Policies"


def test_fit_budget_keeps_best_and_renumbers():
    hits = [{"n": i, "text": "x" * 4000} for i in range(1, 6)]  # ~1000 tokens each
    kept = rag.fit_budget(hits, 2500)
    assert [h["n"] for h in kept] == [1, 2]
    assert len(rag.fit_budget(hits, 10)) == 1  # never empty


def test_rewrite_query(client, monkeypatch):
    calls = []

    def fake_complete(system, messages, **kw):
        calls.append(messages[0]["content"])
        return "notice period for the employer\n"

    monkeypatch.setattr(rag, "complete", fake_complete)
    assert rag.rewrite_query("and for the employer?", [], "ollama", "m") == "and for the employer?"
    assert not calls  # first question: no extra model call
    history = [{"role": "user", "content": "notice period employee?"}, {"role": "assistant", "content": "Two months"}]
    assert rag.rewrite_query("and for the employer?", history, "ollama", "m") == "notice period for the employer"
    assert "Two months" in calls[0]
    monkeypatch.setattr(rag, "complete", lambda *a, **k: "<think>hmm</think>\nSearch query: \"employer notice\"")
    assert rag.rewrite_query("and for the employer?", history, "ollama", "m") == "employer notice"

    from app.services.llm import LLMError

    def broken(*a, **k):
        raise LLMError("down")

    monkeypatch.setattr(rag, "complete", broken)
    assert rag.rewrite_query("and for the employer?", history, "ollama", "m") == "and for the employer?"


def test_follow_up_chat_searches_rewritten_query(client, project, monkeypatch):
    upload(client, project["id"], "handbook.md", b"# Leave\nEmployees receive 26 days of paid annual leave.\n"
                                                 b"# Notice\nThe notice period is three months for the employer.")
    monkeypatch.setattr(rag, "stream_chat", lambda *a, **k: iter(["ok [1]"]))
    first = client.post(f"/api/v1/projects/{project['id']}/chat", json={"question": "annual leave?"}).json()
    assert first["search_query"] == ""
    monkeypatch.setattr(rag, "complete", lambda *a, **k: "employer notice period")
    a = client.post(f"/api/v1/projects/{project['id']}/chat",
                    json={"question": "and that other thing?", "conversation_id": first["conversation_id"]}).json()
    assert a["search_query"] == "employer notice period" and a["sources"]
    client.patch("/api/v1/settings", json={"query_rewrite": False})
    b = client.post(f"/api/v1/projects/{project['id']}/chat",
                    json={"question": "and that other thing?", "conversation_id": first["conversation_id"]}).json()
    assert b["search_query"] == ""
    client.patch("/api/v1/settings", json={"query_rewrite": True})


def test_sync_skips_unchanged_content(client, project, tmp_path, monkeypatch):
    f = tmp_path / "notes.md"
    f.write_text("# Bikes\nArchive file about bicycles")
    s = client.post(f"/api/v1/projects/{project['id']}/sources",
                    json={"name": "Archive", "kind": "folder", "path": str(tmp_path), "schedule": "manual"}).json()
    from app.services import ingest, sources

    sources.sync_source(s["id"])
    ingest.drain()
    doc = client.get(f"/api/v1/projects/{project['id']}/documents").json()["items"][0]
    assert doc["status"] == "indexed" and doc["embedded"]

    extracted = []
    real = ingest.extract_bytes
    monkeypatch.setattr(ingest, "extract_bytes", lambda *a, **k: extracted.append(1) or real(*a, **k))
    st = f.stat()
    os.utime(f, (st.st_atime, st.st_mtime + 100))  # touched, same content
    assert sources.sync_source(s["id"])["updated"] == 1
    ingest.drain()
    doc2 = client.get(f"/api/v1/documents/{doc['id']}").json()
    assert not extracted and doc2["status"] == "indexed" and doc2["embedded"]

    f.write_text("# Bikes\nArchive file about bicycles and trains")
    sources.sync_source(s["id"])
    ingest.drain()
    assert extracted and client.get(f"/api/v1/documents/{doc['id']}").json()["chunk_count"] == 1
