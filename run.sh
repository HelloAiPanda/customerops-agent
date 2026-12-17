#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")"

PYTHON_BIN="${PYTHON:-python3}"
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  PYTHON_BIN=python
fi
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "[ERROR] 未找到 python3/python，请先安装 Python 3.10+。" >&2
  exit 1
fi

PORT="${1:-8123}"
echo "============================================================"
echo "  CX Sentinel - Customer Service Analysis Agent"
echo "  http://127.0.0.1:${PORT}"
echo "  Ctrl+C to stop"
echo "============================================================"
exec "$PYTHON_BIN" -m app.cli serve --port "$PORT" --open
