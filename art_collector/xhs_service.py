"""Optional app-owned XHS binary installer and process manager.

No shell commands, OS service registration, or browser credential stores. All
archives are untrusted: only bounded regular files/directories are extracted.
A PID file is informational, never authority to terminate a process after restart.
"""
from __future__ import annotations

from contextlib import contextmanager
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from urllib.parse import urljoin, urlsplit
import zipfile

import httpx

from . import platform_auth
from .config import now

RELEASE_API = 'https://api.github.com/repos/xpzouying/xiaohongshu-mcp/releases/latest'
MAX_ARCHIVE_BYTES = 256 * 1024 * 1024
MAX_EXTRACT_BYTES = 512 * 1024 * 1024
MAX_MEMBERS = 2048
DEFAULT_MIRRORS = ('https://ghfast.top/', 'https://gh-proxy.com/')
_LOCK = threading.RLock()
_STATES = {}
_PROCESSES = {}
_THREADS = {}


def _root(config):
    base = Path(config.data_dir).resolve()
    root = base / 'services' / 'xiaohongshu'
    # A pre-existing link must not redirect writes outside the app data directory.
    if not root.resolve().is_relative_to(base):
        raise ValueError('小红书服务目录必须位于应用数据目录')
    root.mkdir(parents=True, exist_ok=True)
    if sys.platform != 'win32':
        root.chmod(0o700)
    return root


def _state(root):
    return _STATES.setdefault(str(root), dict(install_state='idle', progress_pct=0,
        bytes_downloaded=0, bytes_total=None, stage_detail='尚未安装小红书服务', error=None))


def _update(root, **values):
    with _LOCK:
        _state(root).update(values)


def _binary(root):
    binary = root / ('xiaohongshu-mcp.exe' if sys.platform == 'win32' else 'xiaohongshu-mcp')
    return binary if binary.is_file() and not binary.is_symlink() else None


def get_status(config):
    root = _root(config)
    # Progress polling must never wait for the live login probe during installation.
    with _LOCK:
        installing = _state(root)['install_state'] in {'downloading', 'installing'}
    remote = {} if installing else platform_auth._xiaohongshu_status()
    with _LOCK:
        binary = _binary(root)
        process = _PROCESSES.get(str(root))
        running = process is not None and process.poll() is None
        state = dict(_state(root))
        if binary and state['install_state'] == 'idle':
            state.update(install_state='ready', progress_pct=100, stage_detail='已安装，尚未启动')
        if state['install_state'] == 'starting' and remote.get('online') is True and running:
            _state(root).update(install_state='ready', stage_detail='本机服务已启动；会话过期或验证时需重新扫码')
            state = dict(_state(root))
        return dict(installed=bool(binary), binary_path=str(binary) if binary else None,
            running=running, online=remote.get('online') is True, logged_in=remote.get('logged_in') is True,
            autostart_enabled=False, **state, checked_at=now())


def _target():
    native = {'win32': 'windows', 'darwin': 'darwin'}.get(sys.platform)
    arch = {'x86_64': 'amd64', 'amd64': 'amd64', 'aarch64': 'arm64', 'arm64': 'arm64'}.get(platform.machine().lower())
    if native is None or arch is None:
        raise ValueError('小红书安装器仅支持 Windows/macOS 的 amd64/arm64')
    return native, arch


def _mirrors(mirrors=None):
    values = mirrors if mirrors is not None else os.environ.get('REFERENCE_HUB_MIRRORS', ','.join(DEFAULT_MIRRORS)).split(',')
    result = ['']
    for value in values:
        value = value.strip()
        if not value or value.lower() == 'direct':
            continue
        parsed = urlsplit(value)
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment or parsed.path not in ('', '/')):
            raise ValueError('镜像必须是无账户信息的 HTTPS 域名')
        result.append(value.rstrip('/') + '/')
    return list(dict.fromkeys(result))


def _asset(release, native, arch):
    for item in release.get('assets', []):
        name = item.get('name', '')
        url = item.get('browser_download_url', '')
        if (re.fullmatch(r'xiaohongshu-mcp-' + native + '-' + arch + r'\.(?:zip|tar\.gz|tgz)', name)
                and url.startswith('https://github.com/xpzouying/xiaohongshu-mcp/releases/download/')
                and url.endswith('/' + name)):
            return item
    raise ValueError('此系统没有匹配的小红书发布包')


def _safe_member(destination, name):
    if '\\' in name or '\x00' in name or ':' in name:
        raise ValueError('不安全的归档路径')
    path = PurePosixPath(name)
    if path.is_absolute() or '..' in path.parts:
        raise ValueError('不安全的归档路径')
    target = destination.joinpath(*path.parts)
    if not target.resolve().is_relative_to(destination.resolve()):
        raise ValueError('归档路径越界')
    return target


def _extract_archive(archive, destination):
    """Validate the entire member table before writing; never extract links/devices."""
    destination = Path(destination)
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as bundle:
            entries = bundle.infolist()
            if len(entries) > MAX_MEMBERS or sum(e.file_size for e in entries) > MAX_EXTRACT_BYTES:
                raise ValueError('归档解压大小超过上限')
            targets = []
            for entry in entries:
                target = _safe_member(destination, entry.filename)
                mode = entry.external_attr >> 16
                if stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR) or entry.flag_bits & 1:
                    raise ValueError('归档包含链接或特殊文件')
                targets.append((entry, target))
            for entry, target in targets:
                if entry.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with bundle.open(entry) as source, target.open('xb') as output:
                        shutil.copyfileobj(source, output, 65536)
    else:
        with tarfile.open(archive, 'r:*') as bundle:
            entries = []
            size = 0
            for entry in bundle:
                size += entry.size
                if len(entries) >= MAX_MEMBERS or size > MAX_EXTRACT_BYTES:
                    raise ValueError('归档解压大小超过上限')
                if not entry.isfile() and not entry.isdir():
                    raise ValueError('归档包含链接或特殊文件')
                entries.append((entry, _safe_member(destination, entry.name)))
            for entry, target in entries:
                if entry.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with bundle.extractfile(entry) as source, target.open('xb') as output:
                        shutil.copyfileobj(source, output, 65536)


def _validate_download_url(url):
    """Validate the initial URL and each redirect before making its request."""
    parsed = urlsplit(url)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or any(char.isspace() for char in url)
            or '%' in parsed.hostname):
        raise ValueError('下载地址必须是公开 HTTPS 地址')
    port = parsed.port or 443
    try:
        addresses = [ipaddress.ip_address(parsed.hostname)]
    except ValueError:
        try:
            addresses = [ipaddress.ip_address(answer[4][0])
                         for answer in socket.getaddrinfo(parsed.hostname, port, type=socket.SOCK_STREAM)]
        except (OSError, ValueError):
            raise ValueError('无法确认下载地址为公开网络地址') from None
    if not addresses or any(not address.is_global or address.is_multicast or address.is_reserved
                            or getattr(address, 'ipv4_mapped', None) is not None for address in addresses):
        raise ValueError('禁止访问非公开下载地址')


@contextmanager
def _download_stream(http, url):
    # Override even an injected client's redirect setting: never connect before validation.
    for hop in range(6):
        _validate_download_url(url)
        with http.stream('GET', url, follow_redirects=False) as response:
            if response.status_code not in {301, 302, 303, 307, 308}:
                yield response
                return
            location = response.headers.get('location')
            if not location or hop == 5:
                raise ValueError('下载重定向缺失地址或超过五次上限')
            url = urljoin(str(response.url), location)
    raise ValueError('下载重定向超过上限')


def _release(http, prefixes):
    for prefix in prefixes:
        try:
            with _download_stream(http, prefix + RELEASE_API) as response:
                response.raise_for_status()
                body = bytearray()
                for chunk in response.iter_bytes(65536):
                    body.extend(chunk)
                    if len(body) > 2 * 1024 * 1024:
                        raise ValueError('发布信息超过大小限制')
            result = json.loads(body)
            if not isinstance(result, dict):
                raise ValueError('发布信息格式错误')
            return result
        except (httpx.HTTPError, ValueError):
            continue
    raise ValueError('无法获取 GitHub 发布信息，请检查网络或镜像')


def _install(root, mirrors, http_client):
    own = http_client is None
    http = http_client or httpx.Client(timeout=httpx.Timeout(60, connect=8), follow_redirects=False, trust_env=False)
    try:
        native, arch = _target()
        prefixes = _mirrors(mirrors)
        item = _asset(_release(http, prefixes), native, arch)
        with tempfile.TemporaryDirectory(prefix='install-', dir=root) as temporary:
            work = Path(temporary)
            archive = work / item['name']
            downloaded = False
            for index, prefix in enumerate(prefixes):
                _update(root, bytes_downloaded=0, bytes_total=None, progress_pct=0,
                        stage_detail=f'下载小红书服务（线路 {index + 1}/{len(prefixes)}）')
                try:
                    with _download_stream(http, prefix + item['browser_download_url']) as response:
                        response.raise_for_status()
                        total = int(response.headers.get('content-length', '0')) or None
                        if total and total > MAX_ARCHIVE_BYTES:
                            raise ValueError('下载大小超过上限')
                        received = 0
                        with archive.open('wb') as output:
                            for chunk in response.iter_bytes(65536):
                                received += len(chunk)
                                if received > MAX_ARCHIVE_BYTES:
                                    raise ValueError('下载大小超过上限')
                                output.write(chunk)
                                _update(root, bytes_downloaded=received, bytes_total=total,
                                    progress_pct=min(90, int(received * 90 / total)) if total else 0)
                        if total is not None and received != total:
                            raise ValueError('下载内容不完整')
                    # GitHub optionally publishes a digest; verify whenever present.
                    digest = item.get('digest')
                    if digest:
                        import hashlib
                        actual = 'sha256:' + hashlib.sha256(archive.read_bytes()).hexdigest()
                        if digest != actual:
                            raise ValueError('发布包 SHA-256 校验失败')
                    downloaded = True
                    break
                except (httpx.HTTPError, ValueError):
                    continue
            if not downloaded:
                raise ValueError('所有下载线路均失败，请检查网络或镜像')
            _update(root, install_state='installing', progress_pct=92, stage_detail='安全解压并安装小红书服务')
            unpacked = work / 'unpacked'
            unpacked.mkdir()
            _extract_archive(archive, unpacked)
            expected = 'xiaohongshu-mcp' + ('.exe' if native == 'windows' else '')
            allowed = {expected, f'xiaohongshu-mcp-{native}-{arch}' + ('.exe' if native == 'windows' else '')}
            binaries = [p for p in unpacked.rglob('*') if p.is_file() and p.name in allowed]
            if len(binaries) != 1:
                raise ValueError('发布包中未找到唯一的小红书服务程序')
            binaries[0].chmod(0o700)
            with _LOCK:
                os.replace(binaries[0], root / expected)
            _update(root, install_state='ready', progress_pct=100, stage_detail='已安装，可启动服务', error=None)
    except Exception:
        # Neither remote errors nor log text may disclose credentials or URLs.
        _update(root, install_state='failed', stage_detail='安装失败，请检查网络、平台支持和目录权限',
                error='小红书安装未完成；归档或网络校验失败')
    finally:
        if own:
            http.close()


def start_install(config, *, mirrors=None, http_client=None):
    root = _root(config)
    with _LOCK:
        thread = _THREADS.get(str(root))
        process = _PROCESSES.get(str(root))
        if not (thread and thread.is_alive()) and not (process and process.poll() is None):
            _update(root, install_state='downloading', progress_pct=0, bytes_downloaded=0,
                bytes_total=None, stage_detail='获取小红书最新发布信息', error=None)
            thread = threading.Thread(target=_install, args=(root, mirrors, http_client), daemon=True, name='xhs-install')
            _THREADS[str(root)] = thread
            thread.start()
    return get_status(config)


def _monitor(root, process, offset):
    """Read bounded log increments and expose fixed messages, never raw log lines."""
    deadline = time.monotonic() + 600
    with (root / 'xhs.log').open('rb') as log:
        log.seek(offset)
        while process.poll() is None and time.monotonic() < deadline:
            data = log.read(65536).decode('utf-8', errors='replace').lower()
            if any(word in data for word in ('download', 'chromium', 'browser', '下载')):
                percent = re.findall(r'\b(\d{1,3})%', data)
                detail = '正在准备或下载浏览器（首次约 181 MB），请稍候'
                if percent:
                    detail += f'：{min(100, int(percent[-1]))}%'
                _update(root, stage_detail=detail)
            time.sleep(0.25)
    if process.poll() is not None:
        with _LOCK:
            if _PROCESSES.get(str(root)) is process:
                _update(root, install_state='failed', stage_detail='服务进程已退出，请检查本机 xhs.log', error='服务启动或运行失败')


def start_service(config):
    root = _root(config)
    with _LOCK:
        process = _PROCESSES.get(str(root))
        if process and process.poll() is None:
            return get_status(config)
        if _state(root)['install_state'] in {'downloading', 'installing'}:
            raise ValueError('请先等待安装完成')
        binary = _binary(root)
        if not binary:
            raise ValueError('请先安装小红书服务')
        if platform_auth.validate_xhs_origin() != 'http://127.0.0.1:18060':
            raise ValueError('托管服务仅支持 127.0.0.1:18060')
        if platform_auth._xiaohongshu_status().get('online') is True:
            # External services are usable but are never adopted or terminated.
            _update(root, stage_detail='端口上已有服务；该进程不由本工作台管理')
            return get_status(config)
        environment = dict(os.environ)
        environment.update(HOME=str(root), USERPROFILE=str(root), LOCALAPPDATA=str(root / 'local'),
            XDG_CACHE_HOME=str(root / 'cache'), COOKIES_PATH=str(root / 'cookies.json'))
        _update(root, install_state='starting', stage_detail='启动本机服务；首次可能需要下载约 181 MB 浏览器', error=None)
        try:
            with (root / 'xhs.log').open('ab') as log:
                offset = log.tell()
                options = {'creationflags': getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)} if sys.platform == 'win32' else {'start_new_session': True}
                process = subprocess.Popen([str(binary), '-port', '127.0.0.1:18060'], cwd=root,
                    env=environment, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, **options)
            _PROCESSES[str(root)] = process
            (root / 'xhs.pid').write_text(str(process.pid), encoding='ascii')
            threading.Thread(target=_monitor, args=(root, process, offset), daemon=True, name='xhs-startup').start()
        except (OSError, subprocess.SubprocessError):
            _update(root, install_state='failed', stage_detail='启动失败，请检查服务程序和目录权限', error='无法启动小红书服务')
    return get_status(config)


def stop_service(config):
    root = _root(config)
    with _LOCK:
        if _state(root)['install_state'] in {'downloading', 'installing'}:
            raise ValueError('安装尚未完成，请等待后再停止服务')
        process = _PROCESSES.get(str(root))
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
        _PROCESSES.pop(str(root), None)
        (root / 'xhs.pid').unlink(missing_ok=True)
        _update(root, install_state='ready' if _binary(root) else 'idle', stage_detail='本工作台管理的服务已停止', error=None)
    return get_status(config)
