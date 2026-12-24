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
install -d -o jevcollector -g jevcollector -m 0700 "$DATA_DIR"
if [ -d "$DATA_DIR" ] && [ ! -L "$DATA_DIR" ]; then
  chmod 0700 "$DATA_DIR"
fi
if [ ! -f "$ENV_FILE" ]; then
  install -m 0600 "$SRC/deploy/label-collector/aliyun/jev-label-collector.env.example" "$ENV_FILE"
  echo "Created $ENV_FILE from the example. Put real random tokens in it before starting." >&2
fi
chmod 0600 "$ENV_FILE"
install -m 0644 "$SRC/deploy/label-collector/jev-label-collector.service" /etc/systemd/system/jev-label-collector.service
systemctl daemon-reload

PLACEHOLDERS=no
if grep -q 'replace-with' "$ENV_FILE"; then
  PLACEHOLDERS=yes
fi

if [ "${1:-}" = "--start" ]; then
  if [ "$PLACEHOLDERS" = yes ]; then
    echo "Refusing to start: $ENV_FILE still contains placeholder tokens." >&2
    echo "Edit $ENV_FILE and replace both replace-with placeholders with random tokens, then run: systemctl enable --now jev-label-collector" >&2
    exit 2
  fi
  systemctl enable --now jev-label-collector
  systemctl --no-pager status jev-label-collector || true
else
  echo "Installed. Nothing was started."
  if [ "$PLACEHOLDERS" = yes ]; then
    echo "NEXT: $ENV_FILE still contains replace-with placeholder tokens."
  fi
  echo "Before starting, edit $ENV_FILE and replace both tokens with different random values (at least 16 characters)."
  echo "Only after that, run: systemctl enable --now jev-label-collector"
  echo "The collector refuses to start while a token is a replace-with placeholder."
fi
