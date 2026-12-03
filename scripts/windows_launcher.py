"""Small double-click entry points; user paths are always subprocess arguments."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def dependencies():
    if sys.version_info[:2] != (3, 12):
        raise RuntimeError('请安装 Python 3.12，再运行安装依赖。')
    python = ROOT / '.venv/Scripts/python.exe'
    if not python.is_file():
        subprocess.run([sys.executable, '-m', 'venv', str(ROOT / '.venv')], check=True)
    uv = shutil.which('uv')
    args = ([uv, 'pip', 'install', '--python', str(python)] if uv else [str(python), '-m', 'pip', 'install'])
    subprocess.run([*args, '-r', str(ROOT / 'requirements.txt'), '-r', str(ROOT / 'requirements-mcp.txt')], check=True, cwd=ROOT)


def browser():
    from art_collector.platform_auth import find_chrome_executable, _Browser
    from types import SimpleNamespace
    import httpx
    chrome = find_chrome_executable()
    if chrome is None:
        raise RuntimeError('请先安装 Google Chrome 或 Microsoft Edge。')
    directory = Path.home() / '.config/reference-hub'
    profile = directory / 'huaban-profile'
    if profile.is_symlink() or (profile.exists() and not profile.is_dir()):
        raise RuntimeError('专用浏览器目录无效。')
    # Reuse the same exact-profile CDP verification used by login browsers.
    verifier = _Browser(SimpleNamespace(data_dir=directory), 9335)
    verifier.profile = str(profile.resolve())
    try:
        verifier.verify()
        print('花瓣专用浏览器已运行，请在专用窗口登录花瓣。')
        return
    except httpx.ConnectError:
        pass
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 9335))
    profile.mkdir(parents=True, exist_ok=True)
    subprocess.Popen([str(chrome), '--remote-debugging-address=127.0.0.1', '--remote-debugging-port=9335',
                      '--remote-allow-origins=http://127.0.0.1:9335', '--user-data-dir=' + str(profile),
                      '--enable-automation', '--no-first-run', '--no-default-browser-check', 'https://huaban.com/'],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000))
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            verifier.verify()
            print('花瓣专用浏览器已启动，请登录后保持窗口打开。')
            return
        except httpx.ConnectError:
            time.sleep(.2)
    raise RuntimeError('浏览器尚未就绪，请检查 9335 端口。')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['dependencies', 'start', 'browser'])
    args = parser.parse_args()
    try:
        if args.action == 'dependencies':
            dependencies()
        elif args.action == 'browser':
            browser()
        else:
            import local_service
            xml, _ = local_service.service_paths()
            if not xml.is_file():
                data = Path(os.environ.get('REFERENCE_HUB_DATA') or ROOT / 'data').resolve()
                data.mkdir(parents=True, exist_ok=True)
                local_service.install(data, Path(os.environ.get('REFERENCE_HUB_CONFIG') or ROOT / 'config/ai.json').resolve())
            else:
                subprocess.run([sys.executable, str(ROOT / 'local_service.py'), 'start'], check=True, cwd=ROOT,
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000))
            webbrowser.open('http://127.0.0.1:8766/')
        return 0
    except Exception:
        print('操作未完成，请检查 Python 3.12、依赖、浏览器或后台服务日志。', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
