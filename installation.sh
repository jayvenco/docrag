#!/usr/bin/env bash
# DocRag installer for Unraid. No questions: it installs or updates DocRag + Qdrant with sensible defaults.
# Everything else (Ollama URL, models, API keys, SMB shares, backups) is set afterwards in the app under Settings.
#
# Run it from a terminal:   bash installation.sh
# or paste it into the Unraid User Scripts plugin and click "Run Script".
# Running it again updates the containers and keeps your data, settings and folders.

# ============ OPTIONAL SETTINGS (the defaults are fine for most installs) ============
APPDATA="${APPDATA:-/mnt/user/appdata/docrag}"   # where database, uploads, backups and vectors live
HOST_PORT="${HOST_PORT:-4949}"                   # web UI port: http://<unraid-ip>:4949
INSTALL_OLLAMA="${INSTALL_OLLAMA:-no}"           # yes = also run Ollama (docrag-ollama) and download nomic-embed-text
ARCHIVE_PATH="${ARCHIVE_PATH:-}"                 # optional Unraid share to index read-only, e.g. /mnt/user/Documents
# =====================================================================================

set -euo pipefail

NAME="docrag"
QNAME="docrag-qdrant"
ONAME="docrag-ollama"
NETWORK="docrag-net"
OIMAGE="${OLLAMA_IMAGE:-ollama/ollama:latest}"
INSTALLER_URL="${INSTALLER_URL:-https://raw.githubusercontent.com/jayvenco/docrag/main/scripts/install-unraid.sh}"

for arg in "$@"; do  # no options; the Unraid User Scripts plugin passes an empty argument
  case "$arg" in
    ""|-y|--yes) ;;
    -h|--help) sed -n '2,7p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $arg (this script takes no options; see --help)" >&2; exit 2 ;;
  esac
done

log()  { printf '==> %s\n' "$*"; }
warn() { printf '!!  %s\n' "$*" >&2; }
die()  { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
existing_env()   { docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$1" 2>/dev/null | sed -n "s/^$2=//p" | head -n 1 || true; }
existing_mount() { docker inspect -f '{{range .Mounts}}{{.Destination}}={{.Source}}{{println}}{{end}}' "$1" 2>/dev/null | sed -n "s|^$2=||p" | head -n 1 || true; }

echo "DocRag installer for Unraid"
command -v docker >/dev/null 2>&1 || die "Docker not found. Run this on the Unraid server (Settings -> Docker -> Enable Docker)."
docker info >/dev/null 2>&1 || die "Docker is not running or you are not root."
command -v curl >/dev/null 2>&1 || die "curl is required."
[[ "$HOST_PORT" =~ ^[0-9]+$ ]] || die "HOST_PORT must be a number."
case "$INSTALL_OLLAMA" in yes|no) ;; *) die "INSTALL_OLLAMA must be yes or no." ;; esac
[ -z "$ARCHIVE_PATH" ] || [ -d "$ARCHIVE_PATH" ] || die "ARCHIVE_PATH ${ARCHIVE_PATH} does not exist."

# Updates keep what the current containers use: folders, port, user, archive share and app settings.
cur_data="$(existing_mount "$NAME" /app/data)"
cur_qdrant="$(existing_mount "$QNAME" /qdrant/storage)"
if [ -n "$cur_data" ]; then
  log "Existing DocRag found: updating (data, folders and settings are kept)"
  [ -z "${DATA_DIR:-}" ] && DATA_DIR="$cur_data"
  [ -z "${QDRANT_DIR:-}" ] && [ -n "$cur_qdrant" ] && QDRANT_DIR="$cur_qdrant"
  [ -z "$ARCHIVE_PATH" ] && ARCHIVE_PATH="$(existing_mount "$NAME" /app/archive)"
  cur_port="$(docker inspect -f '{{range $p, $b := .HostConfig.PortBindings}}{{if eq $p "8000/tcp"}}{{(index $b 0).HostPort}}{{end}}{{end}}' "$NAME" 2>/dev/null || true)"
  [ "$HOST_PORT" = "4949" ] && [ -n "$cur_port" ] && HOST_PORT="$cur_port"
  [ -z "${PUID:-}" ] && PUID="$(existing_env "$NAME" PUID)"
  [ -z "${PGID:-}" ] && PGID="$(existing_env "$NAME" PGID)"
  # The bundled Ollama stays installed and updated once it exists.
  if docker inspect "$ONAME" >/dev/null 2>&1; then INSTALL_OLLAMA=yes; fi
fi
if [ -z "${TZ:-}" ]; then
  TZ="$(existing_env "$NAME" TZ)"
  [ -z "$TZ" ] && [ -f /etc/timezone ] && TZ="$(cat /etc/timezone)"
  [ -z "$TZ" ] && TZ="$(readlink /etc/localtime 2>/dev/null | sed -n 's|.*/zoneinfo/||p' || true)"
fi

mkdir -p "$APPDATA"
docker network inspect "$NETWORK" >/dev/null 2>&1 || { log "Creating network ${NETWORK}"; docker network create "$NETWORK" >/dev/null; }

if [ "$INSTALL_OLLAMA" = "yes" ]; then
  GPU_ARGS=()
  if docker info 2>/dev/null | grep -qi nvidia && command -v nvidia-smi >/dev/null 2>&1; then
    GPU_ARGS=(--runtime=nvidia -e NVIDIA_VISIBLE_DEVICES=all -e NVIDIA_DRIVER_CAPABILITIES=all)
  fi
  mkdir -p "${APPDATA}/ollama"
  log "Pulling ${OIMAGE}"; docker pull "$OIMAGE" >/dev/null
  if docker inspect "$ONAME" >/dev/null 2>&1; then docker stop "$ONAME" >/dev/null 2>&1 || true; docker rm "$ONAME" >/dev/null; fi
  log "Starting ${ONAME}$( [ ${#GPU_ARGS[@]} -gt 0 ] && echo ' with NVIDIA GPU' || echo ' on CPU' )"
  docker run -d --name "$ONAME" --restart unless-stopped --network "$NETWORK" "${GPU_ARGS[@]}" \
    -e TZ="${TZ:-Etc/UTC}" -v "${APPDATA}/ollama:/root/.ollama" \
    --label "net.unraid.docker.managed=dockerman" "$OIMAGE" >/dev/null
  for _ in $(seq 1 30); do docker exec "$ONAME" ollama list >/dev/null 2>&1 && break; sleep 2; done
  if docker exec "$ONAME" ollama list 2>/dev/null | grep -q '^nomic-embed-text'; then
    log "Embedding model nomic-embed-text already present"
  else
    log "Downloading embedding model nomic-embed-text"
    docker exec "$ONAME" ollama pull nomic-embed-text >/dev/null || warn "Could not pull it now; DocRag retries embeddings later."
  fi
  # Default for a new install; a URL saved under Settings -> Models always wins.
  if [ -z "$(existing_env "$NAME" OLLAMA_URL)" ]; then export OLLAMA_URL="http://${ONAME}:11434"; fi
fi

# DocRag + Qdrant (the helper is next to this file in the repo, otherwise it is downloaded)
here="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || echo .)"
installer="${here}/scripts/install-unraid.sh"
if [ ! -f "$installer" ]; then
  installer="$(mktemp)"; trap 'rm -f "$installer"' EXIT
  curl -fsSL "$INSTALLER_URL" -o "$installer" || die "Could not download ${INSTALLER_URL}"
fi
export APPDATA HOST_PORT ARCHIVE_PATH NETWORK CONTAINER_NAME="$NAME" QDRANT_NAME="$QNAME"
export DATA_DIR="${DATA_DIR:-${APPDATA}/data}" QDRANT_DIR="${QDRANT_DIR:-${APPDATA}/qdrant}"
export PUID="${PUID:-99}" PGID="${PGID:-100}"
if [ -n "${TZ:-}" ]; then export TZ; fi
if [ -n "${IMAGE_TAG:-}" ]; then export IMAGE_TAG; fi
bash "$installer"

cat <<EOF

Next steps (all in the app):
  1. Sign in with admin / admin and choose a new password.
  2. Settings -> Models: Ollama URL$( [ "$INSTALL_OLLAMA" = yes ] && echo " (already set to the bundled ${ONAME})" ), default model, OpenAI/Anthropic API keys. Press Test.
  3. Settings -> Index: test the embedding model and Qdrant.
  4. Create a project; upload documents or add an archive (Direct SMB share, or the mounted folder /app/archive).
Update later: run this script again, or Docker tab -> Force update.
EOF
