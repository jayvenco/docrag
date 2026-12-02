import httpx

from tests.conftest import upload


def test_openapi_and_docs(client):
    spec = client.get("/api/openapi.json").json()
    assert "/api/v1/projects" in spec["paths"] and spec["components"]["securitySchemes"]["bearerAuth"]
    assert "/login" not in spec["paths"]
    assert client.get("/api/docs").status_code == 200


def test_token_scopes(client):
    read = client.post("/api/v1/tokens", json={"name": "reader", "scope": "read"}).json()
    write = client.post("/api/v1/tokens", json={"name": "writer", "scope": "write"}).json()
    anon = httpx.Client(transport=client._transport, base_url="http://testserver")
    hr = {"Authorization": f"Bearer {read['token']}"}
    hw = {"Authorization": f"Bearer {write['token']}"}
    assert anon.get("/api/v1/projects", headers=hr).status_code == 200
    assert anon.post("/api/v1/projects", headers=hr, json={"name": "x"}).status_code == 403
    assert anon.post("/api/v1/projects", headers=hw, json={"name": "via token"}).status_code == 201
    assert anon.get("/api/v1/tokens", headers=hw).status_code == 403
    tokens = client.get("/api/v1/tokens").json()["items"]
    assert any(t["name"] == "reader" and t["last_used_at"] for t in tokens)
    client.post(f"/api/v1/tokens/{read['id']}/revoke")
    assert anon.get("/api/v1/projects", headers=hr).status_code == 401
    assert anon.get("/api/v1/projects", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_project_crud_and_validation(client):
    p = client.post("/api/v1/projects", json={"name": "  CRUD  ", "color": "#AABBCC"}).json()
    assert p["name"] == "CRUD" and p["color"] == "#aabbcc"
    assert client.post("/api/v1/projects", json={"name": ""}).status_code == 422
    assert client.post("/api/v1/projects", json={"name": "x", "color": "red"}).status_code == 422
    r = client.patch(f"/api/v1/projects/{p['id']}", json={"llm_provider": "anthropic", "llm_model": "claude-opus-5-5"})
    assert r.json()["llm_provider"] == "anthropic"
    assert client.patch(f"/api/v1/projects/{p['id']}", json={"llm_provider": "gemini"}).status_code == 422
    assert client.delete(f"/api/v1/projects/{p['id']}").json()["deleted"]
    assert client.get(f"/api/v1/projects/{p['id']}").status_code == 404


def test_settings_masking_and_validation(client):
    client.patch("/api/v1/settings", json={"anthropic_api_key": "sk-ant-secret-1234"})
    s = client.get("/api/v1/settings").json()
    assert s["anthropic_api_key"].startswith("••••") and "secret" not in s["anthropic_api_key"]
    client.patch("/api/v1/settings", json={"anthropic_api_key": s["anthropic_api_key"]})  # masked = unchanged
    from app.services import settings_store

    assert settings_store.get("anthropic_api_key") == "sk-ant-secret-1234"
    assert client.patch("/api/v1/settings", json={"chunk_size": 5}).status_code == 422
    assert client.patch("/api/v1/settings", json={"ollama_url": "ftp://x"}).status_code == 422


def test_document_download_chunks_delete(client, project):
    doc = upload(client, project["id"], "note.txt", b"A short note about the moon.")["created"][0]
    assert client.get(f"/api/v1/documents/{doc['id']}/download").content == b"A short note about the moon."
    assert client.get(f"/api/v1/documents/{doc['id']}/chunks").json()["items"][0]["text"].startswith("A short")
    assert client.delete(f"/api/v1/documents/{doc['id']}").json()["deleted"]


def test_logs_and_status(client):
    assert isinstance(client.get("/api/v1/logs").json()["items"], list)
    st = client.get("/api/v1/status").json()
    assert st["version"] and "counts" in st
