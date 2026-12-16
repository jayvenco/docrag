# Changelog

All notable changes to DocRag are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- Save uploads into a mapped folder instead of the data volume: **Save to** on the Documents tab (with optional sub-folder), **Move to folder** for existing uploads, `source_id`/`subfolder` on upload and `POST /documents/{id}/move` in the API. Folder archives report `writable`; `GET /folders` lists the folders mapped into the container and the archive dialog suggests them.
- Unraid template: optional read/write *Documents folder* mapping (`/app/documents`).
- Own icons for the Unraid templates: `unraid/icon.svg`/`icon.png` for DocRag and `unraid/icon-qdrant.svg`/`icon-qdrant.png` for the Qdrant container, rendered by `scripts/render_icons.py`.

### Changed
- Unraid template: `QDRANT_URL` is the only required field (no example IP pre-filled), `OLLAMA_URL` is optional and defaults to Ollama on the Unraid host (`--add-host=host.docker.internal:host-gateway`), the archive path uses `ro,slave` so Unassigned Devices SMB/NFS mounts work, plus `Requires`, `ReadMe` and an `OLLAMA_MODEL` variable.
- README: template install via Template URL, `templates-user` or Template Repositories.

## [1.0.0] - 2026-11-30

### Added
- Projects with their own documents, archives, conversations and optional model override.
- Uploads for PDF, Word (.docx and legacy .doc), CSV/TSV, Markdown/text and images (Tesseract OCR), plus web pages by URL.
- Archive sync from a mounted folder (recommended) or a direct SMB share, on demand or hourly/daily/weekly.
- Chunking (~600 tokens with overlap) that records page, row range and character offsets for every chunk.
- Hybrid retrieval: SQLite FTS5 (BM25) keywords plus Qdrant vectors, merged with reciprocal rank fusion.
- Streaming chat with inline citations and a source viewer; answers from Ollama, OpenAI (ChatGPT) or Anthropic (Claude).
- Embeddings from Ollama (default `nomic-embed-text`); the index remembers model and vector size and offers a re-index when they change.
- Graceful degradation: keyword search keeps working when Ollama or Qdrant is unreachable; embeddings are retried automatically.
- Weekly automatic backups (keep 2, configurable) with the SQLite online backup API, a compact vector export from Qdrant and uploads; create, download, import and restore with a safety copy.
- REST API under `/api/v1` with named Bearer tokens (read/write scope, revoke, last used), OpenAPI at `/api/openapi.json` and an offline docs page at `/api/docs`.
- Login with forced password change for the default `admin`/`admin` account, bcrypt hashing, rate limiting, CSRF/Origin checks and security headers.
- Five themes (Light, Dark, Nord, Sand, Ocean) and five bundled fonts (Inter, Roboto, Open Sans, Lato, System UI), saved per user.
- Dashboard with service status, log viewer, About page with update notice, keyboard shortcuts, PWA support.
- `/health` and `/ready` endpoints, Docker HEALTHCHECK, PUID/PGID/TZ, non-root runtime, base path and reverse-proxy support.
- Unraid template, one-command install script, Docker Compose with Qdrant, GitHub Actions for CI and GHCR publishing.
