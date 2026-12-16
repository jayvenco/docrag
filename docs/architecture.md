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
   CSV in groups of 25 rows rendered as `column: value`, Markdown/text as-is (Markdown `#` headings and Word heading
   styles are recorded as section breadcrumbs such as `Install › Docker`), web pages via a stdlib HTML-to-text
   parser, images through a vision model (default) or Tesseract (optional `WITH_OCR=true` build).
2. **Chunk** (`services/chunking.py`): sentence/paragraph-aware packing to ~600 tokens (≈4 chars/token) with ~80
   tokens overlap. Each chunk keeps `page`, `location` ("page 3", "rows 2-26", or the section breadcrumb for
   Markdown/Word), `char_start/char_end`.
3. **Store**: chunks go to SQLite and the FTS5 index immediately → keyword search works right away.
4. **Embed**: batches of 32 via Ollama `/api/embed` (nomic models get `search_document:`/`search_query:` prefixes;
   Markdown/Word chunks are embedded with their section breadcrumb in front, so a passage keeps its context),
   upserted into one Qdrant collection `docrag_chunks` (cosine) with `project_id`/`document_id` payload indexes.
   If Ollama/Qdrant is down the document stays "keyword only" and the scheduler retries every ~10 minutes.

The index records `embedding_model` and `vector_size`. If the configured model changes (or the probed vector size
differs) the UI shows a **Re-index** banner; rebuilding recreates the collection and re-embeds stored chunks
without re-extracting files.

## Retrieval and answers
`services/search.py` runs BM25 (`bm25(chunks_fts)`) and a Qdrant query (filtered by project) and merges both with
**reciprocal rank fusion** (k=60). In a conversation, a follow-up question is first rewritten by the chat model into a
standalone search query using the recent turns (setting `query_rewrite`, on by default; the original question is used
if that call fails). With reranking on (`services/rerank.py`, setting
`rerank_mode`: `endpoint` or `llm`), a wider pool of fused candidates (3× top-k, 20–50) is scored against the query
by a rerank API (Cohere-style `{query, documents}` first, TEI-style `{query, texts}` as fallback; plain HTTP, no SDK)
or by the chat model in one JSON-scoring call, and the best top-k are kept; any failure keeps the RRF order with a
warning. The chunks are then cut to the context budget (`max_context_tokens`, default 6000, best-ranked
first, at least one), numbered `[1]…[k]` and sent with the question and the last
few turns to the generation model (`services/llm.py`: Ollama `/api/chat`, OpenAI `/chat/completions`, Anthropic
`/v1/messages`; all streamed over plain HTTP). The model must cite with `[n]`; the UI turns those into buttons that
open the exact chunk with its neighbours. Generation errors are shown with the sources that were found.

## Knowledge graph (optional)
`services/graph.py`, inspired by LightRAG. Tables: `graph_entities` (per project, unique normalised name),
`graph_relations` (undirected pair), `graph_mentions` / `graph_relation_mentions` (one row per chunk with that
chunk's description, keywords and strength), `graph_chunk_state` (processed / failed per chunk) and `graph_cache`
(extraction results by SHA-256 of prompt version, model, section and chunk text). FTS5 indexes `graph_entities_fts`
(names) and `graph_rel_fts` (relationship keywords + descriptions). Because every fact hangs off a chunk with
`ON DELETE CASCADE`, re-indexing or deleting a document removes exactly its facts; orphans are pruned after builds
and every ~10 minutes. New columns on `projects` (`graph_enabled`, `query_mode`) are added at startup by a small
`ALTER TABLE` step in `database.init_db`.

Indexing: a separate `graph-worker` thread takes graph-enabled projects and sends each unprocessed chunk once to the
extraction model (`graph_provider`/`graph_model`, default the chat model) with a JSON prompt (entities: name, type,
description; relations: source, target, keywords, description, strength). Replies are parsed tolerantly (code fences,
`<think>` blocks, one retry for broken JSON). An unreachable model pauses the build without marking chunks failed;
the scheduler and the ingest worker resume it.

Querying (`rag.answer_stream`, mode from the request, the project or `mix` when the graph is on):
- `naive`: chunks only.
- `local`: entities mentioned in the best chunks (rank-weighted) plus entity-name FTS matches on the query, with
  their strongest 1-hop relationships.
- `global`: relationship FTS matches (keywords/descriptions) plus relationships in the best chunks, with their
  endpoint entities.
- `mix`: both. The graph facts (≤30 % of the context budget) are sent before the numbered sources as background; the
  chunks that support the top entities/relationships are added as extra numbered sources so answers stay citable.

## Archives
A source is either a folder inside the container (map an Unraid share read-only to e.g. `/app/archive`) or a direct
SMB share (`smbprotocol`, pure Python). A sync compares path, size and mtime: new files are added, changed ones
re-indexed, missing ones removed. A changed file whose SHA-256 still matches the indexed content (only the timestamp
moved, e.g. after a copy or restore) keeps its chunks and vectors instead of being re-extracted and re-embedded. Files are read in place, never copied.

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
