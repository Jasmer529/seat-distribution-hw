#!/bin/sh
# reproduce.sh —— macOS / Linux 一键复现入口（薄包装，核心逻辑在 reproduce.py）
# 用法：sh reproduce.sh [参数透传给 reproduce.py，如 --keep-artifacts]
set -u

cd "$(dirname "$0")" || exit 2

# 优先用仓库 .venv 的 python（uv sync 已装好依赖）；
# 没有的话退回系统 python3 —— reproduce.py 内部还会再探测 client 的运行方式。
if [ -x ../../.venv/bin/python ]; then
    PY=../../.venv/bin/python
elif command -v python3 >/dev/null 2>&1; then
    PY=python3
elif command -v python >/dev/null 2>&1; then
    PY=python
else
    echo "[reproduce] 找不到 python3，请先安装 Python 3.10+" >&2
    exit 2
fi

exec "$PY" reproduce.py "$@"
