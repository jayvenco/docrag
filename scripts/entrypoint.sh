#!/bin/sh
# Starts DocRag as PUID:PGID (default 99:100, Unraid's nobody:users) after fixing data ownership.
set -e

DATA_DIR="${DATA_DIR:-/app/data}"
PUID="${PUID:-99}"
PGID="${PGID:-100}"
mkdir -p "$DATA_DIR"

set -- uvicorn app.main:root_app --host 0.0.0.0 --port 8000 \
  --proxy-headers --forwarded-allow-ips "${FORWARDED_ALLOW_IPS:-*}" \
  --timeout-graceful-shutdown 15 --timeout-keep-alive 65 --no-server-header --log-level warning

if [ "$(id -u)" = "0" ]; then
  if [ "$(stat -c '%u:%g' "$DATA_DIR")" != "$PUID:$PGID" ]; then
    echo "DocRag: setting ownership of $DATA_DIR to $PUID:$PGID"
    chown -R "$PUID:$PGID" "$DATA_DIR" || echo "DocRag: warning, could not chown $DATA_DIR"
  fi
  export HOME="$DATA_DIR"
  exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups "$@"
fi
exec "$@"
