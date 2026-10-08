#!/bin/zsh
set -e
TASK_DIR="${0:A:h}"
cd "$TASK_DIR"
if [[ ! -x .venv/bin/python ]]; then
  echo "先双击 安装依赖.command，完成后再启动。"
  read -k 1 "?按任意键关闭"
  exit 1
fi
exec .venv/bin/python launcher.py
