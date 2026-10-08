"""Open a local, foreground reference workspace; never install a daemon."""
import json
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LOCAL_HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))

def identify(port):
    try:
        with LOCAL_HTTP.open(f"http://127.0.0.1:{port}/api/status", timeout=3) as response:
            return json.load(response).get("app") == "visual-reference-hub"
    except Exception:
        return False

def main():
    for port in range(8766, 8776):
        if identify(port):
            webbrowser.open(f"http://127.0.0.1:{port}")
            print(f"参考图工作台已打开：http://127.0.0.1:{port}")
            return
    port = None
    for candidate in range(8766, 8776):
        try:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", candidate))
            port = candidate
            break
        except OSError:
            pass
    if port is None:
        raise SystemExit("8766–8775 端口均被占用，请关闭旧工作台后再启动")
    process = subprocess.Popen([sys.executable, str(ROOT / "app.py"), "--port", str(port)], cwd=ROOT)
    try:
        for _ in range(80):
            if identify(port):
                webbrowser.open(f"http://127.0.0.1:{port}")
                print(f"参考图工作台：http://127.0.0.1:{port}\n保留此窗口即可使用；按 Ctrl+C 停止。")
                process.wait()
                return
            if process.poll() is not None:
                raise SystemExit("工作台未启动，请查看上面的提示")
            time.sleep(0.25)
        raise SystemExit("工作台启动超时")
    except KeyboardInterrupt:
        pass
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()

if __name__ == "__main__":
    main()
