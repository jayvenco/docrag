"""Seed demo data into a fresh DocRag and capture README screenshots into docs/screenshots/.

Usage: python scripts/dev/screenshots.py http://localhost:4949 demo-docs [chrome]
Needs an Ollama-compatible server for the container (see mock_ollama.py) for embeddings and chat.
"""

import sys
import time
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

BASE = sys.argv[1]
DOCS = Path(sys.argv[2])
CHANNEL = sys.argv[3] if len(sys.argv) > 3 else None
OUT = Path(__file__).resolve().parents[2] / "docs" / "screenshots"
OUT.mkdir(parents=True, exist_ok=True)
PW = "Demo-pass-2026"
ORIGIN = {"origin": BASE}

c = httpx.Client(base_url=BASE, timeout=600, headers=ORIGIN)
r = c.post("/login", data={"username": "admin", "password": "admin"})
if r.status_code == 303 and r.headers["location"].endswith("/account/password"):
    c.post("/account/password", data={"current": "admin", "new": PW, "confirm": PW, "username": "admin"})
else:
    c.post("/login", data={"username": "admin", "password": PW})

if not c.get("/api/v1/projects").json()["items"]:
    c.patch("/api/v1/settings", json={"ollama_url": "http://host.docker.internal:11500", "embedding_model": "mock-embed",
                                      "ollama_model": "gemma4:e2b", "image_mode": "vision"})
    p = c.post("/api/v1/projects", json={"name": "Company handbook", "color": "#0f766e",
                                         "description": "HR policies, supplier contracts, safety manual and IT assets."}).json()
    c.post("/api/v1/projects", json={"name": "Research papers", "color": "#7c3aed",
                                     "description": "Literature on retrieval-augmented generation."})
    c.post("/api/v1/projects", json={"name": "Home admin", "color": "#ea580c", "llm_provider": "anthropic",
                                     "description": "Insurance policies, invoices and warranties."})
    c.post(f"/api/v1/projects/{p['id']}/documents", files=[("files", (f.name, f.read_bytes())) for f in sorted(DOCS.iterdir())])
    for _ in range(150):
        items = c.get(f"/api/v1/projects/{p['id']}/documents").json()["items"]
        if all(d["status"] in ("indexed", "error") and (d["embedded"] or d["status"] == "error") for d in items):
            break
        time.sleep(2)
    c.post(f"/api/v1/projects/{p['id']}/chat", json={"question": "What is the notice period, and how much leave do employees get?"})
    c.post(f"/api/v1/projects/{p['id']}/chat", json={"question": "When are the evacuation drills?"})
    c.post("/api/v1/tokens", json={"name": "Hermes Agent", "scope": "write"})
    c.post("/api/v1/tokens", json={"name": "Read-only dashboard", "scope": "read"})
    c.post("/api/v1/backups")

pid = c.get("/api/v1/projects").json()["items"][0]["id"]
conv = c.get(f"/api/v1/projects/{pid}/conversations").json()["items"][-1]["id"]
cookies = [{"name": k, "value": v, "url": BASE} for k, v in c.cookies.items()]


def shot(page, name, path, theme="light", wait=1200, full=False, action=None):
    c.patch("/api/v1/me/preferences", json={"theme": theme})
    page.goto(BASE + path)
    page.wait_for_timeout(wait)
    if action:
        action(page)
        page.wait_for_timeout(800)
    page.screenshot(path=str(OUT / name), full_page=full)
    print("saved", name)


with sync_playwright() as pw:
    browser = pw.chromium.launch(channel=CHANNEL)
    ctx = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=2)
    ctx.add_cookies(cookies)
    page = ctx.new_page()
    shot(page, "01-dashboard.png", "/")
    shot(page, "02-chat.png", f"/projects/{pid}?tab=chat&c={conv}", wait=1800)
    shot(page, "03-documents.png", f"/projects/{pid}?tab=documents")

    def do_search(pg):
        pg.fill("#search-input", "notice period contract")
        pg.click("#search-form button")
        pg.wait_for_timeout(1500)
    shot(page, "04-search.png", f"/projects/{pid}?tab=search", action=do_search)

    def open_source(pg):
        pg.click(".source >> nth=0")
    shot(page, "05-source-viewer.png", f"/projects/{pid}?tab=chat&c={conv}", wait=1500, action=open_source)
    shot(page, "06-settings-models.png", "/settings#models")
    shot(page, "07-appearance.png", "/settings#appearance")
    shot(page, "08-backups.png", "/backups")
    shot(page, "09-api-tokens.png", "/tokens")
    shot(page, "10-api-docs.png", "/api/docs")
    shot(page, "11-dark-dashboard.png", "/", theme="dark")
    shot(page, "12-ocean-chat.png", f"/projects/{pid}?tab=chat&c={conv}", theme="ocean", wait=1800)
    c.patch("/api/v1/me/preferences", json={"theme": "light"})
    mob = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True)
    mob.add_cookies(cookies)
    mp = mob.new_page()
    shot(mp, "13-mobile-chat.png", f"/projects/{pid}?tab=chat&c={conv}", wait=1800)
    login_ctx = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=2)
    lp = login_ctx.new_page()
    lp.goto(BASE + "/login")
    lp.wait_for_timeout(600)
    lp.screenshot(path=str(OUT / "00-login.png"))
    print("saved 00-login.png")
    browser.close()
