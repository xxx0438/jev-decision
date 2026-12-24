#!/usr/bin/env sh
# InquiryOS app: stop the background app started by ./start.sh.
set -eu
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "尚未安装。请先运行 ./install.sh" >&2
  exit 1
fi
exec .venv/bin/python -m app.launcher stop "$@"
