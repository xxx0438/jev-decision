#!/bin/sh
# Start the Jev consented label-return collector without Docker.
# Uses only the Python standard library (Python >= 3.10). Run from the repository root,
# or set JEV_COLLECTOR_APP_DIR to the repository root.
#
# Environment:
#   JEV_COLLECTOR_STORE          persistent directory (required), e.g. /var/lib/jev-label-collector
#   JEV_COLLECTOR_HOST           bind address (default 127.0.0.1; use 0.0.0.0 behind a TLS proxy)
#   JEV_COLLECTOR_PORT or PORT   bind port (default 8765; most platforms set PORT)
#   JEV_COLLECTOR_MAX_BYTES      max body size (default 20971520)
#   JEV_COLLECTOR_ADMIN_TOKEN    enables admin listing/download (>= 16 chars); off if unset
#   JEV_COLLECTOR_INGEST_TOKEN   required (>= 16 chars); every sender must set the same JEV_LABEL_RETURN_TOKEN
#   JEV_COLLECTOR_ALLOW_OPEN_INGEST=true  local loopback tests only; refused on a non-loopback bind
set -eu
cd "${JEV_COLLECTOR_APP_DIR:-$(dirname "$0")/../..}"
if [ -z "${JEV_COLLECTOR_STORE:-}" ]; then
  echo "JEV_COLLECTOR_STORE is required (persistent storage directory)" >&2
  exit 2
fi
exec "${PYTHON:-python3}" -m jev label-collector
