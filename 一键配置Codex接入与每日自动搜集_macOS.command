#!/bin/bash
set -euo pipefail
desk_root="$(cd -- "$(dirname -- "$0")" && pwd)"
cd -- "$desk_root"
if [[ ! -x .venv/bin/python ]]; then
  echo '请先安装依赖，再配置 Codex 接入。' >&2
  read -r -p '按回车关闭…' _desk_reply
  exit 1
fi
.venv/bin/python scripts/setup_codex.py
