"""End-to-end check against a running DocRag (default http://localhost:4949).

Expects the demo documents (make_demo_docs.py) and an Ollama-compatible server reachable by the
container at OLLAMA (default the mock on host.docker.internal:11500). Usage:
  python scripts/dev/e2e.py http://localhost:4949 demo-docs [chat_model]
"""

import json
import sys
import time
from pathlib import Path

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:4949"
DOCS = Path(sys.argv[2] if len(sys.argv) > 2 else "demo-docs")
CHAT_MODEL = sys.argv[3] if len(sys.argv) > 3 else "gemma4:e2b"
NEWPW = "Demo-pass-2026"
ORIGIN = {"origin": BASE}
transport = httpx.HTTPTransport(retries=2)
c = httpx.Client(base_url=BASE, follow_redirects=False, timeout=600, transport=transport)


def ok(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg, flush=True)
    if not cond:
        sys.exit(1)


r = c.post("/login", data={"username": "admin", "password": "admin"}, headers=ORIGIN)
if r.status_code == 303:
    ok(r.headers["location"].endswith("/account/password"), "default login forces password change")
    r = c.post("/account/password", headers=ORIGIN,
               data={"current": "admin", "new": NEWPW, "confirm": NEWPW, "username": "admin"})
    ok(r.status_code == 303, "password changed")
else:
    ok(c.post("/login", data={"username": "admin", "password": NEWPW}, headers=ORIGIN).status_code == 303, "login")
ok(c.get("/").status_code == 200, "dashboard loads")
ok(c.post("/api/v1/projects", json={"name": "x"}).status_code == 403, "cookie POST without Origin blocked (CSRF)")

ok(c.patch("/api/v1/settings", headers=ORIGIN, json={
    "ollama_url": "http://host.docker.internal:11500", "embedding_model": "mock-embed", "ollama_model": CHAT_MODEL,
    "llm_provider": "ollama", "image_mode": "vision", "vision_model": CHAT_MODEL}).status_code == 200, "settings saved")
p = c.post("/api/v1/projects", headers=ORIGIN, json={"name": "Company docs", "color": "#2563eb",
                                                 "description": "Handbook, contracts and manuals"}).json()
files = [("files", (f.name, f.read_bytes())) for f in sorted(DOCS.iterdir())]
r = c.post(f"/api/v1/projects/{p['id']}/documents", headers=ORIGIN, files=files).json()
ok(len(r["created"]) == len(files), f"uploaded {len(files)} files ({[d['kind'] for d in r['created']]})")
r2 = c.post(f"/api/v1/projects/{p['id']}/documents", headers=ORIGIN, files=files[:1]).json()
ok(r2["skipped"] and "duplicate" in r2["skipped"][0]["reason"], "duplicate upload detected")
for _ in range(300):
    docs = c.get(f"/api/v1/projects/{p['id']}/documents").json()["items"]
    if all(d["status"] == "error" or (d["status"] == "indexed" and d["embedded"]) for d in docs):
        break
    time.sleep(2)
for d in docs:
    print(f"   {d['filename']:16} {d['status']:9} embedded={d['embedded']} chunks={d['chunk_count']} {d['error'][:90]}")
ok(all(d["status"] == "indexed" and d["embedded"] for d in docs), "all documents indexed and embedded")
s = c.get(f"/api/v1/projects/{p['id']}/search", params={"q": "notice period employer"}).json()
ok(s["mode"] == "hybrid" and s["results"][0]["filename"] == "handbook.md", f"hybrid search (mode={s['mode']})")
ok(c.get(f"/api/v1/documents/{s['results'][0]['document_id']}/chunks").json()["items"], "chunks endpoint")
a = c.post(f"/api/v1/projects/{p['id']}/chat", headers=ORIGIN,
           json={"question": "How long is the notice period for the employer?"}).json()
print("   answer:", a["answer"][:300].replace("\n", " "))
ok(a["sources"] and not a.get("error"), f"chat answered with {len(a['sources'])} sources ({a.get('model')})")
with c.stream("POST", f"/api/v1/projects/{p['id']}/chat", headers=ORIGIN, json={
        "question": "When is the evacuation drill?", "stream": True, "conversation_id": a["conversation_id"]}) as resp:
    evs = [json.loads(line[5:]) for line in resp.iter_lines() if line.startswith("data:")]
ok(evs[0]["type"] == "meta" and evs[-1]["type"] == "done" and any(e["type"] == "token" for e in evs), "SSE chat")
ok(len(c.get(f"/api/v1/conversations/{a['conversation_id']}").json()["messages"]) == 4, "conversation stored")

t = c.post("/api/v1/tokens", headers=ORIGIN, json={"name": "Hermes Agent", "scope": "read"}).json()
h = {"Authorization": f"Bearer {t['token']}"}
ok(httpx.get(f"{BASE}/api/v1/projects", headers=h).status_code == 200, "read token can GET")
ok(httpx.post(f"{BASE}/api/v1/projects", headers=h, json={"name": "no"}).status_code == 403, "read token can't POST")
ok(httpx.get(f"{BASE}/api/v1/tokens", headers=h).status_code == 403, "tokens cannot manage tokens")
w = c.post("/api/v1/tokens", headers=ORIGIN, json={"name": "writer", "scope": "write"}).json()
hw = {"Authorization": f"Bearer {w['token']}"}
ok(httpx.post(f"{BASE}/api/v1/projects", headers=hw, json={"name": "Via API"}).status_code == 201, "write token")
c.post(f"/api/v1/tokens/{w['id']}/revoke", headers=ORIGIN)
ok(httpx.get(f"{BASE}/api/v1/projects", headers=hw).status_code == 401, "revoked token rejected")

b = c.post("/api/v1/backups", headers=ORIGIN).json()
lst = c.get("/api/v1/backups").json()["items"]
ok(any(x["name"] == b["name"] and x["has_vectors"] for x in lst), f"backup with vectors: {b['name']} ({b['size']} B)")
ok(c.get(f"/api/v1/backups/{b['name']}").status_code == 200, "backup download")
c.patch(f"/api/v1/projects/{p['id']}", headers=ORIGIN, json={"name": "Renamed after backup"})
res = c.post(f"/api/v1/backups/{b['name']}/restore", headers=ORIGIN).json()
ok(res.get("vectors") == "restored", f"restore ok, safety copy {res.get('safety_copy')}")
c.post("/login", data={"username": "admin", "password": NEWPW}, headers=ORIGIN)
ok(c.get(f"/api/v1/projects/{p['id']}").json()["name"] == "Company docs", "restored data is back")
s2 = c.get(f"/api/v1/projects/{p['id']}/search", params={"q": "evacuation drill"}).json()
ok(s2["mode"] == "hybrid" and s2["results"], "vector search works after restore")
prefs = {"theme": "ocean", "font": "lato"}
ok(c.patch("/api/v1/me/preferences", headers=ORIGIN, json=prefs).status_code == 200, "prefs")
page = c.get("/").text
ok('data-theme="ocean"' in page and 'data-font="lato"' in page, "theme/font persist on reload")
c.patch("/api/v1/me/preferences", headers=ORIGIN, json={"theme": "light", "font": "inter"})
print("ALL E2E CHECKS PASSED")
