#!/usr/bin/env sh
# InquiryOS app: install dependencies into ./.venv (no Docker needed). Needs Python 3.10+.
set -eu
cd "$(dirname "$0")"
PY="${PYTHON:-python3}"
if ! command -v "$PY" >/dev/null 2>&1; then
  echo "未找到 python3。请先安装 Python 3.10 或更高版本。" >&2
  exit 1
fi
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' || {
  echo "需要 Python 3.10 或更高版本。" >&2
  exit 1
}
if [ ! -x .venv/bin/python ]; then
  "$PY" -m venv .venv
fi
.venv/bin/python -m pip install --upgrade pip >/dev/null
.venv/bin/python -m pip install -r requirements.lock.txt
echo "安装完成。启动：./start.sh    停止：./stop.sh"
