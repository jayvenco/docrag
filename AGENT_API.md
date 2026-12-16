# DocRag — API handbook for agents

Base URL: `http://<unraid-ip>:4949/api/v1` (with `BASE_PATH=/docrag`: `.../docrag/api/v1`).
All requests and responses are JSON unless noted. Full spec: `GET /api/openapi.json`; browsable docs at `/api/docs`.

## Authentication
Create a token in the web UI under **API tokens** (name + scope). Send it on every request:

```
Authorization: Bearer drg_…
Content-Type: application/json
```

- **read** scope: only `GET` requests. **write** scope: full management (everything below).
- Missing/invalid/revoked token → `401`. Wrong scope → `403`. Token management (`/tokens`) is only possible from the
  web UI, never with a token.
- Rate limit: 240 requests/minute per token (`API_RATE_LIMIT_PER_MINUTE`) → `429` with `Retry-After`.
- Connectivity check: `GET /status` → version, services, index state and which token you are using.

## Conventions
- **Lists** return `{"items": [...], "total": N}`; documents also accept `?limit=` (max 1000), `?offset=`, `?status=`,
  `?q=` (filename filter).
- **Create** → `201` with the object. **Update** = `PATCH` with only the changed fields → `200`.
  **Delete** → `{"deleted": true, "id": N}`.
- Errors: `{"detail": "..."}`; validation errors → `422` with `errors: [{field, message}]`; unknown id → `404`.
- Timestamps are ISO 8601 in UTC.
- Indexing is asynchronous: uploads return `status: "pending"`; poll `GET /documents/{id}` until `indexed`
  (`embedded: true` means it is in the vector index; `false` means keyword search only for now) or `error`.

## Endpoints
| Area | Method & path | Notes |
|---|---|---|
| Status | `GET /status` | version, Qdrant/Ollama health, index, queue, counts |
| Projects | `GET /projects` · `POST /projects` | body `{name, description?, color?, llm_provider?, llm_model?, system_prompt?, top_k?, graph_enabled?, query_mode?}` |
| | `GET/PATCH/DELETE /projects/{id}` | `llm_provider`: `ollama` \| `openai` \| `anthropic` \| `null` (= global default) |
| Documents | `GET /projects/{id}/documents` | filters above |
| | `POST /projects/{id}/documents` | **multipart**, field `files` (repeatable). Returns `{created, skipped}` |
| | `POST /projects/{id}/documents/url` | `{url}` — fetch and index a web page |
| | `GET /documents/{id}` · `DELETE /documents/{id}` | archive documents cannot be deleted individually |
| | `GET /documents/{id}/chunks[?around=chunk_id]` | chunk text with `page`, `location`, `char_start/end` |
| | `GET /documents/{id}/download` | original file (binary) |
| | `POST /documents/{id}/reindex` | extract + embed again |
| Search | `GET /projects/{id}/search?q=…&top_k=8&rerank=true` | hybrid (BM25 + vectors); `mode` tells which ran; `reranked` is true when the configured reranker reordered the results (`rerank_score` per result) |
| Chat | `POST /projects/{id}/chat` | `{question, conversation_id?, stream?}` → `{answer, sources[], conversation_id, message_id, provider, model, mode, warning, search_query, reranked, error}` (`search_query` is the rewritten query used for a follow-up, else empty) |
| Conversations | `GET /projects/{id}/conversations` | |
| | `GET/PATCH/DELETE /conversations/{id}` | `PATCH {title}`; GET includes messages with sources |
| Archives | `GET/POST /projects/{id}/sources` | `{name, kind: "folder"\|"smb", path, smb_host, smb_share, smb_username, smb_password, extensions, recursive, schedule: manual\|hourly\|daily\|weekly}` |
| | `PATCH/DELETE /sources/{id}` | |
| | `POST /sources/{id}/test` · `POST /sources/{id}/sync` | sync runs in the background (`202`) |
| Settings | `GET /settings` · `PATCH /settings` | secrets are masked (`••••1234`); sending a masked value keeps it |
| | `POST /settings/test` | `{target: qdrant\|ollama\|embedding\|ollama_llm\|openai\|anthropic, model?}` |
| | `GET /models` | providers, default models, models present in Ollama |
| Index | `GET /index` · `POST /index/reindex` · `POST /index/retry` | rebuild after an embedding model change |
| Backups | `GET /backups` · `POST /backups` | create now |
| | `GET /backups/{name}` (download) · `DELETE /backups/{name}` | |
| | `POST /backups/import` (multipart `file`) · `POST /backups/{name}/restore` | restore makes a safety copy first |
| Logs | `GET /logs?limit=&level=&q=` | newest first |
| Updates | `POST /updates/check` | GitHub release check |

### Knowledge graph
| What | Endpoint | Notes |
|---|---|---|
| Status | `GET /projects/{id}/graph/status` | `{enabled, query_mode, chunks, processed, failed, remaining, entities, relations, running, last_error, model}` |
| Build | `POST /projects/{id}/graph/build?retry_failed=false` | turns the graph on and extracts unprocessed chunks in the background |
| Delete | `DELETE /projects/{id}/graph` | removes the graph and turns it off |
| View | `GET /projects/{id}/graph?q=&limit=120` | `{nodes[{id,name,type,degree}], edges[{id,source,target,weight}], total_entities}` |
| Entity | `GET /projects/{id}/graph/entities/{entity_id}` | description, relationships and the chunks that mention it |

Projects accept `graph_enabled` and `query_mode` (`""`, `naive`, `local`, `global`, `mix`). Chat accepts
`query_mode` per question and returns `query_mode` and `graph` (`{entities[], relations[]}` that were used).

### Streaming chat
With `"stream": true` the response is `text/event-stream`. Each event is `data: {json}`:
`{"type":"meta","sources":[…],"conversation_id":…,"search_query":"…"}` → many `{"type":"token","text":"…"}` →
optional `{"type":"error","message":"…"}` → `{"type":"done","message_id":…}`.
Citations in the answer look like `[1]` and refer to `sources[].n`.

## Example
```bash
BASE=http://192.168.1.10:4949/api/v1
H=(-H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json")

curl -s -X POST "${H[@]}" $BASE/projects -d '{"name":"Contracts","llm_provider":"anthropic"}'
curl -s -H "Authorization: Bearer $TOKEN" -F files=@offer.pdf -F files=@terms.docx $BASE/projects/1/documents
curl -s "${H[@]}" "$BASE/projects/1/documents?status=pending"
curl -s -X POST "${H[@]}" $BASE/projects/1/chat -d '{"question":"What is the notice period?"}'
curl -s "${H[@]}" "$BASE/projects/1/search?q=penalty%20clause"
```
