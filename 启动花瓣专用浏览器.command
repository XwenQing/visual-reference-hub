#!/bin/zsh
set -eu
TASK_DIR="${0:A:h}"
cd "$TASK_DIR"
if [[ ! -x .venv/bin/python ]]; then
  echo "请先双击 安装依赖.command，再启动花瓣专用浏览器。"
  read -k 1 "?按任意键关闭"
  exit 1
fi

if .venv/bin/python - <<'PY'
import json
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

PORT = 9335
ORIGIN = f"http://127.0.0.1:{PORT}"
opener = build_opener(ProxyHandler({}))


def chrome_connected():
    try:
        with opener.open(Request(ORIGIN + "/json/version"), timeout=2) as response:
            raw = response.read(256 * 1024 + 1)
        if len(raw) > 256 * 1024:
            return False
        data = json.loads(raw)
        if not isinstance(data, dict) or "Chrome/" not in str(data.get("Browser", "")):
            return False
        endpoint = urlsplit(str(data.get("webSocketDebuggerUrl", "")))
        return (endpoint.scheme == "ws" and endpoint.hostname in {"127.0.0.1", "localhost"}
                and endpoint.port == PORT and not endpoint.username and not endpoint.password)
    except (OSError, ValueError):
        return False


if chrome_connected():
    print("花瓣专用 Chrome 已在 9335 运行，继续使用现有会话。")
    print("请保持浏览器打开；回工作台点击刷新，勾选花瓣开始搜集。")
    sys.exit(0)

try:
    with socket.create_connection(("127.0.0.1", PORT), timeout=1):
        print("9335 端口被其他程序占用，或 Chrome 调试接口不可用。请检查后重试。", file=sys.stderr)
        sys.exit(1)
except OSError:
    pass

chrome = next((path for path in (
    Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
    Path.home() / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
) if path.is_file()), None)
if chrome is None:
    print("未找到 Google Chrome。请先安装 Chrome，再双击此脚本。", file=sys.stderr)
    sys.exit(1)

state_dir = Path.home() / ".config" / "reference-hub"
profile = state_dir / "huaban-profile"
state_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
state_dir.chmod(0o700)
profile.mkdir(mode=0o700, exist_ok=True)
profile.chmod(0o700)

subprocess.Popen([
    str(chrome),
    f"--remote-debugging-port={PORT}",
    "--remote-debugging-address=127.0.0.1",
    f"--remote-allow-origins={ORIGIN}",
    f"--user-data-dir={profile}",
    "--no-first-run",
    "--no-default-browser-check",
    "https://huaban.com/",
], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

deadline = time.monotonic() + 20
while time.monotonic() < deadline:
    if chrome_connected():
        print("花瓣专用浏览器已启动。首次使用请在专用窗口登录花瓣。")
        print(f"独立资料目录：{profile}")
        print("请保持浏览器打开；回工作台点击刷新，勾选花瓣开始搜集。")
        sys.exit(0)
    time.sleep(0.3)
print("Chrome 尚未提供 9335 调试接口，请检查专用窗口是否成功启动。", file=sys.stderr)
sys.exit(1)
PY
then
  exit 0
else
  read -k 1 "?按任意键关闭"
  exit 1
fi
