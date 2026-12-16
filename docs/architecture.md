# Architecture

```
            browser / PWA / Hermes Agent (Bearer token)
                              │  HTTP :4949 → :8000
┌─────────────────────────────▼──────────────────────────────┐
│ docrag container (python:3.12-slim, uvicorn, non-root)      │
│  FastAPI ─ pages (Jinja2 + vanilla JS)  ─ /api/v1 (REST)    │
│     │                                                       │
│     ├─ ingest worker thread: extract → chunk → SQLite+FTS5  │
│     │                         → embed (Ollama) → Qdrant     │
│     ├─ scheduler thread: weekly backup, archive syncs,      │
│     │                    embedding retries, update check    │
│     └─ SQLite (WAL) /app/data/docrag.db, uploads/, logs/,   │
│                        backup/                              │
└──────┬──────────────────────┬──────────────────┬───────────┘
       │ REST :6333            │ HTTP :11434       │ HTTPS
┌──────▼───────┐       ┌───────▼───────┐   ┌───────▼─────────────┐
│ qdrant       │       │ Ollama        │   │ OpenAI / Anthropic   │
│ (2nd ctr)    │       │ embeddings +  │   │ (optional, answers   │
│ vectors      │       │ local chat    │   │  and image reading)  │
└──────────────┘       └───────────────┘   └──────────────────────┘
```

## Data model (SQLite)
`users`, `projects`, `sources` (folder/SMB archives), `documents`, `chunks` (+ `chunks_fts` FTS5 index kept in sync by
triggers), `conversations`, `messages` (with cited sources as JSON), `api_tokens` (SHA-256 hashes only), `settings`
(UI settings and internal state such as the index model/vector size).

## Ingestion
1. **Extract** (`services/extract.py`): pypdf per page, python-docx paragraphs + tables, antiword for `.doc`,
   CSV in groups of 25 rows rendered as `column: value`, Markdown/text as-is, web pages via a stdlib HTML-to-text
   parser, images through a vision model (default) or Tesseract (optional `WITH_OCR=true` build).
2. **Chunk** (`services/chunking.py`): sentence/paragraph-aware packing to ~600 tokens (≈4 chars/token) with ~80
   tokens overlap. Each chunk keeps `page`, `location` ("page 3", "rows 2-26"), `char_start/char_end`.
3. **Store**: chunks go to SQLite and the FTS5 index immediately → keyword search works right away.
4. **Embed**: batches of 32 via Ollama `/api/embed` (nomic models get `search_document:`/`search_query:` prefixes),
   upserted into one Qdrant collection `docrag_chunks` (cosine) with `project_id`/`document_id` payload indexes.
   If Ollama/Qdrant is down the document stays "keyword only" and the scheduler retries every ~10 minutes.

The index records `embedding_model` and `vector_size`. If the configured model changes (or the probed vector size
differs) the UI shows a **Re-index** banner; rebuilding recreates the collection and re-embeds stored chunks
without re-extracting files.

## Retrieval and answers
`services/search.py` runs BM25 (`bm25(chunks_fts)`) and a Qdrant query (filtered by project) and merges both with
**reciprocal rank fusion** (k=60). The top-k chunks are numbered `[1]…[k]` and sent with the question and the last
few turns to the generation model (`services/llm.py`: Ollama `/api/chat`, OpenAI `/chat/completions`, Anthropic
`/v1/messages`; all streamed over plain HTTP). The model must cite with `[n]`; the UI turns those into buttons that
open the exact chunk with its neighbours. Generation errors are shown with the sources that were found.
The model pickers for OpenAI and Anthropic are filled from each provider's `GET /v1/models` with the configured key
(`llm.list_models`, cached 10 minutes in memory; non-chat OpenAI models are filtered out). A missing or rejected key
falls back to a built-in suggestion list, and the fields stay free text.

## Archives
A source is either a folder inside the container (map an Unraid share read-only to e.g. `/app/archive`) or a direct
SMB share (`smbprotocol`, pure Python). A sync compares path, size and mtime: new files are added, changed ones
re-indexed, missing ones removed. Files are read in place, never copied.

## Backups
`services/backup.py` writes `docrag-backup-YYYYmmdd-HHMMSS.zip` to `/app/data/backup`:
`docrag.db` (SQLite online backup API), `vectors.bin` (compact export of all Qdrant points: id, payload ids and
float32 vector — independent of the Qdrant version), `uploads/` (optional) and `manifest.json`. Restore validates
the archive and DB integrity, writes a `docrag-prerestore-*` safety copy, copies the DB back through the backup API,
replaces uploads and re-imports the vectors (or marks documents for re-embedding).

## Security
bcrypt passwords; signed session cookie (HttpOnly, SameSite=Lax, Secure on HTTPS) bound to the password hash;
login rate limit per IP; Origin/Referer check on every cookie-authenticated non-GET request; CSP without inline
scripts, X-Frame-Options, nosniff, Referrer-Policy, HSTS on HTTPS; API tokens stored as SHA-256 hashes with
read/write scope and per-token rate limit; container drops to `PUID:PGID` via `setpriv`.
