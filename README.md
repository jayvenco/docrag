<p align="center"><img src="docs/logo.png" alt="DocRag" width="128"></p>

<h1 align="center">DocRag</h1>

<p align="center">Self-hosted document analysis and chat (RAG) for your NAS. Organise documents in projects, ask questions,
and get answers that cite the exact passages they came from — with local Ollama models, ChatGPT or Claude.</p>

<p align="center">
<a href="https://github.com/jayvenco/docrag/actions/workflows/ci.yml"><img src="https://github.com/jayvenco/docrag/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
<a href="https://github.com/jayvenco/docrag/actions/workflows/docker-publish.yml"><img src="https://github.com/jayvenco/docrag/actions/workflows/docker-publish.yml/badge.svg" alt="Docker image"></a>
<img src="https://img.shields.io/badge/image-ghcr.io%2Fjayvenco%2Fdocrag-0f766e" alt="ghcr.io/jayvenco/docrag">
</p>

[Screenshots](#screenshots) · [Features](#features) · [Install](#install) · [Configuration](#configuration) ·
[Update](#update) · [Backups](#backups) · [API](#api) · [Reverse proxy](#reverse-proxy-https) · [Tests](#tests)

## Screenshots

*All screenshots use demo data.*

| | |
|---|---|
| **Chat with cited sources** — streaming answers, every claim links to its passage<br>![Chat](docs/screenshots/02-chat.png) | **Dashboard** — projects and the health of Qdrant, Ollama and the answer model<br>![Dashboard](docs/screenshots/01-dashboard.png) |
| **Source viewer** — click a citation to see the cited chunk and its neighbours<br>![Source viewer](docs/screenshots/05-source-viewer.png) | **Documents** — drag-and-drop uploads, web pages, indexing status<br>![Documents](docs/screenshots/03-documents.png) |
| **Hybrid search** — keyword (BM25) and semantic ranks side by side<br>![Search](docs/screenshots/04-search.png) | **Models** — Ollama, OpenAI and Anthropic with connection tests<br>![Settings](docs/screenshots/06-settings-models.png) |
| **Appearance** — 5 themes and 5 bundled fonts, saved per user<br>![Appearance](docs/screenshots/07-appearance.png) | **Dark theme**<br>![Dark](docs/screenshots/11-dark-dashboard.png) |
| **Ocean theme**<br>![Ocean](docs/screenshots/12-ocean-chat.png) | **Backups** — weekly, with vectors; download, import, restore<br>![Backups](docs/screenshots/08-backups.png) |
| **API tokens** — named, read/write scope, last used, revoke<br>![Tokens](docs/screenshots/09-api-tokens.png) | **API docs** — offline, generated from the OpenAPI spec<br>![API docs](docs/screenshots/10-api-docs.png) |
| **Sign in**<br>![Login](docs/screenshots/00-login.png) | **On your phone (PWA)**<br><img src="docs/screenshots/13-mobile-chat.png" width="240"> |

## Features

- **Projects** — each with its own documents, archives, conversations, colour and optional model override.
- **Many sources** — PDF, Word (`.docx` and legacy `.doc`), CSV/TSV, Markdown/text, images and web pages (URL).
- **Document archives** — index a mounted share (recommended) or connect directly to an **SMB** share; sync on demand
  or hourly/daily/weekly. New, changed and deleted files are picked up automatically.
- **Solid retrieval** — ~600-token chunks with overlap; every chunk stores its file, page/row range and offsets.
  **Hybrid search** combines SQLite FTS5 (BM25) with Qdrant vectors via reciprocal rank fusion.
- **Answers with sources** — streaming chat, inline `[n]` citations, a source viewer and download of the original.
- **Your choice of model** — Ollama (local), OpenAI (ChatGPT) or Anthropic (Claude, default `claude-sonnet-5-5`),
  set globally or per project. Embeddings always run locally on Ollama (`nomic-embed-text` by default).
- **Safe re-indexing** — the index remembers its embedding model and vector size and offers a one-click rebuild
  when they change.
- **Graceful when things are offline** — keyword search keeps working without Ollama/Qdrant; embeddings are retried.
- **Backups** — weekly (keep 2, configurable) using the SQLite online backup API, including the vectors and uploads.
  Create, download, import and restore (with an automatic safety copy).
- **REST API for agents** (Hermes Agent) — Bearer tokens with read/write scope, OpenAPI spec and offline docs.
- **Secure by default** — forced password change, bcrypt, login rate limiting, CSRF/Origin checks, CSP and
  security headers, non-root container.
- **Pleasant to use** — 5 themes (Light, Dark, Nord, Sand, Ocean), 5 bundled fonts (no CDN), responsive, installable
  PWA, keyboard shortcuts (`?`), log viewer, About page with an update notice.
- **Lightweight** — one ~280 MB app container (~100 MB RAM idle) next to the official Qdrant image.

## Install

You need Docker, the Qdrant container (installed below) and an **Ollama** server for embeddings:

```bash
ollama pull nomic-embed-text     # embeddings (required)
ollama pull llama3.2             # optional: local answers
```

### Unraid — one command

Open a terminal on the Unraid server:

```bash
curl -fsSL https://raw.githubusercontent.com/jayvenco/docrag/main/scripts/install-unraid.sh | OLLAMA_URL=http://192.168.1.10:11434 bash
```

This pulls both images, creates `docrag` and `docrag-qdrant` on a private network `docrag-net` (Qdrant is not exposed
on your LAN), stores data in `/mnt/user/appdata/docrag/{data,qdrant}`, adds the Unraid icon/WebUI labels and writes
templates so **Edit** in the Docker tab works. Optional variables: `HOST_PORT` (default `4949`),
`ARCHIVE_PATH=/mnt/user/Documents` (mounted read-only at `/app/archive`), `TZ`, `PUID`/`PGID` (default `99`/`100`),
`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`. Running the script again updates and keeps your settings and data.

### Unraid — templates

DocRag ships two Unraid templates with their own icons: `docrag` (the app) and `docrag-qdrant` (the vector database).
Once installed, the Docker tab gives you **WebUI** (open the app), **Edit** (change port, paths and variables),
**Force update** / *apply update* (pulls the new `:latest` image) and **Remove**.

**Install via Template URL** (Unraid 6.12+/7):

1. Docker tab → **Add Container** → paste the template URL
   `https://raw.githubusercontent.com/jayvenco/docrag/main/unraid/docrag-qdrant.xml` → **Apply**
   (port 6333, storage `/mnt/user/appdata/docrag/qdrant`).
2. **Add Container** again with `https://raw.githubusercontent.com/jayvenco/docrag/main/unraid/docrag.xml`.
   Fill in `QDRANT_URL=http://<unraid-ip>:6333` (the only required field). Optional: map a documents share to
   *Document archive* (`/app/archive`, read-only). Remote SMB/NFS shares mounted with Unassigned Devices
   (`/mnt/remotes/...`) work too, the template uses the `ro,slave` mode for that. Optional: *Documents folder*
   (`/app/documents`, read/write) to save uploads on your own share instead of appdata. → **Apply**.
3. Click the DocRag icon → **WebUI** (or open `http://<unraid-ip>:4949`), sign in with `admin` / `admin` and set
   Ollama, models and API keys under **Settings**.

**Or copy the files** to the flash drive, so they show under *Add Container → Template → User templates*:

```bash
mkdir -p /boot/config/plugins/dockerMan/templates-user
cd /boot/config/plugins/dockerMan/templates-user
curl -fsSL -o my-docrag-qdrant.xml https://raw.githubusercontent.com/jayvenco/docrag/main/unraid/docrag-qdrant.xml
curl -fsSL -o my-docrag.xml https://raw.githubusercontent.com/jayvenco/docrag/main/unraid/docrag.xml
```

Then Docker tab → **Add Container** → pick `docrag-qdrant`, Apply; then `docrag`, fill in `QDRANT_URL`, Apply.

An empty `OLLAMA_URL` means Ollama on the Unraid server itself (`host.docker.internal:11434`, mapped by the
template). That works when Ollama runs as a Docker container with port 11434 published, or when a natively installed
Ollama listens on the network (`OLLAMA_HOST=0.0.0.0`, keep port 11434 closed to the internet); Ollama's default
`127.0.0.1` listener is not reachable from containers. A URL saved under **Settings → Models** always wins over
the template value, so change it there if you saved one before.

### Docker Compose

```bash
git clone https://github.com/jayvenco/docrag.git && cd docrag
cp .env.example .env      # set OLLAMA_URL, optional API keys
docker compose up -d      # or: docker compose up --build  (build locally)
```

Open <http://localhost:4949>. Data lives in `./data` and `./qdrant_storage`.

### docker run

```bash
docker network create docrag-net
docker run -d --name docrag-qdrant --network docrag-net --restart unless-stopped \
  -v /mnt/user/appdata/docrag/qdrant:/qdrant/storage qdrant/qdrant:latest
docker run -d --name docrag --network docrag-net --restart unless-stopped -p 4949:8000 \
  -e QDRANT_URL=http://docrag-qdrant:6333 -e OLLAMA_URL=http://192.168.1.10:11434 \
  -e TZ=Europe/Amsterdam -e PUID=99 -e PGID=100 \
  -v /mnt/user/appdata/docrag/data:/app/data \
  -v /mnt/user/Documents:/app/archive:ro \
  ghcr.io/jayvenco/docrag:latest
```

### First steps

1. Sign in with **`admin` / `admin`** — you must choose a new password (and may rename the account).
2. **Settings → Models**: check the Ollama URL, pick the default provider and enter API keys if you use ChatGPT or
   Claude. Use the **Test** buttons. **Settings → Index**: test the embedding model and Qdrant.
3. Create a project, drop in files (or add a URL), or connect an archive under **Archives**, then ask away.

## Configuration

Everything works without variables; the values below are defaults. Settings marked *UI* can also be changed in
Settings (the saved UI value then wins). See [`.env.example`](.env.example).

| Variable | Default | Purpose |
|---|---|---|
| `QDRANT_URL` / `QDRANT_API_KEY` | `http://qdrant:6333` | Vector store *(UI)* |
| `OLLAMA_URL` | `http://host.docker.internal:11434` | Ollama for embeddings and local chat *(UI)* |
| `EMBEDDING_MODEL` | `nomic-embed-text` | Embedding model *(UI)* — changing it requires a re-index |
| `LLM_PROVIDER` | `ollama` | `ollama`, `openai` or `anthropic` *(UI)* |
| `OLLAMA_MODEL` / `OPENAI_MODEL` / `ANTHROPIC_MODEL` | `llama3.2` / `gpt-5-mini` / `claude-sonnet-5-5` | Default models *(UI)* |
| `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` | – | API keys *(UI, stored in the database)* |
| `OPENAI_BASE_URL` | `https://api.openai.com/v1` | Any OpenAI-compatible endpoint *(UI)* |
| `BACKUP_ENABLED` / `BACKUP_INTERVAL_DAYS` / `BACKUP_KEEP` | `true` / `7` / `2` | Automatic backups *(UI)* |
| `TZ`, `PUID`, `PGID` | `Etc/UTC`, `99`, `100` | Time zone and the user the app runs as |
| `BASE_PATH` | – | Serve under a sub-path, e.g. `/docrag` |
| `COOKIE_SECURE` | `auto` | `auto` (secure on HTTPS), `true`, `false` |
| `FORWARDED_ALLOW_IPS` | `*` | Proxies whose `X-Forwarded-*` headers are trusted |
| `MAX_UPLOAD_MB` | `100` | Per-file upload limit |
| `LOGIN_MAX_ATTEMPTS` / `LOGIN_WINDOW_MINUTES` | `5` / `15` | Login rate limit |
| `API_RATE_LIMIT_PER_MINUTE` | `240` | Per API token |
| `LOG_LEVEL` | `INFO` | `DEBUG`…`ERROR` |
| `DEFAULT_THEME` / `DEFAULT_FONT` | `light` / `inter` | For new accounts |
| `UPDATE_CHECK` | `true` | Show an “update available” notice (GitHub releases) |

Invalid values stop the container at startup with a clear message listing the variables to fix.

### Images and OCR

By default images are read by a **vision-capable model** (it transcribes text and describes charts/photos):
Claude and the default OpenAI models work out of the box; for Ollama set **Settings → Models → Images → Vision
model** to e.g. `llama3.2-vision`, `gemma3` or `qwen2.5vl`. This keeps the image ~100 MB smaller than bundling OCR.
For offline OCR build with Tesseract: `docker build --build-arg WITH_OCR=true -t docrag:ocr .` and choose
*Tesseract OCR* (or *Automatic*). Vision accepts PNG, JPEG, GIF and WebP; TIFF/BMP need the OCR build.

### Limits worth knowing
- Scanned PDFs without a text layer are not OCR'd (they are reported as such) — export pages as images instead.
- Legacy `.doc` files are read with antiword (text only).
- Token counts are estimated (≈4 characters per token).

### Document archives (SMB)
**Recommended:** map the share into the container read-only (`/mnt/user/Documents` → `/app/archive`) and add a
*Mounted folder* archive with path `/app/archive` (or a sub-folder) in a project. **Direct SMB** (another machine):
choose *Direct SMB share* and enter server, share, optional sub-folder and credentials (SMB 2/3). Both can be limited
to file types and synced manually, hourly, daily or weekly. Files are read in place and never modified.

### Saving uploads into your own folders
Uploads are stored in DocRag's data volume by default. To keep them on a share instead, map a folder **read/write**
(Unraid template: *Documents folder*, e.g. `/mnt/user/Documents/DocRag` → `/app/documents`) and add it in a project as
a *Mounted folder* archive (the path field suggests the mapped folders). The Documents tab then shows **Save to**: pick
the folder (and an optional sub-folder) before dropping files. Existing uploads get a **Move to folder** button. The
files are indexed from that folder and kept in sync like any other archive file. Read-only mappings are never written.

## Update

On Unraid: Docker tab → DocRag → **Force update** (or re-run the install script). With Compose:
`docker compose pull && docker compose up -d`. Data in `/app/data` and the Qdrant volume survives updates and
container re-creation. The About page shows when a new release is available.

## Backups

Every 7 days (configurable) DocRag writes `docrag-backup-<timestamp>.zip` to `/app/data/backup` and keeps the last 2.
A backup contains a consistent copy of the database (SQLite online backup API, safe while running), an export of all
vectors from Qdrant and, optionally, uploaded files. On the **Backups** page you can back up now, download (export),
import a zip and restore. A restore first saves the current state as `docrag-prerestore-<timestamp>.zip`. Files in
connected archives are not part of backups (they live on your share).

## API

DocRag has a REST API under `/api/v1` for scripts and agents such as **Hermes Agent** (full management with a write
token). Create a token under **API tokens**, then:

```bash
curl -H "Authorization: Bearer $TOKEN" http://<host>:4949/api/v1/projects
curl -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"question":"What is the notice period?"}' http://<host>:4949/api/v1/projects/1/chat
```

- OpenAPI spec: `/api/openapi.json` · interactive docs (offline): `/api/docs`
- Handbook with conventions and every endpoint: [AGENT_API.md](AGENT_API.md)
- Health: `/health` (liveness), `/ready` (database reachable; used by the Docker HEALTHCHECK)

## Reverse proxy (HTTPS)

DocRag honours `X-Forwarded-For/Proto/Host`, sets secure cookies automatically on HTTPS and supports a sub-path
via `BASE_PATH`. Streaming answers need response buffering off.

**Nginx Proxy Manager:** add a proxy host → scheme `http`, forward host `<unraid-ip>`, port `4949`, enable
*Websockets Support* (harmless) and request an SSL certificate with *Force SSL*. Under *Advanced* add:

```nginx
proxy_buffering off;
proxy_read_timeout 300s;
client_max_body_size 100m;
```

**Traefik** (labels on the `docrag` service):

```yaml
labels:
  - traefik.enable=true
  - traefik.http.routers.docrag.rule=Host(`docs.example.com`)
  - traefik.http.routers.docrag.entrypoints=websecure
  - traefik.http.routers.docrag.tls.certresolver=letsencrypt
  - traefik.http.services.docrag.loadbalancer.server.port=8000
```

For a sub-path (`https://example.com/docrag`) set `BASE_PATH=/docrag` and forward the path unchanged.
When DocRag is only reachable via HTTPS you can force `COOKIE_SECURE=true`.

## Tests

```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
ruff check .
pytest                      # unit tests with an in-memory Qdrant and fake embeddings
```

CI runs the linter and tests, then builds the image and smoke-tests it (container healthy, `/health` and `/ready`
green, `admin`/`admin` login redirects to the password change, wrong password rejected).

End-to-end against a running stack (real Qdrant, fake embeddings, real Ollama chat if available):

```bash
python scripts/dev/mock_ollama.py &              # embeddings on :11500, proxies chat to Ollama
python scripts/dev/make_demo_docs.py demo-docs
python scripts/dev/e2e.py http://localhost:4949 demo-docs llama3.2
python scripts/dev/screenshots.py http://localhost:4949 demo-docs   # refresh docs/screenshots
```

## Development

Stack: Python 3.12, FastAPI, SQLAlchemy (SQLite/WAL + FTS5), Jinja2, vanilla JS/CSS, httpx (Qdrant, Ollama, OpenAI
and Anthropic over plain HTTP). See [docs/architecture.md](docs/architecture.md) and [CLAUDE.md](CLAUDE.md).
Commits follow [Conventional Commits](https://www.conventionalcommits.org/); releases are tagged `vX.Y.Z`
(see [CHANGELOG.md](CHANGELOG.md)). Every push to `main` publishes `ghcr.io/jayvenco/docrag:latest`.
