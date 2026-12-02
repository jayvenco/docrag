"""Test setup: temporary data dir, no background threads, in-memory Qdrant and fake embeddings."""

import hashlib
import math
import os
import re
import tempfile

_TMP = tempfile.mkdtemp(prefix="docrag-test-")
os.environ.update(DATA_DIR=_TMP, DOCRAG_DISABLE_SCHEDULER="1", DOCRAG_DISABLE_WORKER="1", UPDATE_CHECK="false",
                  LOGIN_MAX_ATTEMPTS="3")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.services import ingest, search, vectorstore  # noqa: E402

DIM = 64
ORIGIN = {"origin": "http://testserver"}
PASSWORD = "Test-password-1"


def fake_vec(text: str) -> list[float]:
    v = [0.0] * DIM
    for w in re.findall(r"\w+", text.lower()):
        h = int(hashlib.md5(w.encode()).hexdigest(), 16)
        v[h % DIM] += 1.0
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def fake_embed(texts, kind="document", **_):
    return [fake_vec(t) for t in texts]


class FakeQdrantServer:
    def __init__(self):
        self.collections: dict[str, dict] = {}
        self.online = True

    def handle(self, method: str, path: str, json=None, **_):
        if not self.online:
            raise vectorstore.VectorStoreError("Qdrant is unreachable (test)")
        parts = path.split("?")[0].strip("/").split("/")
        if parts == ["collections"]:
            return {"result": {"collections": [{"name": n} for n in self.collections]}}
        name = parts[1]
        col = self.collections.get(name)
        if len(parts) == 2:
            if method == "GET":
                if col is None:
                    raise KeyError(path)
                return {"result": {"points_count": len(col["points"]),
                                   "config": {"params": {"vectors": {"size": col["size"]}}}}}
            if method == "PUT":
                self.collections[name] = {"size": json["vectors"]["size"], "points": {}}
                return {"result": True}
            if method == "DELETE":
                if col is None:
                    raise KeyError(path)
                del self.collections[name]
                return {"result": True}
        if col is None:
            raise KeyError(path)
        action = parts[2:]
        if action == ["index"]:
            return {"result": True}
        if action == ["points"]:
            for p in json["points"]:
                col["points"][p["id"]] = (p["vector"], p["payload"])
            return {"result": True}
        if action == ["points", "delete"]:
            cond = json["filter"]["must"][0]
            col["points"] = {k: v for k, v in col["points"].items() if v[1].get(cond["key"]) != cond["match"]["value"]}
            return {"result": True}
        if action == ["points", "query"]:
            pid = json["filter"]["must"][0]["match"]["value"]
            q = json["query"]
            scored = [(k, sum(a * b for a, b in zip(q, v))) for k, (v, pl) in col["points"].items()
                      if pl["project_id"] == pid]
            scored.sort(key=lambda x: x[1], reverse=True)
            return {"result": {"points": [{"id": k, "score": s} for k, s in scored[:json["limit"]] if s > 0]}}
        if action == ["points", "scroll"]:
            pts = [{"id": k, "vector": v, "payload": pl} for k, (v, pl) in col["points"].items()]
            return {"result": {"points": pts, "next_page_offset": None}}
        raise AssertionError(f"unhandled fake qdrant call {method} {path}")


@pytest.fixture()
def qdrant(monkeypatch):
    server = FakeQdrantServer()
    monkeypatch.setattr(vectorstore.Qdrant, "_req", lambda self, method, path, timeout=30, **kw:
                        server.handle(method, path, **kw))
    monkeypatch.setattr(ingest, "embed", fake_embed)
    monkeypatch.setattr(ingest, "probe_dimension", lambda *a, **k: DIM)
    monkeypatch.setattr(search, "embed", fake_embed)
    return server


@pytest.fixture()
def app_client():
    from app.main import app

    with TestClient(app) as client:
        yield client


def _login(client: TestClient) -> TestClient:
    from app.database import SessionLocal
    from app.models import User
    from app.security import hash_password

    with SessionLocal() as db:
        user = db.query(User).filter(User.username == "admin").first()
        if user.must_change_password:
            user.password_hash = hash_password(PASSWORD)
            user.must_change_password = False
            db.commit()
    from app.security import login_limiter

    login_limiter.reset("testclient")
    r = client.post("/login", data={"username": "admin", "password": PASSWORD}, headers=ORIGIN, follow_redirects=False)
    assert r.status_code == 303, r.text
    client.headers.update(ORIGIN)
    return client


@pytest.fixture()
def client(app_client, qdrant):
    return _login(app_client)


@pytest.fixture()
def project(client):
    return client.post("/api/v1/projects", json={"name": "Test project"}).json()


def upload(client, project_id, name, data: bytes):
    r = client.post(f"/api/v1/projects/{project_id}/documents", files=[("files", (name, data))])
    assert r.status_code == 201, r.text
    ingest.drain()
    return r.json()
