# Changelog

All notable changes to DocRag are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- `installation.sh`: guided Unraid installer that asks for storage, port, time zone, Ollama (external or a bundled
  `docrag-ollama` container with optional NVIDIA GPU and automatic model pulls), answer model, API keys, a document
  share and a sub-path, then installs or updates DocRag + Qdrant. `--yes` runs unattended. Works from the Unraid User Scripts plugin via a `SETTINGS` block at the top.
- `scripts/install-unraid.sh` now keeps `OLLAMA_MODEL` on update and accepts `CLEAR_<VAR>=1` to drop a stored value, and `DATA_DIR`/`QDRANT_DIR` for host folders outside `<appdata>/{data,qdrant}` (kept automatically by `installation.sh` on update). The Unraid template gains `OLLAMA_MODEL`.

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
