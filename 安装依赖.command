#!/bin/zsh
set -e
TASK_DIR="${0:A:h}"
cd "$TASK_DIR"
if command -v uv >/dev/null 2>&1; then
  uv venv --python 3.12 .venv
  uv pip install --python .venv/bin/python -r requirements.txt
elif command -v python3.12 >/dev/null 2>&1; then
  python3.12 -m venv .venv
  .venv/bin/python -m pip install -r requirements.txt
else
  echo "需要 Python 3.12 或 uv。本机没有找到，请让 Codex 检查环境。"
  read -k 1 "?按任意键关闭"
  exit 1
fi
echo "依赖就绪，可以双击 启动参考图工作台.command。"
