# Changelog

All notable changes to DocRag are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- Follow-up questions are rewritten into a standalone search query from the recent conversation before searching
  (Settings → Chunking & retrieval, on by default). The chat shows the query that was searched; the API returns it as
  `search_query`.
- Optional reranking (Settings → Index & retrieval → Reranking): hybrid search gathers a wider candidate pool (3× top-k, 20–50)
  and a reranker keeps the best ones. Works with any rerank API (Hugging Face TEI `…/rerank`, or Cohere-style
  `…/v1/rerank` from Infinity, llama.cpp, vLLM, Jina, Cohere) or with the chat model itself. Falls back to the search
  order if the reranker fails. Chat shows a "reranked" badge; sources carry `rerank_score`; `GET /search` takes
  `rerank=false` to skip it.
- Knowledge graph per project (LightRAG-style, opt-in on the project's new **Graph** tab): an extraction model reads
  every chunk once and records entities (people, organisations, places, products, concepts…) and their relationships.
  Chat retrieval modes `mix` (default with a graph), `local` (entities and neighbours), `global` (relationships and
  themes) and `naive` (chunks only), per project or per question (`query_mode`). Graph facts go in front of the
  numbered sources and the chunks behind them are added as extra citable sources. Interactive graph view with entity
  details, progress, retry and delete. Extraction runs in its own background worker (resumable, paused while the
  model is unreachable), results are cached so re-indexing unchanged text needs no model calls, and deleting or
  re-indexing a document removes exactly its facts. Extraction model under Settings → Index & retrieval.
  New API: `GET/POST/DELETE /projects/{id}/graph…`.
- Context budget (`max_context_tokens`, default 6000): only the best-ranked sources that fit are sent to the model.
- Markdown headings and Word heading styles are kept as section breadcrumbs (`Install › Docker`) on every chunk: shown
  as the source location, given to the model and embedded with the chunk. Re-index existing Markdown/Word documents
  to get them.

### Changed
- Archive syncs no longer re-extract and re-embed a file whose timestamp changed but whose content (SHA-256) did not.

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
