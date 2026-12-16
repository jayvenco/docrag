# DocRag — CLAUDE.md

Context for Claude Code. Keep this file current whenever the project changes.

## What this is
Docker app that can analyse and index documents (RAG). Multiple projects; upload pdf, csv, images, word, doc, md
(and web URLs). Select ChatGPT, Claude or local Ollama model (globally or per project). Upload documents or connect
an SMB document archive (mounted folder recommended, direct SMB optional). Qdrant vector DB (separate container).

Users: just me.

## Rules
- UI and all documentation are in **English**.
- Lightweight first: broad feature set welcome, but reasonable idle resource use and image as small as features allow
  (no vendor SDKs, Qdrant over REST, OCR only in the optional `WITH_OCR=true` build).
- Database: **sqlite** (WAL), data lives in `/app/data` (host: `/mnt/user/appdata/docrag/data`).
- Auth: password-protected login, default `admin`/`admin`, **forced password change on first login**.
- 5 themes (light, dark, nord, sand, ocean) and a font selector with 5 bundled fonts; no external CDNs.
- Container port 8000, default host port **4949**. Image: `ghcr.io/jayvenco/docrag`.
- Update docs (README, CHANGELOG, AGENT_API.md, docs/architecture.md) with every change; refresh screenshots in
  `docs/screenshots/` (`scripts/dev/screenshots.py`).
- Conventional commits, semantic version tags (`vX.Y.Z`, version lives in `app/__init__.py`).
- Single release flow: `main` -> `:latest`.
- No migration framework: new tables come from `create_all`; new columns on existing tables go in
  `ADDED_COLUMNS` in `app/database.py` (applied with `ALTER TABLE` at startup).

## Layout
- `app/` FastAPI app: `routers/` (pages + `/api/v1`), `services/` (extract, chunking, embeddings, vectorstore,
  search, rerank, llm, rag, graph (knowledge graph + its worker), ingest worker, sources, backup, scheduler), `templates/`, `static/` (vanilla JS/CSS, fonts).
- `unraid/` CA templates (`docrag.xml`, `docrag-qdrant.xml`, `icon.png`), `scripts/` (entrypoint, Unraid installer,
  `dev/` helpers), `docs/` (architecture, screenshots), `tests/`.

## Commands
- Run locally: `docker compose up --build` (http://localhost:4949)
- Tests: `pip install -r requirements-dev.txt && ruff check . && pytest`
- E2E against a running stack: `python scripts/dev/mock_ollama.py &` then
  `python scripts/dev/make_demo_docs.py demo-docs && python scripts/dev/e2e.py http://localhost:4949 demo-docs`
