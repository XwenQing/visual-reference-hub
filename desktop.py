"""Installed desktop entry point and local MCP gateway (no system Python needed)."""
from __future__ import annotations

import argparse
from contextlib import asynccontextmanager
from functools import lru_cache
import hashlib
import html
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import webbrowser

import httpx
from starlette.requests import Request

from file_lock import lock_file, unlock_file
from process_utils import process_exists

ROOT = Path(__file__).resolve().parent
PORTS = range(8766, 8776)


def state_directory(platform=None, home=None, environment=None) -> Path:
    environment = os.environ if environment is None else environment
    home = Path.home() if home is None else Path(home)
    platform = sys.platform if platform is None else platform
    if environment.get('REFERENCE_HUB_HOME'):
        return Path(environment['REFERENCE_HUB_HOME']).expanduser().resolve()
    if platform == 'darwin':
        return home / 'Library/Application Support/VisualReferenceHub'
    if platform == 'win32':
        return Path(environment.get('LOCALAPPDATA', str(home / 'AppData/Local'))) / 'VisualReferenceHub'
    return Path(environment.get('XDG_DATA_HOME', str(home / '.local/share'))) / 'VisualReferenceHub'


def configure_environment() -> Path:
    directory = state_directory()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.environ.setdefault('REFERENCE_HUB_DATA', str(directory / 'data'))
    os.environ.setdefault('REFERENCE_HUB_CONFIG', str(directory / 'config/ai.json'))
    os.environ.setdefault('HUABAN_BROWSER_CONFIG_DIR', str(directory / 'browser-bridge'))
    os.environ.setdefault('HUABAN_BROWSER_CDP_PORT', '9335')
    os.environ.setdefault('PYTHONUTF8', '1')
    os.environ.setdefault('PYTHONIOENCODING', 'utf-8')
    os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
    sys.dont_write_bytecode = True
    return directory


def console_python() -> Path:
    python = Path(sys.executable).absolute()
    if python.name.lower() == 'pythonw.exe':
        return python.with_name('python.exe')
    return python


def service_python() -> Path:
    python = console_python()
    if sys.platform == 'win32':
        windowless = python.with_name('pythonw.exe')
        if windowless.is_file():
            return windowless
    return python


def mcp_configuration(directory: Path, python: Path | None = None, entry: Path | None = None) -> dict:
    return {'mcpServers': {'visual-reference-hub': {
        'command': str(python or console_python()),
        'args': ['-B', '-X', 'utf8', str(entry or (ROOT / 'desktop.py')), '--mcp'],
        'env': {'REFERENCE_HUB_HOME': str(directory)},
    }}}


def write_json(path: Path, values: dict) -> None:
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent,
            prefix=path.name + '.', suffix='.tmp', delete=False) as stream:
        temporary = Path(stream.name)
        json.dump(values, stream, ensure_ascii=False, indent=2)
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


@lru_cache(maxsize=1)
def build_id() -> str:
    info = ROOT.parent / 'build-info.json'
    if info.is_file():
        return json.loads(info.read_text(encoding='utf-8'))['source_snapshot_sha256']
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def state_key(directory: Path) -> str:
    return hashlib.sha256(str(directory.resolve()).encode('utf-8')).hexdigest()


def discover_instance(directory: Path, client: httpx.Client | None = None, *, check_build=True) -> str | None:
    try:
        record = json.loads((directory / 'runtime.json').read_text(encoding='utf-8'))
        url, identity = record.get('url'), record.get('instance_id')
        if (not isinstance(url, str) or not re.fullmatch(r'http://127\.0\.0\.1:[0-9]{1,5}', url)
                or not 1024 <= int(url.rsplit(':', 1)[1]) <= 65535
                or not isinstance(identity, str) or not re.fullmatch(r'[0-9a-f]{32}', identity)):
            return None
        if client is None:
            with httpx.Client(timeout=0.7, trust_env=False, follow_redirects=False) as local:
                return discover_instance(directory, local, check_build=check_build)
        response = client.get(url + '/api/desktop', timeout=0.7)
        if response.status_code == 200 and len(response.content) < 65536:
            result = response.json()
            if (result.get('app') == 'visual-reference-hub-desktop' and result.get('instance_id') == identity
                    and result.get('state_key') == state_key(directory)):
                if check_build and result.get('build_id') != build_id():
                    raise RuntimeError('已有其他版本的工作台运行；请先在 MCP 接入页停止旧版本，再打开新版。')
                return url
    except (OSError, ValueError, TypeError, AttributeError, httpx.HTTPError):
        pass
    return None


def available_port() -> int:
    for port in PORTS:
        try:
            with socket.socket() as listener:
                listener.bind(('127.0.0.1', port))
            return port
        except OSError:
            continue
    raise RuntimeError('8766–8775 端口均被占用，请关闭旧工作台后再启动。')


def _delete_windows_scheduler_task(task_name: str) -> None:
    try:
        import pythoncom
        import win32com.client
    except ImportError:
        return
    pythoncom.CoInitialize()
    try:
        service = win32com.client.Dispatch('Schedule.Service')
        service.Connect()
        service.GetFolder('\\').DeleteTask(task_name, 0)
    except Exception:
        pass
    finally:
        pythoncom.CoUninitialize()


def _launch_via_windows_scheduler(command: list[str], directory: Path, log_path: Path) -> str | None:
    """Spawn the background desktop service via Task Scheduler so a parent MCP Job Object cannot kill it."""
    try:
        import pythoncom
        import win32com.client
    except ImportError:
        return None
    pythoncom.CoInitialize()
    try:
        service = win32com.client.Dispatch('Schedule.Service')
        service.Connect()
        folder = service.GetFolder('\\')
        task_def = service.NewTask(0)
        task_def.RegistrationInfo.Description = 'Visual Reference Hub local desktop service'
        settings = task_def.Settings
        settings.Enabled = True
        settings.Hidden = True
        settings.AllowDemandStart = True
        settings.DisallowStartIfOnBatteries = False
        settings.StopIfGoingOnBatteries = False
        settings.ExecutionTimeLimit = 'PT0S'
        settings.MultipleInstances = 0
        action = task_def.Actions.Create(0)
        exe = str(service_python())
        action.Path = f'"{exe}"' if ' ' in exe else exe
        action.Arguments = subprocess.list2cmdline([*command[1:], '--log', str(log_path)])
        action.WorkingDirectory = str(directory)
        task_name = f'VisualReferenceHub-Serve-{uuid.uuid4().hex[:12]}'
        registered = folder.RegisterTaskDefinition(task_name, task_def, 6, '', '', 3)
        registered.Run(None)
        return task_name
    except Exception as exc:
        try:
            with log_path.open('a', encoding='utf-8') as log:
                log.write(f'[desktop] Windows scheduler fallback failed: {exc}\n')
        except OSError:
            pass
        return None
    finally:
        pythoncom.CoUninitialize()


def _spawn_service_process(command: list[str], directory: Path, environment: dict[str, str], log_path: Path):
    if sys.platform != 'win32':
        with log_path.open('ab') as log:
            child = subprocess.Popen(command, cwd=directory, env=environment,
                stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
        return child, None
    no_window = getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)
    new_group = getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0x00000200)
    breakaway = getattr(subprocess, 'CREATE_BREAKAWAY_FROM_JOB', 0x01000000)
    try:
        with log_path.open('ab') as log:
            child = subprocess.Popen(command, cwd=directory, env=environment,
                stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                creationflags=no_window | new_group | breakaway)
        return child, None
    except PermissionError:
        task_name = _launch_via_windows_scheduler(command, directory, log_path)
        if task_name:
            return None, task_name
    with log_path.open('ab') as log:
        child = subprocess.Popen(command, cwd=directory, env=environment,
            stdin=subprocess.DEVNULL, stdout=log, stderr=log,
            creationflags=no_window | new_group)
    return child, None


def ensure_service(directory: Path) -> str:
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (directory / 'start.lock').open('a+b') as startup:
        # Startup must stay bounded even if another launch stalls.
        deadline = time.monotonic() + 40
        while True:
            try:
                lock_file(startup, blocking=False)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise RuntimeError('工作台正在启动，请稍后重试。') from None
                time.sleep(0.1)
        try:
            existing = discover_instance(directory)
            if existing:
                return existing
            port = available_port()
            log_path = directory / 'desktop.log'
            # Keep a bounded previous log without ever logging credentials here.
            if log_path.exists() and log_path.stat().st_size > 5 * 1024 * 1024:
                log_path.replace(directory / 'desktop.previous.log')
            command = [str(console_python()), '-B', '-X', 'utf8', str(ROOT / 'desktop.py'),
                       '--serve', '--port', str(port), '--instance', uuid.uuid4().hex,
                       '--home', str(directory)]
            environment = {**os.environ, 'REFERENCE_HUB_HOME': str(directory)}
            child, scheduled_task = _spawn_service_process(command, directory, environment, log_path)
            try:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    url = discover_instance(directory)
                    if url:
                        if child is not None:
                            # A stdio host may outlive its backend; reap that child so
                            # an exited POSIX process cannot remain a zombie forever.
                            threading.Thread(target=child.wait, name='reference-hub-reaper', daemon=True).start()
                        return url
                    if child is not None and child.poll() is not None:
                        raise RuntimeError(f'工作台启动失败，请查看 {log_path}')
                    time.sleep(0.15)
                raise RuntimeError(f'工作台启动超时，请查看 {log_path}')
            finally:
                if scheduled_task:
                    _delete_windows_scheduler_task(scheduled_task)
        finally:
            unlock_file(startup)


class LocalOnly:
    """Apply origin/Host checks to the MCP mount as well as desktop controls."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'http':
            from starlette.requests import Request
            from starlette.responses import JSONResponse
            request = Request(scope)
            origin = request.headers.get('origin')
            if (request.url.hostname not in {'127.0.0.1', 'localhost', '::1', 'testserver'}
                    or (origin and origin != 'http://' + request.headers.get('host', ''))):
                await JSONResponse({'detail': '仅允许本机同源访问'}, status_code=403)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def create_application(directory: Path, port: int, identity: str):
    from fastapi import FastAPI
    from starlette.background import BackgroundTask
    from starlette.requests import Request
    from fastapi.responses import HTMLResponse, JSONResponse
    import app as workbench
    from reference_mcp import ReferenceHubClient, create_server

    base = f'http://127.0.0.1:{port}'
    mcp = create_server(ReferenceHubClient(base))
    mcp.settings.streamable_http_path = '/'
    mcp.settings.json_response = True
    mcp.settings.stateless_http = True
    transport = mcp.streamable_http_app()

    @asynccontextmanager
    async def lifespan(application):
        async with mcp.session_manager.run():
            write_json(directory / 'runtime.json', {'url': base, 'instance_id': identity})
            write_json(directory / 'mcp.json', mcp_configuration(directory))
            yield

    gateway = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    gateway.add_middleware(LocalOnly)

    @gateway.get('/api/desktop')
    def desktop_info():
        return {'app': 'visual-reference-hub-desktop', 'instance_id': identity,
                'state_key': state_key(directory), 'build_id': build_id(),
                'pid': os.getpid(),
                'version': workbench.VERSION, 'mcp_url': base + '/mcp/'}

    @gateway.get('/', response_class=HTMLResponse)
    def home_page():
        page = (workbench.ROOT / 'static/index.html').read_text(encoding='utf-8')
        page = page.replace('<div class="topbar-meta">', '<div class="topbar-meta"><a class="ai-badge" href="/desktop">MCP 接入</a>', 1)
        return page.replace('</head>', '''<style>@media(max-width:768px){
.topbar{height:auto;min-height:64px;flex-wrap:wrap;gap:12px;padding-top:12px;padding-bottom:12px}
.topbar .brand{flex-shrink:0}.topbar-meta{width:100%;flex-wrap:wrap}
.topbar-meta .ai-badge{white-space:nowrap}}
</style></head>''', 1)

    @gateway.post('/desktop/stop')
    def stop_desktop(request: Request):
        if request.headers.get('X-Reference-Instance') != identity:
            return JSONResponse({'detail': '请从当前工作台停止服务'}, status_code=403)
        import idea_routes
        with workbench.LOCK:
            active = any(row.get('status') in workbench.ACTIVE | {'running'}
                         or row.get('external', {}).get('status') in {'queued', 'searching', 'running'}
                         for _, row in workbench.VISUAL_RESULTS.values())
            for path in workbench.DATA.glob('*/job.json'):
                try:
                    active |= json.loads(path.read_text(encoding='utf-8')).get('status') in workbench.ACTIVE
                except (OSError, ValueError):
                    continue
        with idea_routes.LOCK:
            active |= any(row.get('status') in {'queued', 'running'} for row in idea_routes.TASKS.values())
        if active:
            return JSONResponse({'detail': '仍有任务进行中，请先停止任务并等待结束。'}, status_code=409)
        shutdown = getattr(gateway.state, 'shutdown', lambda: None)
        return JSONResponse({'stopped': True}, background=BackgroundTask(shutdown))

    @gateway.get('/desktop/mcp.json')
    def download_configuration():
        return JSONResponse(mcp_configuration(directory), headers={
            'Content-Disposition': 'attachment; filename="reference-hub-mcp.json"'})

    @gateway.post('/desktop/huaban-browser')
    def open_huaban_browser():
        try:
            start_huaban_browser(directory)
        except (OSError, RuntimeError) as exc:
            return JSONResponse({'detail': str(exc)}, status_code=503)
        return {'detail': '花瓣专用浏览器已连接；请在该窗口登录并完成验证。'}

    @gateway.get('/desktop', response_class=HTMLResponse)
    def connection_page():
        configuration = html.escape(json.dumps(mcp_configuration(directory), ensure_ascii=False, indent=2))
        return f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>MCP 接入 · 参考图工作台</title>
<style>body{{max-width:860px;margin:48px auto;padding:0 24px;font:16px/1.8 system-ui;color:#172033;background:#f8f9fa}}a{{color:#2563eb}}pre{{background:white;padding:20px;border:1px solid #ddd;border-radius:12px;overflow:auto}}code{{word-break:break-all}}h1{{font-size:28px}}button{{padding:10px 16px;cursor:pointer}}</style>
<a href="/">← 返回工作台</a><h1>连接你的 AI 软件</h1>
<p>支持标准 MCP 工具发现和调用，搜索、查看结果、Eagle 检索共用当前工作台。</p>
<h2>Streamable HTTP</h2><p>在支持本机 HTTP MCP 的客户端填入：</p><pre>{base}/mcp/</pre>
<h2>stdio</h2><p>将以下配置合并到客户端的 mcpServers；此入口会自动启动工作台。</p>
<p><a href="/desktop/mcp.json" download>下载 MCP 配置</a></p><pre>{configuration}</pre>
<p>配置保存在 <code>{html.escape(str(directory / 'mcp.json'))}</code>。升级后首次启动会刷新安装路径。</p>
<p>图片与模型设置保存在 <code>{html.escape(str(directory))}</code>。卸载应用会保留这些资料。</p>
<p><button id="huaban">打开花瓣专用浏览器</button><span id="huaban-result" role="status"></span></p>
<p>关闭浏览器后服务继续运行；仅支持同一台电脑上的客户端。搜索使用模型或导入 Eagle 时沿用工作台当前设置。</p>
<p><button id="stop">停止工作台</button><span id="stop-result" role="status"></span></p>
<script>document.getElementById('stop').onclick=async()=>{{try{{const r=await fetch('/desktop/stop',{{method:'POST',headers:{{'X-Reference-Instance':'{identity}'}}}});const d=await r.json();document.getElementById('stop-result').textContent=r.ok?' 已停止，可关闭页面。':d.detail;}}catch(e){{document.getElementById('stop-result').textContent=' 无法确认状态，请重新打开工作台。';}}}};</script>
<script>document.getElementById('huaban').onclick=async()=>{{const out=document.getElementById('huaban-result');out.textContent=' 正在启动…';try{{const r=await fetch('/desktop/huaban-browser',{{method:'POST'}});const d=await r.json();out.textContent=' '+d.detail;}}catch(e){{out.textContent=' 无法连接，请重新打开工作台后重试。';}}}};</script>
</html>'''

    gateway.mount('/mcp', transport)
    gateway.mount('/', workbench.app)
    return gateway


def serve(directory: Path, port: int, identity: str) -> None:
    import uvicorn
    # Hold the lock for the entire lifetime, including interrupted startup.
    with (directory / 'service.lock').open('a+b') as lifetime:
        lock_file(lifetime, blocking=False)
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', port))
            import app as workbench
            workbench.recover_interrupted_jobs()
            application = create_application(directory, port, identity)
            server = uvicorn.Server(uvicorn.Config(application, log_level='warning', timeout_graceful_shutdown=5))
            application.state.shutdown = lambda: setattr(server, 'should_exit', True)
            server.run(sockets=[listener])


def stop_service(directory: Path) -> None:
    with httpx.Client(timeout=3, trust_env=False) as client:
        url = discover_instance(directory, client, check_build=False)
        pid = None
        if url:
            info = client.get(url + '/api/desktop').json()
            identity, pid = info['instance_id'], info.get('pid')
            response = client.post(url + '/desktop/stop', headers={'X-Reference-Instance': identity})
            if response.status_code != 200:
                raise RuntimeError('仍有任务运行，请在工作台停止任务并等待结束，再更新或卸载。')
        # A closed HTTP socket alone does not mean Windows has released Python's DLLs.
        deadline = time.monotonic() + 10
        with (directory / 'service.lock').open('a+b') as lifetime:
            while True:
                if discover_instance(directory, client, check_build=False) is None:
                    try:
                        lock_file(lifetime, blocking=False)
                    except BlockingIOError:
                        pass
                    else:
                        unlock_file(lifetime)
                        if pid is None or not process_exists(pid):
                            return
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.1)
        raise RuntimeError('工作台尚未退出，请稍后重试。')


def find_chrome() -> Path:
    if sys.platform == 'win32':
        paths = [Path(os.environ[name]) / 'Google/Chrome/Application/chrome.exe'
                 for name in ('LOCALAPPDATA', 'PROGRAMFILES', 'PROGRAMFILES(X86)') if os.environ.get(name)]
    else:
        paths = [Path('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'),
                 Path.home() / 'Applications/Google Chrome.app/Contents/MacOS/Google Chrome']
    for path in paths:
        if path.is_file():
            return path
    raise RuntimeError('未找到 Google Chrome，请先安装 Chrome，再启动花瓣专用浏览器。')


def chrome_connected() -> bool:
    try:
        with httpx.Client(timeout=1, trust_env=False) as client:
            response = client.get('http://127.0.0.1:9335/json/version')
        data = response.json()
        return response.status_code == 200 and 'Chrome/' in str(data.get('Browser', ''))
    except (httpx.HTTPError, ValueError, AttributeError):
        return False


def start_huaban_browser(directory: Path) -> None:
    if chrome_connected():
        return
    with socket.socket() as test:
        try:
            test.bind(('127.0.0.1', 9335))
        except OSError:
            raise RuntimeError('9335 端口被其他程序占用，请检查花瓣专用浏览器。') from None
    profile = directory / 'browser-bridge/huaban-profile'
    profile.mkdir(parents=True, exist_ok=True, mode=0o700)
    options = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {'start_new_session': True}
    subprocess.Popen([str(find_chrome()), '--remote-debugging-port=9335',
        '--remote-debugging-address=127.0.0.1', '--remote-allow-origins=http://127.0.0.1:9335',
        f'--user-data-dir={profile}', '--no-first-run', '--no-default-browser-check', 'https://huaban.com/'],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **options)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if chrome_connected():
            return
        time.sleep(0.2)
    raise RuntimeError('花瓣专用浏览器连接超时，请检查 Chrome 并重试。')


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='参考图工作台 · 安装版与 MCP')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--mcp', action='store_true', help='启动 MCP stdio；自动启动后台工作台')
    modes.add_argument('--serve', action='store_true', help='运行后台本机 HTTP / MCP 服务')
    modes.add_argument('--mcp-config', action='store_true', help='输出当前安装位置的 MCP JSON 配置')
    modes.add_argument('--connections', action='store_true', help='打开 MCP 接入页面')
    modes.add_argument('--stop', action='store_true', help='无进行中任务时停止安装版服务')
    modes.add_argument('--huaban-browser', action='store_true', help='打开独立资料目录的花瓣 Chrome')
    parser.add_argument('--port', type=int, default=8766)
    parser.add_argument('--instance', default=None)
    parser.add_argument('--home', default=None)
    parser.add_argument('--log', default=None)
    args = parser.parse_args(argv)
    if args.home:
        os.environ['REFERENCE_HUB_HOME'] = args.home
    directory = configure_environment()
    if args.mcp_config:
        print(json.dumps(mcp_configuration(directory), ensure_ascii=False, indent=2))
    elif args.stop:
        stop_service(directory)
    elif args.huaban_browser:
        start_huaban_browser(directory)
    elif args.serve:
        if not 1024 <= args.port <= 65535:
            parser.error('端口必须为 1024–65535')
        log_handle = None
        if args.log:
            log_handle = Path(args.log).open('a', encoding='utf-8', buffering=1)
            sys.stdout = log_handle
            sys.stderr = log_handle
        elif sys.stdout is None or sys.stderr is None:
            log_handle = (directory / 'desktop.log').open('a', encoding='utf-8', buffering=1)
            if sys.stdout is None:
                sys.stdout = log_handle
            if sys.stderr is None:
                sys.stderr = log_handle
        try:
            serve(directory, args.port, args.instance or uuid.uuid4().hex)
        finally:
            if log_handle is not None:
                log_handle.close()
    else:
        url = ensure_service(directory)
        write_json(directory / 'mcp.json', mcp_configuration(directory))
        if args.mcp:
            from reference_mcp import ReferenceHubClient, create_server
            create_server(ReferenceHubClient(url)).run(transport='stdio')
        else:
            webbrowser.open(url + ('/desktop' if args.connections else ''))
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError) as exc:
        message = str(exc)
        if sys.stderr is not None:
            print(message, file=sys.stderr)
        elif os.name == 'nt':
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, message, '参考图工作台', 0x10)
        raise SystemExit(1) from None
