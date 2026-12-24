#!/bin/sh
# Prepare (not deploy) the Jev label-return collector on one Aliyun ECS Linux instance, without Docker.
# Run as root from the repository root on the ECS instance. It does not open ports, obtain
# certificates, or start anything unless --start is given. Nothing here has been run on a real ECS.
set -eu
APP_DIR=/opt/jev-label-collector
DATA_DIR=/var/lib/jev-label-collector
ENV_FILE=/etc/jev-label-collector.env
SRC=$(CDPATH= cd -- "$(dirname -- "$0")/../../.." && pwd)

command -v python3 >/dev/null || { echo "python3 is required (>= 3.10)" >&2; exit 2; }
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' || { echo "Python >= 3.10 required" >&2; exit 2; }

id jevcollector >/dev/null 2>&1 || useradd --system --home "$DATA_DIR" --shell /usr/sbin/nologin jevcollector
install -d -m 0755 "$APP_DIR"
rm -rf "$APP_DIR/jev"
# Copy the code without Python bytecode caches (__pycache__, *.pyc).
( cd "$SRC" && tar -cf - --exclude='__pycache__' --exclude='*.pyc' jev ) | ( cd "$APP_DIR" && tar -xf - )
chown -R root:root "$APP_DIR"
# Persistent disk should be mounted at $DATA_DIR before first start (see the runbook).
# Do not follow a symlinked data directory: install -d and chmod would change the target.
if [ -L "$DATA_DIR" ]; then
  echo "Warning: $DATA_DIR is a symbolic link. Its permissions were not changed." >&2
  echo "Make sure the directory it points to exists and is owned by jevcollector with mode 0700." >&2
else
  install -d -o jevcollector -g jevcollector -m 0700 "$DATA_DIR"
  if [ -d "$DATA_DIR" ]; then
    chmod 0700 "$DATA_DIR"
  fi
fi
if [ ! -f "$ENV_FILE" ]; then
  install -m 0600 "$SRC/deploy/label-collector/aliyun/jev-label-collector.env.example" "$ENV_FILE"
  echo "Created $ENV_FILE from the example. Put real random tokens in it before starting." >&2
fi
chmod 0600 "$ENV_FILE"
install -m 0644 "$SRC/deploy/label-collector/jev-label-collector.service" /etc/systemd/system/jev-label-collector.service
systemctl daemon-reload

# Only the token assignment lines are checked, not comments (the example file has a comment
# that mentions replace-with). Surrounding quotes are removed the way systemd EnvironmentFile
# does. The prefixes match jev/label_collector.py is_placeholder_token.
PLACEHOLDERS=no
if awk '
  {
    line = $0
    sub(/^[ \t]+/, "", line)
    if (line ~ /^#/ || line ~ /^;/ || line == "") next
    sub(/^export[ \t]+/, "", line)
    if (line !~ /^JEV_COLLECTOR_(INGEST|ADMIN)_TOKEN[ \t]*=/) next
    sub(/^JEV_COLLECTOR_(INGEST|ADMIN)_TOKEN[ \t]*=[ \t]*/, "", line)
    sub(/[ \t]+$/, "", line)
    n = length(line)
    if (n >= 2) {
      first = substr(line, 1, 1); last = substr(line, n, 1)
      if ((first == "\"" && last == "\"") || (first == "\047" && last == "\047")) line = substr(line, 2, n - 2)
    }
    sub(/^[ \t"\047]+/, "", line)
    v = tolower(line)
    if (v ~ /^replace-with/ || v ~ /^replace_with/ || v ~ /^replace with/ || v ~ /^changeme/ || v ~ /^change-me/ || v ~ /^change_me/) found = 1
  }
  END { exit found ? 0 : 1 }
' "$ENV_FILE"; then
  PLACEHOLDERS=yes
fi

if [ "${1:-}" = "--start" ]; then
  if [ "$PLACEHOLDERS" = yes ]; then
    echo "Refusing to start: $ENV_FILE still contains placeholder tokens." >&2
    echo "Edit $ENV_FILE and replace both placeholder tokens with random tokens, then run: systemctl enable --now jev-label-collector" >&2
    exit 2
  fi
  systemctl enable --now jev-label-collector
  systemctl --no-pager status jev-label-collector || true
else
  echo "Installed. Nothing was started."
  if [ "$PLACEHOLDERS" = yes ]; then
    echo "NEXT: a token in $ENV_FILE is still a placeholder (for example replace-with)."
  fi
  echo "Before starting, edit $ENV_FILE and replace both tokens with different random values (at least 16 characters)."
  echo "Only after that, run: systemctl enable --now jev-label-collector"
  echo "The collector refuses to start while a token is a placeholder (replace-with, replace_with or changeme)."
fi
