"""Install and manage the user's local reference hub service."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import plistlib
import shutil
import socket
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

import httpx

ROOT = Path(__file__).resolve().parent
LABEL = "local.visual-reference-hub"
PORT = 8766
BASE_URL = f"http://127.0.0.1:{PORT}"
ACTIVE = {"queued", "planning", "searching", "downloading", "classifying", "syncing"}
BOOTSTRAP_RETRY_DELAYS = (0.5, 1.0, 2.0)
WINDOWS_TASK = 'VisualReferenceHub'


def windows_directory(home=None):
    return Path(os.environ.get('LOCALAPPDATA') or (home or Path.home()) / 'AppData/Local') / WINDOWS_TASK / 'service'


def service_paths(home: Path | None = None) -> tuple[Path, Path]:
    home = home or Path.home()
    if sys.platform == 'win32':
        directory = windows_directory(home)
        return directory / 'service-task.xml', directory / 'logs'
    return home / "Library/LaunchAgents" / f"{LABEL}.plist", home / "Library/Logs/VisualReferenceHub"


def launch_environment(data: Path, config: Path, art_collector_data: Path | None = None) -> dict[str, str]:
    # LaunchAgents do not inherit the interactive shell's PATH. Pass paths,
    # never credentials or the complete parent environment.
    path_entries = [str(Path(sys.executable).parent), str(Path.home() / ".local/bin"),
                    "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    codex = shutil.which("codex")
    if codex:
        path_entries.insert(1, str(Path(codex).parent))
    environment = {"PATH": os.pathsep.join(dict.fromkeys(path_entries)),
            "REFERENCE_HUB_DATA": str(data), "REFERENCE_HUB_CONFIG": str(config),
            "HUABAN_BROWSER_CDP_PORT": "9335",
            "HUABAN_BROWSER_CONFIG_DIR": str(Path.home() / ".config" / "reference-hub"),
            "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    art_collector_data = art_collector_data or os.getenv('ART_COLLECTOR_DATA_DIR')
    if art_collector_data:
        environment['ART_COLLECTOR_DATA_DIR'] = str(art_collector_data)
    return environment


def build_plist(data: Path, config: Path, logs: Path, art_collector_data: Path | None = None) -> dict:
    return {
        "Label": LABEL,
        "ProgramArguments": [sys.executable, str(ROOT / "app.py"), "--port", str(PORT)],
        "WorkingDirectory": str(ROOT),
        "EnvironmentVariables": launch_environment(data, config, art_collector_data),
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 15,
        "ProcessType": "Background",
        "ExitTimeOut": 30,
        "StandardOutPath": str(logs / "stdout.log"),
        "StandardErrorPath": str(logs / "stderr.log"),
    }


def launchctl(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(["/bin/launchctl", *args], capture_output=True, text=True, timeout=15)
    if check and result.returncode:
        raise RuntimeError(f"launchctl {args[0]} 失败：{result.stderr.strip()[:400] or result.returncode}")
    return result


def domain() -> str:
    return f"gui/{os.getuid()}"


def bootstrap(plist: Path, *, check: bool = True) -> subprocess.CompletedProcess:
    # bootout can return before launchd finishes removing the previous job.
    # Retry its transient EIO response, but do not hide other launchctl errors.
    target = domain()
    for attempt in range(len(BOOTSTRAP_RETRY_DELAYS) + 1):
        result = launchctl("bootstrap", target, str(plist), check=False)
        if result.returncode == 0:
            return result
        error = result.stderr.lower()
        transient = (result.returncode == 5 and "bootstrap failed: 5:" in error
                     and "input/output error" in error)
        if not transient or attempt == len(BOOTSTRAP_RETRY_DELAYS):
            break
        time.sleep(BOOTSTRAP_RETRY_DELAYS[attempt])
    if check:
        raise RuntimeError(f"launchctl bootstrap 失败：{result.stderr.strip()[:400] or result.returncode}")
    return result


def loaded() -> bool:
    if sys.platform == 'win32':
        return windows_running()
    return launchctl("print", f"{domain()}/{LABEL}", check=False).returncode == 0


def safe_cmd(value):
    value = str(value)
    if not value or any(c in value for c in '%!\r\n\x00"&|<>^'):
        raise ValueError('Unsupported metacharacters in Windows launcher path')
    return value


def windows_command(action, xml=None):
    flags = {'install': ['/Create', '/TN', WINDOWS_TASK, '/XML', str(xml), '/F'],
             'status': ['/Query', '/TN', WINDOWS_TASK], 'start': ['/Run', '/TN', WINDOWS_TASK],
             'stop': ['/End', '/TN', WINDOWS_TASK], 'uninstall': ['/Delete', '/TN', WINDOWS_TASK, '/F']}
    return ['schtasks', *flags[action]]


def windows_task(action, xml=None, check=True):
    result = subprocess.run(windows_command(action, xml), capture_output=True, text=True, timeout=15,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000))
    if check and result.returncode:
        # Never forward subprocess output: it may contain environment or paths with secrets.
        raise RuntimeError(f'Task Scheduler {action} failed ({result.returncode})')
    return result


def windows_artifacts(data, config, art_collector_data=None):
    directory = windows_directory()
    python = Path(sys.executable)
    pythonw = python.with_name('pythonw.exe')
    executable = str(pythonw if pythonw.is_file() else python)
    env = {'PYTHONUTF8': '1', 'PYTHONUNBUFFERED': '1', 'PYTHONDONTWRITEBYTECODE': '1',
           'REFERENCE_HUB_DATA': str(data), 'REFERENCE_HUB_CONFIG': str(config),
           'ART_COLLECTOR_DATA_DIR': str(art_collector_data or os.getenv('ART_COLLECTOR_DATA_DIR') or data / 'art_collector'),
           'HUABAN_BROWSER_CDP_PORT': '9335',
           'HUABAN_BROWSER_CONFIG_DIR': str(Path.home() / '.config/reference-hub')}
    lines = ['@echo off', 'setlocal DisableDelayedExpansion', 'chcp 65001 >nul',
             'cd /d "' + safe_cmd(ROOT) + '"']
    lines += ['set "' + key + '=' + safe_cmd(value) + '"' for key, value in env.items()]
    args = [executable, str(ROOT / 'local_service.py'), '_serve']
    lines += [subprocess.list2cmdline([safe_cmd(arg) for arg in args])]
    cmd = '\r\n'.join(lines) + '\r\n'
    command = 'cmd.exe /d /s /c ""' + safe_cmd(directory / 'run-hub.cmd') + '""'
    vbs = 'Set shell = CreateObject("WScript.Shell")\r\nshell.Run "' + command.replace('"', '""') + '", 0, False\r\n'
    ns = 'http://schemas.microsoft.com/windows/2004/02/mit/task'
    ET.register_namespace('', ns)
    def add(parent, tag, text=None, **attrs):
        node = ET.SubElement(parent, '{' + ns + '}' + tag, attrs)
        node.text = text
        return node
    task = ET.Element('{' + ns + '}Task', version='1.2')
    trigger = add(add(task, 'Triggers'), 'LogonTrigger')
    add(trigger, 'Enabled', 'true')
    principal = add(add(task, 'Principals'), 'Principal', id='Author')
    add(principal, 'LogonType', 'InteractiveToken')
    add(principal, 'RunLevel', 'LeastPrivilege')
    settings = add(task, 'Settings')
    for key, value in {'MultipleInstancesPolicy': 'IgnoreNew', 'DisallowStartIfOnBatteries': 'false',
                       'StopIfGoingOnBatteries': 'false', 'ExecutionTimeLimit': 'PT0S', 'StartWhenAvailable': 'true'}.items():
        add(settings, key, value)
    action = add(add(task, 'Actions', Context='Author'), 'Exec')
    add(action, 'Command', 'wscript.exe')
    add(action, 'Arguments', '//B //Nologo "' + safe_cmd(directory / 'run-hub.vbs') + '"')
    add(action, 'WorkingDirectory', str(ROOT))
    xml = '<?xml version="1.0" encoding="UTF-16"?>\n' + ET.tostring(task, encoding='unicode')
    return {'run-hub.cmd': cmd, 'run-hub.vbs': vbs, 'service-task.xml': xml}


def windows_running():
    from process_utils import process_exists
    path = windows_directory() / 'worker.json'
    if path.is_symlink() or not path.is_file():
        return False
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        return value.get('root') == str(ROOT) and process_exists(value.get('pid'))
    except (OSError, ValueError, AttributeError):
        return False


def windows_serve():
    """Own the child process handle, so stop never terminates a reused PID."""
    from art_collector.storage import FileLock, atomic_json
    directory = windows_directory()
    state, stop = directory / 'worker.json', directory / 'stop.request'
    directory.mkdir(parents=True, exist_ok=True)
    with FileLock(directory / 'worker.lock'):
        stop.unlink(missing_ok=True)
        if not port_available():
            raise RuntimeError('8766 端口已被占用')
        logs = directory / 'logs'
        logs.mkdir(exist_ok=True)
        with (logs / 'stdout.log').open('ab') as out, (logs / 'stderr.log').open('ab') as err:
            try:
                atomic_json(state, {'pid': os.getpid(), 'root': str(ROOT)})
                while not stop.exists():
                    if not port_available():
                        raise RuntimeError('8766 端口已被占用')
                    child = subprocess.Popen([sys.executable, str(ROOT / 'app.py'), '--port', str(PORT)],
                                             cwd=ROOT, stdout=out, stderr=err,
                                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000))
                    try:
                        while child.poll() is None and not stop.exists():
                            time.sleep(.2)
                    finally:
                        if child.poll() is None:
                            child.terminate()
                            try:
                                child.wait(timeout=15)
                            except subprocess.TimeoutExpired:
                                child.kill()
                                child.wait()
                    # Match launchd KeepAlive without opening more consoles.
                    for _ in range(75):
                        if stop.exists():
                            break
                        time.sleep(.2)
            finally:
                state.unlink(missing_ok=True)
                stop.unlink(missing_ok=True)


def windows_stop():
    if windows_running():
        require_idle()
        (windows_directory() / 'stop.request').touch()
        deadline = time.monotonic() + 20
        while windows_running() and time.monotonic() < deadline:
            time.sleep(.2)
        if windows_running():
            raise RuntimeError('后台服务未能停止，请检查日志')
    windows_task('stop', check=False)


def install_windows(data, config, art_collector_data=None):
    artifacts = windows_artifacts(data, config, art_collector_data)
    directory = windows_directory()
    running = windows_running()
    if running:
        require_idle()
    elif not port_available():
        raise RuntimeError('8766 端口已被占用；请先停止原前台工作台')
    directory.mkdir(parents=True, exist_ok=True)
    previous = {}
    for name in artifacts:
        path = directory / name
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError('服务配置必须是普通文件')
        previous[name] = path.read_bytes() if path.exists() else None
    if running:
        windows_stop()
    from art_collector.storage import atomic_text
    try:
        for name, content in artifacts.items():
            # WScript reads Unicode scripts as UTF-16 with a BOM, not UTF-8.
            atomic_text(directory / name, content, encoding='utf-16' if name.endswith(('.vbs', '.xml')) else 'utf-8')
        windows_task('install', directory / 'service-task.xml')
        windows_task('start')
        health = wait_ready()
    except Exception:
        windows_stop()
        for name, content in previous.items():
            if content is None:
                (directory / name).unlink(missing_ok=True)
            else:
                (directory / name).write_bytes(content)
        if previous['service-task.xml'] is not None:
            windows_task('install', directory / 'service-task.xml')
            if running:
                windows_task('start')
        else:
            windows_task('uninstall', check=False)
        raise
    return {'installed': True, 'loaded': True, 'url': BASE_URL, 'version': health.get('version'),
            'task': WINDOWS_TASK, 'data': str(data), 'config': str(config), 'logs': str(directory / 'logs')}


def service_health() -> dict | None:
    try:
        with httpx.Client(timeout=12, trust_env=False, follow_redirects=False) as client:
            response = client.get(BASE_URL + "/api/status")
            response.raise_for_status()
            value = response.json()
            if value.get("app") == "visual-reference-hub":
                return value
    except (httpx.HTTPError, ValueError):
        pass
    return None


def require_idle() -> None:
    try:
        with httpx.Client(timeout=5, trust_env=False, follow_redirects=False) as client:
            response = client.get(BASE_URL + "/api/jobs")
            response.raise_for_status()
            jobs = response.json()
            if not isinstance(jobs, list):
                raise RuntimeError("无法核对运行中任务，已停止更改服务")
            active = [job for job in jobs if job.get("status") in ACTIVE]
            if active:
                raise RuntimeError(f"仍有 {len(active)} 个运行中任务，请等待完成后再重启或停止服务")
    except httpx.ConnectError:
        return  # No listener to interrupt.
    except (httpx.HTTPError, ValueError) as exc:
        raise RuntimeError("无法核对运行中任务，已停止更改服务") from exc


def port_available() -> bool:
    try:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", PORT))
        return True
    except OSError:
        return False


def wait_ready(seconds: float = 25) -> dict:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = service_health()
        if value:
            return value
        time.sleep(0.4)
    _, logs = service_paths()
    raise RuntimeError(f"服务尚未就绪，请查看 {logs / 'stderr.log'}")


def install(data: Path, config: Path, art_collector_data: Path | None = None) -> dict:
    if not data.is_dir():
        raise ValueError("数据目录不存在；请先创建目录，或指定已有 data 目录")
    if config.exists() and not config.is_file():
        raise ValueError("模型配置路径必须指向文件")
    if not (ROOT / "app.py").is_file():
        raise ValueError("请从完整工作台项目中安装服务")
    if sys.platform == 'win32':
        return install_windows(data, config, art_collector_data)
    plist, logs = service_paths()
    running = loaded()
    if running:
        require_idle()
    elif not port_available():
        raise RuntimeError("8766 端口已被占用；请先停止原前台工作台，再安装常驻服务")
    previous = plist.read_bytes() if plist.exists() else None
    plist.parent.mkdir(parents=True, exist_ok=True)
    logs.mkdir(parents=True, exist_ok=True)
    logs.chmod(0o700)
    for name in ("stdout.log", "stderr.log"):
        log = logs / name
        log.touch(mode=0o600, exist_ok=True)
        log.chmod(0o600)
    if running:
        launchctl("bootout", f"{domain()}/{LABEL}")
    try:
        plist.write_bytes(plistlib.dumps(build_plist(data, config, logs, art_collector_data)))
        plist.chmod(0o600)
        bootstrap(plist)
        health = wait_ready()
    except Exception as exc:
        launchctl("bootout", f"{domain()}/{LABEL}", check=False)
        if previous is not None:
            plist.write_bytes(previous)
            if running:
                restored = bootstrap(plist, check=False)
                if restored.returncode:
                    reason = restored.stderr.strip()[:400] or restored.returncode
                    raise RuntimeError(f"{exc}；原配置已恢复，但原服务未能重新启动：{reason}") from exc
        else:
            plist.unlink(missing_ok=True)
        raise
    return {"installed": True, "loaded": True, "url": BASE_URL, "version": health.get("version"),
            "plist": str(plist), "data": str(data), "config": str(config), "logs": str(logs)}


def main() -> int:
    parser = argparse.ArgumentParser(description="参考图工作台：本机登录后自动启动与常驻管理")
    parser.add_argument("action", choices=["install", "status", "start", "restart", "stop", "uninstall"] + (['_serve'] if sys.platform == 'win32' else []))
    parser.add_argument("--data", default=os.getenv("REFERENCE_HUB_DATA", str(ROOT / "data")))
    parser.add_argument("--config", default=os.getenv("REFERENCE_HUB_CONFIG", str(ROOT / "config/ai.json")))
    parser.add_argument('--art-collector-data', default=os.getenv('ART_COLLECTOR_DATA_DIR'))
    args = parser.parse_args()
    if sys.platform not in {'darwin', 'win32'}:
        parser.error("此服务管理器用于 macOS / Windows；其他系统可直接运行 app.py")
    plist, logs = service_paths()
    try:
        if sys.platform == 'win32' and args.action == '_serve':
            windows_serve()
            return 0
        if args.action == "install":
            value = install(Path(args.data).expanduser().resolve(), Path(args.config).expanduser().resolve(),
                            Path(args.art_collector_data).expanduser().resolve() if args.art_collector_data else None)
        elif args.action == "status":
            health = service_health()
            value = {"installed": windows_task('status', check=False).returncode == 0 if sys.platform == 'win32' else plist.exists(), "loaded": loaded(), "reachable": health is not None,
                     "url": BASE_URL, "version": (health or {}).get("version"), "logs": str(logs)}
        elif args.action in {"start", "restart"}:
            if not plist.exists():
                raise RuntimeError("服务尚未安装，请先执行 install")
            if sys.platform == 'win32':
                if args.action == 'restart':
                    windows_stop()
                if not windows_running():
                    if not port_available():
                        raise RuntimeError('8766 端口已被其他进程占用')
                    windows_task('start')
                health = wait_ready()
                print(json.dumps({'loaded': True, 'url': BASE_URL, 'version': health.get('version')}, ensure_ascii=False))
                return 0
            if loaded():
                if args.action == "restart":
                    require_idle()
                    launchctl("kickstart", "-k", f"{domain()}/{LABEL}")
            else:
                if not port_available():
                    raise RuntimeError("8766 端口已被其他进程占用")
                bootstrap(plist)
            health = wait_ready()
            value = {"loaded": True, "url": BASE_URL, "version": health.get("version")}
        else:
            if sys.platform == 'win32':
                windows_stop()
                if args.action == 'uninstall':
                    windows_task('uninstall')
                    for name in ('service-task.xml', 'run-hub.cmd', 'run-hub.vbs'):
                        (windows_directory() / name).unlink(missing_ok=True)
                print(json.dumps({'installed': plist.exists(), 'loaded': False, 'data_retained': True}))
                return 0
            if loaded():
                require_idle()
                launchctl("bootout", f"{domain()}/{LABEL}")
            if args.action == "uninstall":
                plist.unlink(missing_ok=True)
            value = {"installed": plist.exists(), "loaded": False, "data_retained": True}
        print(json.dumps(value, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
