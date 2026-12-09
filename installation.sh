#!/usr/bin/env bash
# shellcheck disable=SC2034  # the SET_* settings are read indirectly
# DocRag — guided installer for Unraid.
#
# Asks a few questions (port, storage, Ollama, answer model, API keys, document share), optionally
# runs a bundled Ollama container, then installs or updates DocRag + Qdrant with
# scripts/install-unraid.sh. Safe to run again: it updates the containers and keeps your data
# and settings (press Enter to keep the value shown in [brackets]).
#
#   curl -fsSL https://raw.githubusercontent.com/jayvenco/docrag/main/installation.sh -o installation.sh
#   bash installation.sh            # guided
#   bash installation.sh --yes      # no questions: defaults, existing settings, or variables you pass
#
# Every question can be pre-answered with a variable, e.g.
#   HOST_PORT=4949 OLLAMA_MODE=bundled LLM_PROVIDER=anthropic ANTHROPIC_API_KEY=sk-ant-... bash installation.sh --yes
#
# Variables: APPDATA, HOST_PORT, TZ, OLLAMA_MODE (external|bundled), OLLAMA_URL, OLLAMA_GPU (auto|yes|no),
# OLLAMA_MODEL, EMBEDDING_MODEL, LLM_PROVIDER (ollama|openai|anthropic), OPENAI_API_KEY, ANTHROPIC_API_KEY,
# ARCHIVE_PATH, BASE_PATH, DATA_DIR, QDRANT_DIR, PUID, PGID, IMAGE_TAG, INSTALLER_URL.
# Preset an API key to "-" to remove a stored key; an empty or unset preset keeps it.
#
# Unraid User Scripts plugin: paste this whole file as a script and fill in the SETTINGS block below.
# User Scripts has no terminal for questions, so the script then runs with these settings, your current
# values (on an update) and the defaults.

# ===================== SETTINGS (for User Scripts / --yes; empty = default or current value) =====================
SET_APPDATA=""            # default /mnt/user/appdata/docrag
SET_HOST_PORT=""          # default 4949
SET_TZ=""                 # default: Unraid's time zone, e.g. Europe/Amsterdam
SET_OLLAMA_MODE=""        # external (your own Ollama) or bundled (run docrag-ollama); default external
SET_OLLAMA_URL=""         # external only, e.g. http://192.168.1.10:11434
SET_OLLAMA_GPU=""         # bundled only: auto, yes or no; default auto
SET_EMBEDDING_MODEL=""    # default nomic-embed-text
SET_LLM_PROVIDER=""       # ollama, openai or anthropic; default ollama
SET_OLLAMA_MODEL=""       # default llama3.2
SET_OPENAI_API_KEY=""     # optional; "-" removes a stored key
SET_ANTHROPIC_API_KEY=""  # optional; "-" removes a stored key
SET_ARCHIVE_PATH=""       # optional share to index read-only, e.g. /mnt/user/Documents
SET_BASE_PATH=""          # optional reverse-proxy sub-path, e.g. /docrag
SET_INSTALLER_URL=""      # leave empty
# ==================================================================================================================

set -euo pipefail
SETTINGS="APPDATA HOST_PORT TZ OLLAMA_MODE OLLAMA_URL OLLAMA_GPU EMBEDDING_MODEL LLM_PROVIDER OLLAMA_MODEL OPENAI_API_KEY ANTHROPIC_API_KEY ARCHIVE_PATH BASE_PATH INSTALLER_URL"
for v in $SETTINGS; do  # a variable passed in the environment wins over the SETTINGS block
  s="SET_${v}"
  if [ -z "${!v:-}" ] && [ -n "${!s}" ]; then printf -v "$v" '%s' "${!s}"; fi
done

VERSION="1.0.0"
NAME="docrag"
QNAME="docrag-qdrant"
ONAME="docrag-ollama"
NETWORK="docrag-net"
OIMAGE="${OLLAMA_IMAGE:-ollama/ollama:latest}"
INSTALLER_URL="${INSTALLER_URL:-https://raw.githubusercontent.com/jayvenco/docrag/main/scripts/install-unraid.sh}"

ASSUME_YES="${ASSUME_YES:-0}"
for arg in "$@"; do
  case "$arg" in
    -y|--yes|--non-interactive) ASSUME_YES=1 ;;
    "") ;;  # Unraid User Scripts passes an empty argument
    -h|--help) sed -n '3,25p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $arg (try --help)" >&2; exit 2 ;;
  esac
done

# ---------- helpers ----------
if [ -t 1 ]; then B=$'\e[1m'; G=$'\e[32m'; Y=$'\e[33m'; R=$'\e[31m'; N=$'\e[0m'; else B=""; G=""; Y=""; R=""; N=""; fi
log()  { printf '%s==>%s %s\n' "$G" "$N" "$*"; }
warn() { printf '%s!!%s  %s\n' "$Y" "$N" "$*" >&2; }
die()  { printf '%sERROR:%s %s\n' "$R" "$N" "$*" >&2; exit 1; }

# Questions are read from the terminal, so this also works when the script is piped into bash.
TTY=""
case "$0" in
  /tmp/user.scripts/*|/boot/config/plugins/user.scripts/*)
    [ "$ASSUME_YES" = "1" ] || echo "Running from User Scripts: no questions, using the SETTINGS block, current values and defaults."
    ASSUME_YES=1 ;;
esac
if [ "$ASSUME_YES" != "1" ]; then
  if [ -r /dev/tty ] && { : </dev/tty; } 2>/dev/null; then TTY=/dev/tty
  else warn "No terminal available; continuing without questions (--yes)."; ASSUME_YES=1; fi
fi

# ask VAR "Question" "default"  — keeps a value that was passed in the environment
ask() {
  local var="$1" q="$2" def="$3" ans
  if [ -n "${!var:-}" ]; then return; fi
  if [ "$ASSUME_YES" = "1" ]; then printf -v "$var" '%s' "$def"; return; fi
  read -r -p "  ${q} [${def}]: " ans <"$TTY" || true
  printf -v "$var" '%s' "${ans:-$def}"
}
# ask_secret VAR "Question" "existing"  — input hidden; Enter keeps the existing value, '-' clears it
ask_secret() {
  local var="$1" q="$2" cur="$3" ans hint="empty"
  if [ "${!var:-}" = "-" ]; then printf -v "$var" '%s' ""; return; fi   # preset "-" clears
  if [ -n "${!var:-}" ]; then return; fi
  if [ "$ASSUME_YES" = "1" ]; then printf -v "$var" '%s' "$cur"; return; fi
  [ -n "$cur" ] && hint="keep ${cur:0:7}…, '-' to clear"
  read -r -s -p "  ${q} [${hint}]: " ans <"$TTY" || true; echo
  if [ "$ans" = "-" ]; then printf -v "$var" '%s' ""; else printf -v "$var" '%s' "${ans:-$cur}"; fi
}
# ask_choice VAR "Question" "default" option1 option2 ...
ask_choice() {
  local var="$1" q="$2" def="$3"; shift 3
  while :; do
    ask "$var" "$q ($(IFS=/; echo "$*"))" "$def"
    for o in "$@"; do [ "${!var}" = "$o" ] && return; done
    warn "Please answer one of: $*"; printf -v "$var" '%s' ""
    [ "$ASSUME_YES" = "1" ] && die "Invalid value for ${var}."
  done
}
existing_env() {  # existing_env CONTAINER VAR
  docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$1" 2>/dev/null | sed -n "s/^$2=//p" | head -n 1 || true
}
existing_mount() {  # existing_mount CONTAINER TARGET
  docker inspect -f '{{range .Mounts}}{{.Destination}}={{.Source}}{{println}}{{end}}' "$1" 2>/dev/null | sed -n "s|^$2=||p" | head -n 1 || true
}
existing_port() {
  docker inspect -f '{{range $p, $b := .HostConfig.PortBindings}}{{if eq $p "8000/tcp"}}{{(index $b 0).HostPort}}{{end}}{{end}}' "$1" 2>/dev/null || true
}

# ---------- preflight ----------
printf '\n%sDocRag installer %s%s — self-hosted document chat (RAG) for Unraid\n\n' "$B" "$VERSION" "$N"
command -v docker >/dev/null 2>&1 || die "Docker not found. Run this on the Unraid server (Settings → Docker → Enable Docker)."
docker info >/dev/null 2>&1 || die "Docker is not running or you are not root. Start Docker and run this as root."
command -v curl >/dev/null 2>&1 || die "curl is required."
[ -d /boot/config ] || warn "This does not look like Unraid; continuing, but Docker-tab templates will be skipped."

UPDATE=0
if docker inspect "$NAME" >/dev/null 2>&1; then
  UPDATE=1; log "Existing DocRag install found: updating. Press Enter to keep each current value."
fi

# Defaults: current container values first, then sensible Unraid defaults.
d_appdata="/mnt/user/appdata/docrag"
cur_data="$(existing_mount "$NAME" /app/data)"
cur_qdrant="$(existing_mount "$QNAME" /qdrant/storage)"
[ -n "$cur_data" ] && [ "${cur_data%/data}" != "$cur_data" ] && d_appdata="${cur_data%/data}"
d_port="$(existing_port "$NAME")"; d_port="${d_port:-4949}"
d_tz="$(existing_env "$NAME" TZ)"
[ -z "$d_tz" ] && [ -f /etc/timezone ] && d_tz="$(cat /etc/timezone)"
[ -z "$d_tz" ] && d_tz="$(readlink /etc/localtime 2>/dev/null | sed -n 's|.*/zoneinfo/||p' || true)"
d_tz="${d_tz:-Europe/Amsterdam}"
d_ollama_url="$(existing_env "$NAME" OLLAMA_URL)"
d_mode="external"
if [ -n "$d_ollama_url" ]; then [ "$d_ollama_url" = "http://${ONAME}:11434" ] && d_mode="bundled"
elif docker inspect "$ONAME" >/dev/null 2>&1; then d_mode="bundled"; fi
d_puid="$(existing_env "$NAME" PUID)"; d_pgid="$(existing_env "$NAME" PGID)"
d_provider="$(existing_env "$NAME" LLM_PROVIDER)"; d_provider="${d_provider:-ollama}"
d_ollama_model="$(existing_env "$NAME" OLLAMA_MODEL)"; d_ollama_model="${d_ollama_model:-llama3.2}"
d_embed="$(existing_env "$NAME" EMBEDDING_MODEL)"; d_embed="${d_embed:-nomic-embed-text}"
d_archive="$(existing_mount "$NAME" /app/archive)"
d_base="$(existing_env "$NAME" BASE_PATH)"

# ---------- questions ----------
printf '%s1. Storage and network%s\n' "$B" "$N"
ask APPDATA   "Appdata folder" "$d_appdata"
ask HOST_PORT "Web UI port"    "$d_port"
[[ "$HOST_PORT" =~ ^[0-9]+$ ]] && [ "$HOST_PORT" -ge 1 ] && [ "$HOST_PORT" -le 65535 ] || die "HOST_PORT must be a number between 1 and 65535."
ask TZ        "Time zone"      "$d_tz"

printf '\n%s2. Ollama (needed for embeddings, optional for local answers)%s\n' "$B" "$N"
echo "  external = you already run Ollama (e.g. the Unraid Ollama app or another PC)"
echo "  bundled  = this script runs an Ollama container '${ONAME}' next to DocRag"
ask_choice OLLAMA_MODE "Ollama" "$d_mode" external bundled
# shellcheck disable=SC2153  # OLLAMA_MODE is set by ask_choice
if [ "$OLLAMA_MODE" = "external" ]; then
  ip="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
  def="${d_ollama_url:-http://${ip:-192.168.1.10}:11434}"
  [ "$def" = "http://${ONAME}:11434" ] && def="http://${ip:-192.168.1.10}:11434"
  ask OLLAMA_URL "Ollama URL" "$def"
else
  OLLAMA_URL="http://${ONAME}:11434"
  d_gpu="auto"
  ask_choice OLLAMA_GPU "Use an NVIDIA GPU for Ollama" "$d_gpu" auto yes no
fi
ask EMBEDDING_MODEL "Embedding model" "$d_embed"

printf '\n%s3. Answer model%s\n' "$B" "$N"
echo "  ollama = local and private · openai = ChatGPT · anthropic = Claude (API keys can also be set later in Settings)"
ask_choice LLM_PROVIDER "Default provider" "$d_provider" ollama openai anthropic
if [ "$LLM_PROVIDER" = "ollama" ]; then ask OLLAMA_MODEL "Ollama chat model" "$d_ollama_model"; fi
ask_secret OPENAI_API_KEY    "OpenAI API key (optional)"    "$(existing_env "$NAME" OPENAI_API_KEY)"
ask_secret ANTHROPIC_API_KEY "Anthropic API key (optional)" "$(existing_env "$NAME" ANTHROPIC_API_KEY)"
[ "$LLM_PROVIDER" = "openai" ] && [ -z "$OPENAI_API_KEY" ] && warn "No OpenAI key yet: add it later under Settings → Models."
[ "$LLM_PROVIDER" = "anthropic" ] && [ -z "$ANTHROPIC_API_KEY" ] && warn "No Anthropic key yet: add it later under Settings → Models."

printf '\n%s4. Document archive (optional)%s\n' "$B" "$N"
echo "  A share on this server, mounted read-only at /app/archive (e.g. /mnt/user/Documents). Leave empty to skip."
echo "  Shares on other machines: add them later in a project as 'Direct SMB share'."
ask ARCHIVE_PATH "Share path" "${d_archive:-none}"
[ "$ARCHIVE_PATH" = "none" ] && ARCHIVE_PATH=""
if [ -n "$ARCHIVE_PATH" ] && [ ! -d "$ARCHIVE_PATH" ]; then die "Share path ${ARCHIVE_PATH} does not exist."; fi

printf '\n%s5. Reverse proxy (optional)%s\n' "$B" "$N"
ask BASE_PATH "Sub-path, e.g. /docrag (empty for none)" "${d_base:-none}"
[ "$BASE_PATH" = "none" ] && BASE_PATH=""

# ---------- summary ----------
printf '\n%sSummary%s\n' "$B" "$N"
cat <<EOF
  Appdata        ${APPDATA}$( [ -n "$cur_data" ] && [ "$APPDATA" = "$d_appdata" ] && echo " (keeping data ${cur_data}${cur_qdrant:+, vectors ${cur_qdrant}})" )
  Web UI         port ${HOST_PORT}
  Ollama         ${OLLAMA_MODE} (${OLLAMA_URL}), embeddings: ${EMBEDDING_MODEL}
  Answer model   ${LLM_PROVIDER}$( [ "$LLM_PROVIDER" = ollama ] && echo " (${OLLAMA_MODEL})" )
  API keys       OpenAI: $( [ -n "$OPENAI_API_KEY" ] && echo set || echo none ), Anthropic: $( [ -n "$ANTHROPIC_API_KEY" ] && echo set || echo none )
  Archive        ${ARCHIVE_PATH:-none}
  Sub-path       ${BASE_PATH:-none}
EOF
if [ "$ASSUME_YES" != "1" ]; then
  read -r -p "  Continue? [Y/n]: " ok <"$TTY" || true
  case "${ok:-y}" in y|Y|yes|YES) ;; *) echo "Cancelled."; exit 0 ;; esac
fi

# ---------- network + optional Ollama ----------
mkdir -p "${APPDATA}"
docker network inspect "$NETWORK" >/dev/null 2>&1 || { log "Creating network ${NETWORK}"; docker network create "$NETWORK" >/dev/null; }

if [ "$OLLAMA_MODE" = "bundled" ]; then
  GPU_ARGS=()
  has_nvidia=0
  docker info 2>/dev/null | grep -qi 'nvidia' && command -v nvidia-smi >/dev/null 2>&1 && has_nvidia=1
  case "$OLLAMA_GPU" in
    yes) [ "$has_nvidia" = 1 ] || warn "NVIDIA runtime not detected (install the Nvidia-Driver plugin); trying anyway."
         GPU_ARGS=(--runtime=nvidia -e NVIDIA_VISIBLE_DEVICES=all -e NVIDIA_DRIVER_CAPABILITIES=all) ;;
    auto) [ "$has_nvidia" = 1 ] && GPU_ARGS=(--runtime=nvidia -e NVIDIA_VISIBLE_DEVICES=all -e NVIDIA_DRIVER_CAPABILITIES=all) ;;
  esac
  mkdir -p "${APPDATA}/ollama"
  [ "${SKIP_PULL:-0}" = "1" ] || { log "Pulling ${OIMAGE}"; docker pull "$OIMAGE"; }
  if docker inspect "$ONAME" >/dev/null 2>&1; then
    log "Replacing container '${ONAME}' (models are kept)"
    docker stop "$ONAME" >/dev/null 2>&1 || true
    docker rm "$ONAME" >/dev/null
  fi
  log "Starting ${ONAME}$( [ ${#GPU_ARGS[@]} -gt 0 ] && echo ' with NVIDIA GPU' || echo ' on CPU' )"
  docker run -d --name "$ONAME" --restart unless-stopped --network "$NETWORK" \
    "${GPU_ARGS[@]}" \
    -e TZ="$TZ" -e OLLAMA_KEEP_ALIVE=5m \
    -v "${APPDATA}/ollama:/root/.ollama" \
    --label "net.unraid.docker.managed=dockerman" \
    "$OIMAGE" >/dev/null
  log "Waiting for Ollama..."
  for _ in $(seq 1 30); do docker exec "$ONAME" ollama list >/dev/null 2>&1 && break; sleep 2; done
  docker exec "$ONAME" ollama list >/dev/null 2>&1 || die "Ollama did not start. Check: docker logs ${ONAME}"
  models=("$EMBEDDING_MODEL"); [ "$LLM_PROVIDER" = "ollama" ] && models+=("$OLLAMA_MODEL")
  for m in "${models[@]}"; do
    if docker exec "$ONAME" ollama list | awk 'NR>1{print $1}' | grep -qE "^${m}(:latest)?$"; then
      log "Model ${m} already present"
    else
      log "Downloading model ${m} (this can take a few minutes)"
      docker exec "$ONAME" ollama pull "$m" || warn "Could not pull ${m}; pull it later with: docker exec ${ONAME} ollama pull ${m}"
    fi
  done
else
  log "Checking Ollama at ${OLLAMA_URL}"
  if tags="$(curl -fsS --max-time 5 "${OLLAMA_URL%/}/api/tags" 2>/dev/null)"; then
    for m in "$EMBEDDING_MODEL" $( [ "$LLM_PROVIDER" = ollama ] && echo "$OLLAMA_MODEL" ); do
      printf '%s' "$tags" | grep -q "\"name\":\"${m}[:\"]" || warn "Model '${m}' not found on Ollama. Run on that machine: ollama pull ${m}"
    done
  else
    warn "Ollama is not reachable at ${OLLAMA_URL}. DocRag will still start; keyword search works, but"
    warn "indexing waits for embeddings. Fix the URL later under Settings → Models."
  fi
fi

# ---------- DocRag + Qdrant ----------
here="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || echo .)"
installer="${here}/scripts/install-unraid.sh"
if [ ! -f "$installer" ]; then
  installer="$(mktemp)"; trap 'rm -f "$installer"' EXIT
  log "Downloading the DocRag installer"
  curl -fsSL "$INSTALLER_URL" -o "$installer" || die "Could not download ${INSTALLER_URL}"
fi

export APPDATA HOST_PORT TZ OLLAMA_URL EMBEDDING_MODEL LLM_PROVIDER OPENAI_API_KEY ANTHROPIC_API_KEY ARCHIVE_PATH BASE_PATH
export NETWORK CONTAINER_NAME="$NAME" QDRANT_NAME="$QNAME" PUID="${PUID:-${d_puid:-99}}" PGID="${PGID:-${d_pgid:-100}}"
# Keep the exact host folders of an existing install when APPDATA was not changed, even if they do not
# follow the <appdata>/data and <appdata>/qdrant layout (e.g. vectors on /mnt/cache).
if [ -z "${DATA_DIR:-}" ] && [ -n "$cur_data" ] && [ "$APPDATA" = "$d_appdata" ]; then DATA_DIR="$cur_data"; fi
if [ -z "${QDRANT_DIR:-}" ] && [ -n "$cur_qdrant" ] && [ "$APPDATA" = "$d_appdata" ]; then QDRANT_DIR="$cur_qdrant"; fi
export DATA_DIR="${DATA_DIR:-${APPDATA}/data}" QDRANT_DIR="${QDRANT_DIR:-${APPDATA}/qdrant}"
[ "$LLM_PROVIDER" = "ollama" ] && export OLLAMA_MODEL
[ -n "${IMAGE_TAG:-}" ] && export IMAGE_TAG
# The sub installer keeps old values when a variable is empty; tell it to drop cleared ones.
if [ "$UPDATE" = "1" ]; then
  for v in OPENAI_API_KEY ANTHROPIC_API_KEY ARCHIVE_PATH BASE_PATH; do [ -z "${!v}" ] && export "CLEAR_${v}=1"; done
fi
bash "$installer"

ip="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
printf '\n%sDocRag is ready:%s http://%s:%s%s/\n' "$B" "$N" "${ip:-<unraid-ip>}" "$HOST_PORT" "$BASE_PATH"
cat <<EOF
  Next steps
   1. Sign in with admin / admin and choose a new password.
   2. Settings → Models and Settings → Index: press the Test buttons.
   3. Create a project, drop in documents (or add the archive folder /app/archive), and ask a question.
  Update later: run this script again (your answers are remembered), or Docker tab → Force update.
  Logs: docker logs ${NAME}   ·   Uninstall: docker rm -f ${NAME} ${QNAME}$( [ "$OLLAMA_MODE" = bundled ] && echo " ${ONAME}" ) (data stays in ${APPDATA})
EOF
