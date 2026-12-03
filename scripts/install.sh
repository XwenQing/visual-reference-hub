#!/usr/bin/env bash
set -euo pipefail

desk_install_dir="${REFERENCE_HUB_INSTALL_DIR:-$HOME/VisualReferenceHub}"
desk_repo='https://github.com/XwenQing/visual-reference-hub.git'
command -v git >/dev/null || { echo '请先安装 Git（macOS 可运行 xcode-select --install）。' >&2; exit 1; }
if [[ -d "$desk_install_dir/.git" ]]; then
  [[ "$(git -C "$desk_install_dir" remote get-url origin)" == "$desk_repo" || "$(git -C "$desk_install_dir" remote get-url origin)" == "${desk_repo%.git}" ]] || { echo '目标目录的仓库来源不匹配。' >&2; exit 1; }
  [[ -z "$(git -C "$desk_install_dir" status --porcelain)" ]] || { echo '目标目录有本地改动，请先保存后再更新。' >&2; exit 1; }
  git -C "$desk_install_dir" pull --ff-only origin main
else
  if [[ -e "$desk_install_dir" ]]; then
    echo '目标目录已存在且不是本项目 Git 仓库，请另设 REFERENCE_HUB_INSTALL_DIR。' >&2
    exit 1
  fi
  git clone --depth 1 --branch main -- "$desk_repo" "$desk_install_dir"
fi
cd -- "$desk_install_dir"
if [[ ! -x .venv/bin/python ]]; then
  if command -v uv >/dev/null; then
    uv python install 3.12
    uv venv --python 3.12 .venv
  elif command -v python3.12 >/dev/null; then
    python3.12 -m venv .venv
  else
    echo '请先安装 Python 3.12 或 uv，再重新运行此安装器。' >&2
    exit 1
  fi
fi
.venv/bin/python -c 'import sys; assert sys.version_info[:2] == (3, 12), "需要 Python 3.12"'
desk_index="${REFERENCE_HUB_PIP_INDEX:-${UV_DEFAULT_INDEX:-https://pypi.tuna.tsinghua.edu.cn/simple}}"
export UV_HTTP_TIMEOUT="${UV_HTTP_TIMEOUT:-60}"
if command -v uv >/dev/null; then
  uv pip install --python .venv/bin/python --native-tls --default-index "$desk_index" -r requirements.txt -r requirements-mcp.txt \
    || uv pip install --python .venv/bin/python --native-tls -r requirements.txt -r requirements-mcp.txt
else
  .venv/bin/python -m pip install --timeout 60 -i "$desk_index" -r requirements.txt -r requirements-mcp.txt \
    || .venv/bin/python -m pip install --timeout 60 -r requirements.txt -r requirements-mcp.txt
fi
.venv/bin/python scripts/setup_codex.py
open 'http://127.0.0.1:8766/' || true
