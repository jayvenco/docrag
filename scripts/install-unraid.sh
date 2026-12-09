#!/usr/bin/env bash
# Install or update DocRag + Qdrant on Unraid (manageable from the Docker tab afterwards).
#
# Pulls the images, creates both containers on a private network with Unraid labels (icon,
# WebUI button) and writes user templates so "Edit" in the Docker tab works.
# Running it again = update; your data in <appdata>/data and <appdata>/qdrant is kept.
#
#   curl -fsSL https://raw.githubusercontent.com/jayvenco/docrag/main/scripts/install-unraid.sh | bash
#   OLLAMA_URL=http://192.168.1.10:11434 HOST_PORT=4949 bash install-unraid.sh
set -euo pipefail

NAME="${CONTAINER_NAME:-docrag}"
QNAME="${QDRANT_NAME:-docrag-qdrant}"
IMAGE="${IMAGE:-ghcr.io/jayvenco/docrag}"
TAG="${IMAGE_TAG:-latest}"
QIMAGE="${QDRANT_IMAGE:-qdrant/qdrant:latest}"
HOST_PORT="${HOST_PORT:-4949}"
CONTAINER_PORT=8000
NETWORK="${NETWORK:-docrag-net}"
APPDATA="${APPDATA:-/mnt/user/appdata/docrag}"
DATA_DIR="${DATA_DIR:-${APPDATA}/data}"       # host folder for /app/data
QDRANT_DIR="${QDRANT_DIR:-${APPDATA}/qdrant}"  # host folder for /qdrant/storage
ARCHIVE_PATH="${ARCHIVE_PATH:-}"           # optional host share mounted read-only at /app/archive
RAW="${RAW_URL:-https://raw.githubusercontent.com/jayvenco/docrag/main/unraid}"
TEMPLATE_DIR="${TEMPLATE_DIR:-/boot/config/plugins/dockerMan/templates-user}"
PUID="${PUID:-99}"
PGID="${PGID:-100}"
# Optional app settings. Existing values on the current container are kept on update;
# a value passed here wins; CLEAR_<VAR>=1 drops an existing value (used by installation.sh).
OPTIONAL_VARS="OLLAMA_URL EMBEDDING_MODEL TZ LLM_PROVIDER OLLAMA_MODEL OPENAI_API_KEY ANTHROPIC_API_KEY BASE_PATH COOKIE_SECURE MAX_UPLOAD_MB"

log() { printf '==> %s\n' "$*"; }
command -v docker >/dev/null 2>&1 || { echo "Docker not found. Run this script on the Unraid server." >&2; exit 1; }

# 1. Folders (Unraid default owner nobody:users = 99:100)
log "Creating folders ${DATA_DIR} and ${QDRANT_DIR}"
mkdir -p "${DATA_DIR}" "${QDRANT_DIR}"
chown -R "${PUID}:${PGID}" "${DATA_DIR}" 2>/dev/null || true

# 2. Optional GHCR login (only needed if the package is private)
if [ -n "${GHCR_USER:-}" ] && [ -n "${GHCR_TOKEN:-}" ]; then
  log "Logging in to ghcr.io as ${GHCR_USER}"
  printf '%s' "${GHCR_TOKEN}" | docker login ghcr.io -u "${GHCR_USER}" --password-stdin
fi

# 3. Images
if [ "${SKIP_PULL:-0}" != "1" ]; then
  log "Pulling ${IMAGE}:${TAG} and ${QIMAGE}"
  docker pull "${IMAGE}:${TAG}"
  docker pull "${QIMAGE}"
fi

# 4. Private network so DocRag reaches Qdrant by name (Qdrant is not exposed on the LAN)
docker network inspect "${NETWORK}" >/dev/null 2>&1 || { log "Creating network ${NETWORK}"; docker network create "${NETWORK}" >/dev/null; }

# 5. Qdrant
if docker inspect "${QNAME}" >/dev/null 2>&1; then
  log "Replacing container '${QNAME}' (vector data is kept)"
  docker stop "${QNAME}" >/dev/null 2>&1 || true
  docker rm "${QNAME}" >/dev/null
fi
log "Starting ${QNAME}"
docker run -d --name "${QNAME}" --restart unless-stopped --network "${NETWORK}" \
  -e QDRANT__TELEMETRY_DISABLED=true \
  -v "${QDRANT_DIR}:/qdrant/storage" \
  --label "net.unraid.docker.managed=dockerman" \
  --label "net.unraid.docker.icon=${RAW}/icon.png" \
  "${QIMAGE}" >/dev/null

# 6. DocRag (keep optional settings from an existing container)
if docker inspect "${NAME}" >/dev/null 2>&1; then
  OLD_ENV="$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "${NAME}" 2>/dev/null || true)"
  for v in ${OPTIONAL_VARS}; do
    clear="CLEAR_${v}"
    if [ -z "${!v:-}" ] && [ "${!clear:-0}" != "1" ]; then
      old="$(printf '%s\n' "${OLD_ENV}" | sed -n "s/^${v}=//p" | head -n 1)"
      [ -n "${old}" ] && printf -v "${v}" '%s' "${old}" && log "Keeping existing setting ${v}"
    fi
  done
  log "Replacing container '${NAME}' (data is kept)"
  docker stop "${NAME}" >/dev/null 2>&1 || true
  docker rm "${NAME}" >/dev/null
fi

ENV_ARGS=(-e "QDRANT_URL=http://${QNAME}:6333" -e "PUID=${PUID}" -e "PGID=${PGID}")
for v in ${OPTIONAL_VARS}; do
  [ -n "${!v:-}" ] && ENV_ARGS+=(-e "${v}=${!v}")
done
VOL_ARGS=(-v "${DATA_DIR}:/app/data")
[ -n "${ARCHIVE_PATH}" ] && VOL_ARGS+=(-v "${ARCHIVE_PATH}:/app/archive:ro")

log "Starting ${NAME} on port ${HOST_PORT}"
docker run -d --name "${NAME}" --restart unless-stopped --network "${NETWORK}" \
  -p "${HOST_PORT}:${CONTAINER_PORT}" \
  "${VOL_ARGS[@]}" "${ENV_ARGS[@]}" \
  --label "net.unraid.docker.managed=dockerman" \
  --label "net.unraid.docker.webui=http://[IP]:[PORT:${CONTAINER_PORT}]/" \
  --label "net.unraid.docker.icon=${RAW}/icon.png" \
  "${IMAGE}:${TAG}" >/dev/null

# 7. User templates so "Edit" in the Docker tab shows the right values
if [ -d "${TEMPLATE_DIR}" ] && command -v curl >/dev/null 2>&1; then
  esc() { printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g' -e 's/[\\&|]/\\&/g'; }
  setcfg() { sed -i -E "s|(Target=\"$1\"[^>]*>)[^<]*(</Config>)|\1$(esc "$2")\2|" "$3"; }
  TMP="$(mktemp)"
  if curl -fsSL "${RAW}/docrag.xml" -o "${TMP}"; then
    sed -i -E "s|<Name>[^<]*</Name>|<Name>$(esc "${NAME}")</Name>|; s|<Network>[^<]*</Network>|<Network>${NETWORK}</Network>|" "${TMP}"
    setcfg "8000" "${HOST_PORT}" "${TMP}"
    setcfg "/app/data" "${DATA_DIR}" "${TMP}"
    setcfg "/app/archive" "${ARCHIVE_PATH}" "${TMP}"
    setcfg "QDRANT_URL" "http://${QNAME}:6333" "${TMP}"
    setcfg "PUID" "${PUID}" "${TMP}"
    setcfg "PGID" "${PGID}" "${TMP}"
    for v in ${OPTIONAL_VARS}; do [ -n "${!v:-}" ] && setcfg "${v}" "${!v}" "${TMP}"; done
    install -m 600 "${TMP}" "${TEMPLATE_DIR}/my-${NAME}.xml"
    log "Template saved: ${TEMPLATE_DIR}/my-${NAME}.xml"
  fi
  if curl -fsSL "${RAW}/docrag-qdrant.xml" -o "${TMP}"; then
    sed -i -E "s|<Name>[^<]*</Name>|<Name>$(esc "${QNAME}")</Name>|; s|<Network>[^<]*</Network>|<Network>${NETWORK}</Network>|" "${TMP}"
    setcfg "/qdrant/storage" "${QDRANT_DIR}" "${TMP}"
    install -m 600 "${TMP}" "${TEMPLATE_DIR}/my-${QNAME}.xml"
  fi
  rm -f "${TMP}"
else
  log "No dockerMan folder found (not Unraid?); templates skipped"
fi

# 8. Wait for the health check
log "Waiting for DocRag to become healthy..."
STATUS="starting"
for _ in $(seq 1 60); do
  STATUS="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "${NAME}" 2>/dev/null || echo missing)"
  case "${STATUS}" in healthy|unhealthy|exited|dead|missing) break ;; esac
  sleep 2
done
if [ "${STATUS}" != "healthy" ]; then
  echo "DocRag is not healthy (status: ${STATUS}). Last log lines:" >&2
  docker logs --tail 30 "${NAME}" >&2 || true
  exit 1
fi

IP="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
log "Done! Open http://${IP:-<unraid-ip>}:${HOST_PORT}/"
echo "    First login: admin / admin (you will be asked to choose a new password)."
echo "    Set your Ollama URL and models under Settings if you did not pass OLLAMA_URL."
echo "    Update later: Docker tab -> Force update, or run this script again."
