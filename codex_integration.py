"""Credential-free Codex discovery and command formatting shared by setup and API."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

REPO_URL = 'https://github.com/XwenQing/visual-reference-hub'


def codex_binary():
    found = shutil.which('codex')
    if found:
        return found
    for path in ('/Applications/Codex.app/Contents/Resources/codex',
                 '/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex'):
        if Path(path).is_file() and os.access(path, os.X_OK):
            return path
    return None


def mcp_arguments(root=None, executable=None):
    root = Path(root or Path(__file__).resolve().parent)
    return ['mcp', 'add', 'visual-reference-hub', '--env', 'REFERENCE_HUB_URL=http://127.0.0.1:8766',
            '--', str(executable or sys.executable), str(root / 'reference_mcp.py')]


def mcp_command(root=None, executable=None, platform=None):
    args = mcp_arguments(root, executable)
    if (platform or sys.platform) == 'win32':
        quote = lambda value: '"' + value.replace('"', '\\"') + '"'
    else:
        quote = lambda value: "'" + value.replace("'", "'\"'\"'") + "'"
    return 'codex ' + ' '.join(args[:-2]) + ' ' + ' '.join(quote(value) for value in args[-2:])


def codex_readiness(root=None, executable=None, platform=None, probe=True):
    target = platform or sys.platform
    binary = codex_binary()
    result = {'installed': bool(binary), 'logged_in': False,
              'detail': '未找到 Codex CLI；请安装 Codex 后运行 codex login。',
              'mcp_command': mcp_command(root, executable, target)}
    if not binary:
        return result
    result['detail'] = '已找到 Codex CLI；请运行 codex login status 确认登录。'
    if probe:
        try:
            process = subprocess.run([binary, 'login', 'status'], capture_output=True, text=True,
                                     timeout=8, check=False,
                                     **({'creationflags': getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)} if target == 'win32' else {}))
            message = (process.stdout + process.stderr).lower()
            result['logged_in'] = process.returncode == 0 and 'logged in' in message and 'not logged in' not in message
            result['detail'] = 'Codex 已登录，可以接入本工作台。' if result['logged_in'] else '请在终端运行 codex login 完成登录后重试。'
        except (OSError, subprocess.SubprocessError):
            pass
    return result
