#!/usr/bin/env sh
# InquiryOS app: start locally in the background (default http://127.0.0.1:8000). Extra args go to the launcher.
set -eu
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "尚未安装。请先运行 ./install.sh" >&2
  exit 1
fi
exec .venv/bin/python -m app.launcher start "$@"
