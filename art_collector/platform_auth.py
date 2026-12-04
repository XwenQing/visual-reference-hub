"""User-initiated login in an app-owned Chrome profile; public results contain no credentials.

No OS/browser cookie databases are opened. CDP is accepted only after Chrome
confirms its exact --user-data-dir, even when the configured port is occupied.
"""
from __future__ import annotations

import base64
import hashlib
from http.cookiejar import Cookie, MozillaCookieJar
import json
import os
import ntpath
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit

import httpx

from .config import now
from .storage import atomic_json

MAX_COOKIE_FILE_BYTES = 2_000_000
_MAX_XHS_STATUS_BYTES = 512 * 1024
_ALLOWED_QR_MIME = {'image/png', 'image/jpeg', 'image/webp', 'image/gif'}
_SAFE_QR_DATA_URL_RE = re.compile(r'^data:image/(?:png|jpeg|webp|gif);base64,[A-Za-z0-9+/=]+$', re.I)

CHROME = Path('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
_DEFAULT_CHROME = CHROME


def _regular_file(path):
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except (OSError, ValueError):
        return False


def find_chrome_executable(platform=None, env=None) -> Path | None:
    platform = platform or sys.platform
    env = os.environ if env is None else env
    candidates = [env.get('REFERENCE_HUB_CHROME_PATH')]
    if platform == 'darwin':
        candidates += [str(_DEFAULT_CHROME), '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge']
    elif platform == 'win32':
        candidates += [str(Path(env[key]) / 'Google/Chrome/Application/chrome.exe')
                       for key in ('ProgramFiles', 'ProgramFiles(x86)', 'LOCALAPPDATA') if env.get(key)]
        candidates += [shutil.which('chrome')]
        candidates += [str(Path(env[key]) / 'Microsoft/Edge/Application/msedge.exe')
                       for key in ('ProgramFiles(x86)', 'ProgramFiles') if env.get(key)]
        candidates += [shutil.which('msedge')]
    else:
        candidates += [shutil.which(name) for name in ('google-chrome', 'chromium', 'chromium-browser', 'microsoft-edge')]
    return next((Path(p) for p in candidates if p and _regular_file(Path(p))), None)


def _chrome_executable():
    # Keep the historical monkeypatch seam, including explicit unavailability.
    if CHROME != _DEFAULT_CHROME:
        return Path(CHROME) if CHROME and Path(CHROME).is_file() else None
    return find_chrome_executable()


def _chmod(path, mode):
    if sys.platform != 'win32':
        os.chmod(path, mode)
PLATFORMS = ('pixiv', 'weibo')
LOGIN_URLS = {'pixiv': 'https://accounts.pixiv.net/login',
              'weibo': 'https://passport.weibo.com/sso/signin?entry=miniblog&source=miniblog'}
DETAILS = {
    'weibo': '请用手机微博 App 扫一扫上方二维码；已保存，会话过期或平台验证时需重新登录',
    'pixiv': '已在专用浏览器窗口打开 Pixiv 登录页；已保存，会话过期或平台验证时需重新登录',
}
_lock = threading.RLock()
_active = {}
_status_cache_lock = threading.RLock()
_status_cache = {}
_status_inflight = set()
_STATUS_TTL_SECONDS = 60.0
_STATUS_FAILURE_TTL_SECONDS = 15.0
_snapshot_cache = {}
_snapshot_inflight = set()


def get_xhs_status(refresh=False, client=None):
    """Canonical, cached status probe shared by every status surface."""
    origin = "invalid"
    try:
        origin = validate_xhs_origin()
    except ValueError:
        pass
    token_hash = hashlib.sha256(os.environ.get('REFERENCE_HUB_XHS_TOKEN', '').encode()).hexdigest()[:12]
    key = (origin, token_hash)
    current = time.monotonic()
    # Preserve the historical test seam: replacing httpx.Client represents a
    # deterministic probe transport and must not be masked by a live TTL entry.
    mocked_transport = getattr(httpx.Client, '__module__', 'httpx') != 'httpx'
    if client is None and not mocked_transport:
        with _status_cache_lock:
            cached = _status_cache.get(key)
            ttl = _STATUS_TTL_SECONDS if cached and cached[1].get('online') else _STATUS_FAILURE_TTL_SECONDS
            if not refresh and cached and current - cached[0] <= ttl:
                return dict(cached[1])
            if key in _status_inflight:
                return {'online': False, 'connected': False, 'login_verified': False,
                        'logged_in': False, 'state': 'checking', 'unified_state': 'checking',
                        'detail': '正在检查小红书连接状态', 'checked_at': now()}
            _status_inflight.add(key)
    try:
        result = _xiaohongshu_status(client=client)
        if client is None and not mocked_transport:
            with _status_cache_lock:
                _status_cache[key] = (time.monotonic(), dict(result))
        return result
    finally:
        if client is None and not mocked_transport:
            with _status_cache_lock:
                _status_inflight.discard(key)


def data_directory():
    """Match the workbench/router precedence without constructing an Application."""
    root = Path(__file__).resolve().parents[1]
    return Path(os.environ.get('ART_COLLECTOR_DATA_DIR') or
                Path(os.environ.get('REFERENCE_HUB_DATA') or root / 'data') / 'art_collector').expanduser()


def _platform(platform):
    if platform not in PLATFORMS:
        raise ValueError('不支持的登录平台')
    return platform


def _metadata(config):
    try:
        value = json.loads((config.data_dir / 'auth/sessions.json').read_text(encoding='utf-8'))
        return {p: v for p, v in value.items() if p in PLATFORMS and isinstance(v, dict)} if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_status(config, platform, state, user_label=''):
    with _lock:
        auth_dir = config.data_dir / 'auth'
        auth_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        _chmod(auth_dir, 0o700)
        values = _metadata(config)
        values[platform] = {'logged_in': state == 'logged_in', 'state': state,
                            'user_label': str(user_label)[:120], 'updated_at': now()}
        atomic_json(auth_dir / 'sessions.json', values, mode=None if sys.platform == 'win32' else 0o600)
        return values[platform]


def validate_regular_cookie_file(cookie_path, max_bytes=MAX_COOKIE_FILE_BYTES):
    """Reject symlinks, devices/FIFOs, null bytes, and oversized files before reading."""
    if not isinstance(cookie_path, (str, Path)) or isinstance(cookie_path, bool):
        raise ValueError('Cookies 文件路径无效')
    raw_text = str(cookie_path)
    if not raw_text.strip() or '\x00' in raw_text:
        raise ValueError('Cookies 文件路径无效')
    candidate = Path(raw_text).expanduser()
    try:
        st = candidate.lstat()
    except OSError:
        raise ValueError('Cookies 文件不存在或无法读取') from None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise ValueError('仅支持常规 Cookies 文件')
    if st.st_size > max_bytes:
        raise ValueError('Cookies 文件过大')
    resolved = candidate.resolve(strict=True)
    try:
        st_resolved = resolved.lstat()
    except OSError:
        raise ValueError('Cookies 文件不存在或无法读取') from None
    if stat.S_ISLNK(st_resolved.st_mode) or not stat.S_ISREG(st_resolved.st_mode) or st_resolved.st_size > max_bytes:
        raise ValueError('仅支持常规 Cookies 文件')
    return resolved


def _domain_allowed(platform, domain):
    host = domain.lstrip('.').lower()
    roots = {'pixiv': ('pixiv.net',), 'weibo': ('weibo.com', 'weibo.cn'),
             'pinterest': ('pinterest.com',)}[platform]
    return any(host == root or host.endswith('.' + root) for root in roots)


def load_cookie_jar(path, platform):
    """Read only an explicit export, retain scoped, unexpired cookies, normalize expiry=0."""
    source, jar = MozillaCookieJar(), MozillaCookieJar()
    try:
        resolved = validate_regular_cookie_file(path)
        source.load(str(resolved), ignore_discard=True, ignore_expires=True)
        for cookie in source:
            if cookie.expires == 0:
                cookie.expires, cookie.discard = None, True
            if cookie.value and not cookie.is_expired() and _domain_allowed(platform, cookie.domain):
                jar.set_cookie(cookie)
    except (OSError, ValueError):
        pass
    return jar


def _authenticated(jar, platform):
    name = {'pixiv': 'PHPSESSID', 'weibo': 'SUB'}.get(platform)
    return any(c.name == name and c.value and not c.is_expired() for c in jar) if name else bool(list(jar))


def cookie_file(config, platform):
    """Resolve an opted-in export; a deliberate logout disables environmental fallback."""
    if session_disabled(config, platform):
        return None
    supplied = os.environ.get(platform.upper() + '_COOKIES', '').strip()
    paths = [Path(supplied).expanduser()] if supplied else []
    paths.append(config.data_dir / 'auth' / (platform + '_cookies.txt'))
    return next((p for p in paths if p.is_file() and _authenticated(load_cookie_jar(p, platform), platform)), None)


def session_disabled(config, platform):
    return _metadata(config).get(platform, {}).get('state') == 'logged_out'


def _status(config, platform):
    meta = _metadata(config).get(platform, {})
    logged = cookie_file(config, platform) is not None
    legacy_state = 'logged_in' if logged else meta.get('state', 'logged_out')
    if not logged and legacy_state == 'logged_in':
        legacy_state = 'expired'
    if legacy_state not in {'logged_in', 'logged_out', 'expired', 'waiting_login', 'waiting_scan', 'scanned', 'qr_expired'}:
        legacy_state = 'logged_out'
    unified_state = 'logged_in' if logged else 'expired' if legacy_state in {'expired', 'qr_expired'} else 'needs_login'
    return {'online': logged, 'connected': logged, 'login_verified': logged, 'logged_in': logged,
            'state': legacy_state, 'unified_state': unified_state, 'checked_at': now(),
            'user_label': str(meta.get('user_label') or '')[:120] if logged else '',
            'detail': '已保存，会话过期或平台验证时需重新登录' if logged else DETAILS[platform] if legacy_state.startswith('waiting_') else '请登录或导入有效的 Cookies 文件',
            'updated_at': str(meta.get('updated_at') or '')}


def validate_xhs_origin():
    """Validate REFERENCE_HUB_XHS_URL as a strict localhost HTTP origin."""
    raw = os.environ.get('REFERENCE_HUB_XHS_URL', 'http://127.0.0.1:18060')
    parsed = urlsplit(raw)
    if (parsed.scheme != 'http' or parsed.hostname not in {'127.0.0.1', 'localhost', '::1'}
            or parsed.username is not None or parsed.password is not None
            or parsed.path not in {'', '/'} or parsed.query or parsed.fragment
            or not parsed.port or not 1024 <= parsed.port <= 65535):
        raise ValueError('小红书本地采集服务地址需为本机 HTTP 地址和端口')
    host = '[::1]' if parsed.hostname == '::1' else '127.0.0.1'
    return f'http://{host}:{parsed.port}'


def _xiaohongshu_status(client=None):
    """Canonical bounded non-browser probe of xiaohongshu-mcp."""
    def status(state, online, logged_in, detail):
        # Frozen four-key legacy shape; richer platform metadata is an adapter.
        return {'online': online, 'logged_in': logged_in, 'state': state, 'detail': detail}

    offline = status('offline', False, False, '小红书本地服务(18060)未启动')
    try:
        origin = validate_xhs_origin()
    except ValueError:
        return offline
    token = os.environ.get('REFERENCE_HUB_XHS_TOKEN', '').strip()
    headers = {'Authorization': 'Bearer ' + token} if token else {}
    own_client = client is None
    try:
        read_timeout = max(1.0, min(20.0, float(os.environ.get('REFERENCE_HUB_XHS_STATUS_TIMEOUT', '8'))))
    except (TypeError, ValueError):
        read_timeout = 8.0
    timeout = httpx.Timeout(connect=1.5, read=read_timeout, write=5.0, pool=2.0)
    http = client or httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False)
    try:
        with http.stream('GET', f'{origin}/api/v1/login/status', headers=headers) as response:
            if response.status_code == 429:
                return status('rate_limited', True, False, '小红书服务暂时限制了状态检查，请稍后重试')
            if response.status_code in (401, 403):
                return status('not_logged_in', True, False, '小红书服务拒绝了状态检查，请核对服务令牌或登录状态')
            if response.status_code != 200:
                return offline
            raw = bytearray()
            for chunk in response.iter_bytes(65536):
                if len(raw) + len(chunk) > _MAX_XHS_STATUS_BYTES:
                    return status('timeout_unknown', True, False, '小红书状态响应超过允许大小')
                raw.extend(chunk)
        payload = json.loads(raw)
    except (httpx.ReadTimeout, httpx.PoolTimeout):
        return status('timeout_unknown', None, None, '小红书状态检查超时，连接情况暂时未知')
    except (httpx.ConnectError, ConnectionRefusedError):
        return offline
    except httpx.TimeoutException:
        return status('timeout_unknown', None, None, '小红书状态检查超时，连接情况暂时未知')
    except (httpx.HTTPError, ValueError, TypeError, OSError):
        return status('timeout_unknown', None, None, '小红书状态暂时无法确认')
    finally:
        if own_client:
            http.close()
    if isinstance(payload, dict) and payload.get('success') is True and isinstance(payload.get('data'), dict):
        if payload['data'].get('is_logged_in') is True:
            return status('logged_in', True, True, '小红书服务已连接且已登录')
    if isinstance(payload, dict):
        return status('not_logged_in', True, False, '小红书服务已启动，请先扫码登录')
    return status('timeout_unknown', True, False, '小红书状态响应格式无法识别')


# Public capability metadata only; authentication state remains in the status probe.
REPO_URL = 'https://github.com/XwenQing/visual-reference-hub'
PLATFORM_CAPABILITIES = {}
for _key, _label, _mode, _note, _summary in (
    ('artstation', 'ArtStation', 'anonymous', '匿名公开源，无需登录；实际可用性受网络与站点限流影响', '无需登录，支持公开作品检索'),
    ('pinterest', 'Pinterest', 'anonymous', '匿名公开源，无需登录；受代理网络与站点风控影响', '无需登录，支持灵感图检索'),
    ('x_twitter', 'X / Twitter', 'anonymous', '公开接口受上游限流影响，必要时跳过', '公开作品检索（受限流约束）'),
    ('pixiv', 'Pixiv', 'dedicated_chrome', '已保存，会话过期或平台验证时需重新登录', '专用浏览器登录或导入 Cookies'),
    ('weibo', '微博', 'qr_login', '已保存，会话过期或平台验证时需重新登录', '手机微博扫码登录'),
    ('xiaohongshu', '小红书', 'local_service', '依赖本机小红书服务(18060)；会话过期或验证时需重新扫码', '本机小红书采集服务（支持工作台内安装、启停与进度查看）'),
):
    PLATFORM_CAPABILITIES[_key] = dict(platform=_key, label=_label, access_mode=_mode,
        requires_login=_mode != 'anonymous', requires_local_service=_mode == 'local_service',
        default_selected=True, honest_session_note=_note, summary=_summary)
PLATFORM_KEYS = tuple(PLATFORM_CAPABILITIES)
CODEX_AUTO_LOGIN_PROMPT = (
    '请为本机参考图工作台引导登录并体检：先调用 get_setup_verify，再调用 get_platform_status(refresh=true)；'
    '需要小红书时先 get_xhs_service_status，未安装则 manage_xhs_service(install)，轮询安装进度，'
    '就绪后 manage_xhs_service(start)，再次查询服务状态；扫码或平台验证由我本人完成。'
    '对未登录的 Pixiv/微博调用 start_platform_login，然后间隔轮询 poll_platform_login；'
    '不要读取或输出 Cookies、令牌。最后调用 run_download_preflight，逐项报告实际状态和未完成项，'
    '说明会话可能过期，不创建采集任务。'
)
FAST_INSTALL_COMMANDS = {
    'windows_bootstrap': 'irm https://raw.githubusercontent.com/XwenQing/visual-reference-hub/main/scripts/bootstrap.ps1 | iex',
    'macos_bootstrap': 'curl -fsSL https://raw.githubusercontent.com/XwenQing/visual-reference-hub/main/scripts/bootstrap.sh | bash',
}



def _build_platform_status_snapshot(config, refresh=False):
    """Probe all platforms once; callers serialize access through snapshot cache."""
    checked = now()
    cached = get_xhs_status(refresh=refresh)
    xhs_state = cached.get('state', 'offline')
    xhs_unified = {'offline': 'not_running', 'logged_in': 'logged_in', 'not_logged_in': 'needs_login',
                   'timeout_unknown': 'timeout_unknown', 'rate_limited': 'verification_limited'}.get(xhs_state, 'error')
    rows = {}
    for p in PLATFORM_KEYS:
        if p == 'xiaohongshu':
            state, logged, online = xhs_unified, cached.get('logged_in'), cached.get('online')
            detail = cached.get('detail', '')
        elif p in PLATFORMS:
            legacy = _status(config, p)
            state, logged, online = legacy['unified_state'], legacy['logged_in'], None
            detail = legacy['detail']
        else:
            state, logged, online, detail = 'online', None, None, PLATFORM_CAPABILITIES[p]['honest_session_note']
        rows[p] = {'platform': p, 'label': PLATFORM_CAPABILITIES[p]['label'],
                   'access_mode': PLATFORM_CAPABILITIES[p]['access_mode'], 'state': state, 'logged_in': logged, 'service_online': online,
                   'detail': detail, 'next_action': None, 'checked_at': checked,
                   'latency_ms': cached.get('latency_ms') if p == 'xiaohongshu' else None,
                   'source': cached.get('source', 'live') if p == 'xiaohongshu' else 'live', 'stale': False}
    return {'checked_at': checked, 'platforms': rows}


def platform_status_snapshot(config, refresh=False):
    """Return cached status quickly; refreshes are single-flight and explicit refresh blocks."""
    key = str(config.data_dir.resolve())
    mocked = getattr(httpx.Client, '__module__', 'httpx') != 'httpx'
    if refresh or mocked:
        value = _build_platform_status_snapshot(config, refresh=True)
        with _status_cache_lock:
            _snapshot_cache[key] = (time.monotonic(), value)
        return value
    with _status_cache_lock:
        cached = _snapshot_cache.get(key)
        age = time.monotonic() - cached[0] if cached else None
        ttl = _STATUS_TTL_SECONDS if cached and cached[1]['platforms']['xiaohongshu']['state'] in {'logged_in','needs_login','not_running','online'} else _STATUS_FAILURE_TTL_SECONDS
        if cached and age <= ttl:
            return {**cached[1], 'platforms': {p: {**row, 'source': 'cache'} for p, row in cached[1]['platforms'].items()}}
        if key not in _snapshot_inflight:
            _snapshot_inflight.add(key)
            def refresh_worker():
                try:
                    value = _build_platform_status_snapshot(config, refresh=True)
                    with _status_cache_lock:
                        _snapshot_cache[key] = (time.monotonic(), value)
                except Exception:
                    # A background refresh is best-effort; consumers retain the
                    # stale snapshot or a checking placeholder without warnings.
                    pass
                finally:
                    with _status_cache_lock:
                        _snapshot_inflight.discard(key)
            threading.Thread(target=refresh_worker, name='platform-status-refresh', daemon=True).start()
        if cached:
            return {**cached[1], 'platforms': {p: {**row, 'source': 'cache', 'stale': True} for p, row in cached[1]['platforms'].items()}}
    checked = now()
    return {'checked_at': checked, 'platforms': {p: {'platform': p, 'label': PLATFORM_CAPABILITIES[p]['label'], 'access_mode': PLATFORM_CAPABILITIES[p]['access_mode'],
            'state': 'checking', 'logged_in': None, 'service_online': None, 'detail': '正在检查平台状态',
            'next_action': None, 'checked_at': checked, 'latency_ms': None, 'source': 'live', 'stale': False} for p in PLATFORM_KEYS}}


def get_all_status(config, refresh=False):
    """Legacy authentication adapters derived from the canonical snapshot."""
    snapshot = platform_status_snapshot(config, refresh=refresh)
    p = snapshot['platforms']
    xhs = p['xiaohongshu']
    xhs_state = {'logged_in': 'logged_in', 'needs_login': 'not_logged_in', 'not_running': 'offline',
                 'timeout_unknown': 'timeout_unknown', 'verification_limited': 'rate_limited', 'checking': 'checking'}.get(xhs['state'], 'offline')
    xhs_legacy = {'online': p['xiaohongshu']['service_online'] is True,
                  'logged_in': p['xiaohongshu']['logged_in'] is True,
                  'state': xhs_state if xhs_state != 'checking' else 'offline',
                  'detail': p['xiaohongshu']['detail']}
    from art_collector import douyin_cli
    return {'chrome_available': _chrome_executable() is not None,
            'pixiv': _status(config, 'pixiv'), 'weibo': _status(config, 'weibo'),
            'xiaohongshu': xhs_legacy,
            'douyin': douyin_cli.get_status(refresh=refresh), **snapshot}


def _write_jar(config, platform, jar):
    directory = config.data_dir / 'auth'
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, filename = tempfile.mkstemp(dir=directory, prefix='.cookies-')
    os.close(fd)
    try:
        jar.save(filename, ignore_discard=True, ignore_expires=True)
        _chmod(filename, 0o600)
        os.replace(filename, directory / (platform + '_cookies.txt'))
    finally:
        if os.path.exists(filename):
            os.unlink(filename)


def save_cookie_file(config, platform, cookie_path):
    platform = _platform(platform)
    resolved = validate_regular_cookie_file(cookie_path)
    jar = load_cookie_jar(resolved, platform)
    if not _authenticated(jar, platform):
        raise ValueError('请导入包含有效登录会话的 Netscape Cookies 文件')
    with _lock:
        _write_jar(config, platform, jar)
        _save_status(config, platform, 'logged_in')
    return {'platform': platform, **_status(config, platform)}


class _CDP:
    def __init__(self, url, port):
        parsed = urlsplit(url)
        if parsed.scheme != 'ws' or parsed.hostname not in {'127.0.0.1', 'localhost'} or parsed.port != port:
            raise RuntimeError('专用登录浏览器连接无效')
        import websocket
        self.ws = websocket.create_connection(url, timeout=4, suppress_origin=True, http_no_proxy=['localhost', '127.0.0.1'])
        self.seq = 0

    def call(self, method, params=None):
        self.seq += 1
        self.ws.send(json.dumps({'id': self.seq, 'method': method, 'params': params or {}}))
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            message = json.loads(self.ws.recv())
            if message.get('id') == self.seq:
                if message.get('error'):
                    raise RuntimeError('专用登录浏览器操作未完成')
                return message.get('result', {})
        raise RuntimeError('专用登录浏览器响应超时')

    def close(self):
        self.ws.close()


class _Browser:
    def __init__(self, config, port):
        profile = config.data_dir / 'chrome-profile'
        if profile.is_symlink() or profile.resolve().parent != config.data_dir.resolve():
            raise RuntimeError('专用登录浏览器目录无效')
        self.profile = str(profile.resolve())
        self.port = port
        self.origin = f'http://127.0.0.1:{port}'
        self.tabs = {}

    def _json(self, path):
        with httpx.Client(timeout=1, trust_env=False) as http:
            result = http.get(self.origin + path)
            result.raise_for_status()
            return result.json()

    def verify(self):
        """Reject every existing CDP endpoint not using exactly our isolated profile."""
        version = self._json('/json/version')
        cdp = _CDP(version['webSocketDebuggerUrl'], self.port)
        try:
            arguments = cdp.call('Browser.getBrowserCommandLine').get('arguments', [])
            profiles = [arg.split('=', 1)[1] for arg in arguments if isinstance(arg, str) and arg.startswith('--user-data-dir=')]
            normalize = (lambda p: ntpath.normcase(ntpath.normpath(p))) if sys.platform == 'win32' else (lambda p: p)
            if len(profiles) != 1 or normalize(profiles[0]) != normalize(self.profile):
                raise RuntimeError('登录端口未绑定本应用的专用浏览器')
        finally:
            cdp.close()
        return version

    def open(self, platform):
        version = self.verify()
        cdp = _CDP(version['webSocketDebuggerUrl'], self.port)
        try:
            params = {'url': LOGIN_URLS[platform]}
            if platform == 'pixiv':
                params['newWindow'] = True
            else:
                params['background'] = True
            target = cdp.call('Target.createTarget', params)
            self.tabs[platform] = target['targetId']
        finally:
            cdp.close()

    def tab(self, platform):
        self.verify()
        # Login providers may replace the original tab. All candidates still
        # belong to the verified isolated browser and official platform domains.
        tabs = [t for t in self._json('/json/list') if t.get('type') == 'page'
                and _domain_allowed(platform, urlsplit(t.get('url', '')).hostname or '')]
        if tabs:
            tab = next((t for t in tabs if t.get('id') == self.tabs.get(platform)), tabs[0])
            self.tabs[platform] = tab['id']
            return _CDP(tab['webSocketDebuggerUrl'], self.port)
        return None

    def clear(self, platform):
        version = self.verify()
        browser_cdp = _CDP(version['webSocketDebuggerUrl'], self.port)
        temporary = None
        try:
            temporary = browser_cdp.call('Target.createTarget', {'url': 'about:blank', 'background': True})['targetId']
            targets = self._json('/json/list')
            tab = next(t for t in targets if t.get('id') == temporary)
            cdp = _CDP(tab['webSocketDebuggerUrl'], self.port)
            try:
                for item in cdp.call('Network.getAllCookies').get('cookies', []):
                    domain = str(item.get('domain') or '')
                    sina = domain.lstrip('.') == 'sina.com.cn' or domain.endswith('.sina.com.cn')
                    if _domain_allowed(platform, domain) or (platform == 'weibo' and sina):
                        cdp.call('Network.deleteCookies', {'name': item['name'], 'domain': domain, 'path': item.get('path') or '/'})
            finally:
                cdp.close()
            for tab in targets:
                if tab.get('type') == 'page' and _domain_allowed(platform, urlsplit(tab.get('url', '')).hostname or ''):
                    browser_cdp.call('Target.closeTarget', {'targetId': tab['id']})
            self.tabs.pop(platform, None)
        finally:
            if temporary:
                browser_cdp.call('Target.closeTarget', {'targetId': temporary})
            browser_cdp.close()


def _browser(config, launch=False):
    key = str(config.data_dir.resolve())
    port = int(os.environ.get('REFERENCE_HUB_AUTH_CDP_PORT', '9336'))
    if not 1024 <= port <= 65535:
        raise ValueError('专用登录浏览器端口无效')
    browser = _active.get(key) or _Browser(config, port)
    try:
        browser.verify()
    except httpx.ConnectError:
        if not launch:
            return None
        chrome = _chrome_executable()
        if chrome is None:
            raise RuntimeError('未找到 Google Chrome，请使用 Cookies 文件登录') from None
        profile = config.data_dir / 'chrome-profile'
        profile.mkdir(parents=True, exist_ok=True, mode=0o700)
        _chmod(profile, 0o700)
        subprocess.Popen([str(chrome), '--user-data-dir=' + browser.profile,
                          '--remote-debugging-port=' + str(port), '--remote-debugging-address=127.0.0.1',
                          '--enable-automation', '--no-first-run', '--no-default-browser-check', '--no-startup-window'],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         **({'creationflags': getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)} if sys.platform == 'win32' else {}))
        for _ in range(30):
            try:
                browser.verify()
                break
            except httpx.ConnectError:
                time.sleep(.1)
        else:
            raise RuntimeError('专用登录浏览器未能启动')
    _active[key] = browser
    return browser


_QR_SCRIPT = r'''(() => {
 const text = (document.body?.innerText || '').slice(0, 6000);
 const expired = /二维码.{0,8}(过期|失效)|QR code expired/i.test(text);
 const scanned = /扫描成功|扫码成功|请在手机.{0,8}确认/.test(text);
 const nodes = [...document.querySelectorAll('img,canvas')];
 const el = nodes.find(e => {
   const r = e.getBoundingClientRect();
   const painted = r.width >= 100 && r.height >= 100;
   const natural = e.naturalWidth >= 100 && e.naturalHeight >= 100;
   const width = painted ? r.width : e.naturalWidth;
   const height = painted ? r.height : e.naturalHeight;
   const hint = [e.id, e.className, e.getAttribute('alt'), e.src,
                 e.parentElement?.className, e.parentElement?.parentElement?.className].join(' ');
   return (painted || natural) && width < 650 && height < 650 &&
          Math.abs(width / height - 1) < .25 && /qr|qrcode|二维码/i.test(hint);
 });
 const r = el?.getBoundingClientRect();
 let src = '', canvasDataUrl = '';
 if (/^data:image\/(?:png|jpeg|webp|gif);base64,/i.test(el?.src || '')) src = el.src;
 else if (el?.src) {
   try {
     const url = new URL(el.src);
     if (url.protocol === 'https:' && ['v2.qr.weibo.cn', 'qr.weibo.cn', 'login.sina.com.cn', 'passport.weibo.com'].includes(url.hostname)) src = url.href;
   } catch (_) {}
 }
 if (el?.tagName === 'CANVAS') {
   try { canvasDataUrl = el.toDataURL('image/png'); } catch (_) {}
 }
 return {expired, scanned, src, canvasDataUrl,
         clip: r && r.width >= 80 && r.height >= 80 ? {x:r.x+scrollX,y:r.y+scrollY,width:r.width,height:r.height,scale:1} : null};
})()'''


def _qr(cdp):
    value = cdp.call('Runtime.evaluate', {'expression': _QR_SCRIPT, 'returnByValue': True}).get('result', {}).get('value') or {}
    image = next((data for data in (value.get('canvasDataUrl'), value.get('src'))
                  if isinstance(data, str) and _SAFE_QR_DATA_URL_RE.fullmatch(data.strip())), None)
    if not image and isinstance(value.get('src'), str):
        # The signed QR URL stays internal; never follow redirects or share browser cookies.
        try:
            source = urlsplit(value['src'])
            if (source.scheme == 'https' and not source.username and not source.password and
                    source.hostname in {'v2.qr.weibo.cn', 'qr.weibo.cn', 'login.sina.com.cn', 'passport.weibo.com'}):
                with httpx.Client(timeout=4, trust_env=False, follow_redirects=False) as http:
                    with http.stream('GET', value['src'], headers={'Referer': 'https://passport.weibo.com/'}) as response:
                        response.raise_for_status()
                        content_type = response.headers.get('content-type', '').split(';', 1)[0].strip().lower()
                        if content_type in _ALLOWED_QR_MIME:
                            content = bytearray()
                            for chunk in response.iter_bytes(chunk_size=65536):
                                content.extend(chunk)
                                if len(content) > 1024 * 1024:
                                    break
                            if 0 < len(content) <= 1024 * 1024:
                                image = 'data:' + content_type + ';base64,' + base64.b64encode(content).decode('ascii')
        except (httpx.HTTPError, OSError, ValueError):
            pass
    if not image and value.get('clip'):
        encoded = cdp.call('Page.captureScreenshot', {'format': 'png', 'clip': value['clip'], 'captureBeyondViewport': True}).get('data')
        if encoded:
            image = 'data:image/png;base64,' + encoded
    return image, 'qr_expired' if value.get('expired') else 'scanned' if value.get('scanned') else 'waiting_scan'


def _user_label(cdp, platform):
    expression = ('String(window.pixiv?.context?.user?.name || "")' if platform == 'pixiv' else
                  'String(window.$CONFIG?.nick || "")')
    try:
        value = cdp.call('Runtime.evaluate', {'expression': expression, 'returnByValue': True}).get('result', {}).get('value')
        return ''.join(c for c in value if c.isprintable())[:120] if isinstance(value, str) else ''
    except Exception:
        return ''


def start_login(config, platform, refresh=False):
    platform = _platform(platform)
    with _lock:
        current = _status(config, platform)
        if current['logged_in'] and not refresh:
            return {'platform': platform, **current}
        browser = _browser(config, launch=True)
        if refresh:
            browser.clear(platform)
            (config.data_dir / 'auth' / (platform + '_cookies.txt')).unlink(missing_ok=True)
        browser.open(platform)
        _save_status(config, platform, 'waiting_scan' if platform == 'weibo' else 'waiting_login')
    result = {'platform': platform, 'logged_in': False, 'state': 'waiting_scan' if platform == 'weibo' else 'waiting_login',
              'qr_image_data_url': None, 'detail': DETAILS[platform]}
    if platform == 'weibo':
        # QR often arrives after the first navigation; polling refreshes it as well.
        deadline = time.monotonic() + 4
        for attempt in range(20):
            cdp = browser.tab(platform)
            if cdp:
                try:
                    result['qr_image_data_url'], result['state'] = _qr(cdp)
                finally:
                    cdp.close()
            remaining = deadline - time.monotonic()
            if result['qr_image_data_url'] or remaining <= 0 or attempt == 19:
                break
            time.sleep(min(.2, remaining))
    return result


def poll_status(config, platform):
    platform = _platform(platform)
    current = _status(config, platform)
    # A deliberate logout must never silently resurrect browser cookies.
    if current['state'] == 'logged_out':
        return {'platform': platform, **current}
    try:
        browser = _browser(config)
        cdp = browser.tab(platform) if browser else None
        if not cdp:
            return {'platform': platform, **current}
        try:
            urls = ['https://www.pixiv.net/', 'https://accounts.pixiv.net/'] if platform == 'pixiv' else ['https://weibo.com/', 'https://m.weibo.cn/']
            cookies = cdp.call('Network.getCookies', {'urls': urls}).get('cookies', [])
            jar = MozillaCookieJar()
            for item in cookies:
                domain = str(item.get('domain') or '')
                if not _domain_allowed(platform, domain) or not item.get('value'):
                    continue
                expiry = item.get('expires', -1)
                expiry = int(expiry) if expiry and expiry > 0 else None
                cookie = Cookie(0, item['name'], item['value'], None, False, domain, True, domain.startswith('.'),
                                item.get('path') or '/', True, bool(item.get('secure')), expiry, expiry is None, None, None, {}, False)
                if not cookie.is_expired():
                    jar.set_cookie(cookie)
            if _authenticated(jar, platform):
                with _lock:
                    _write_jar(config, platform, jar)
                    _save_status(config, platform, 'logged_in', _user_label(cdp, platform) or current.get('user_label', ''))
                return {'platform': platform, **_status(config, platform)}
            if platform == 'weibo' and not current['logged_in']:
                image, state = _qr(cdp)
                payload = {'platform': platform, **current, 'state': state, 'qr_image_data_url': image,
                           'qr_expired': state == 'qr_expired'}
                if state == 'qr_expired':
                    payload['detail'] = '微博二维码已过期，请点击刷新或等待自动重获'
                return payload
        finally:
            cdp.close()
    except Exception:
        # CDP and network exception strings may embed credentials or sensitive URLs.
        pass
    return {'platform': platform, **current}


def logout(config, platform):
    platform = _platform(platform)
    with _lock:
        # Fail closed: report a cleanup failure instead of claiming browser logout.
        (config.data_dir / 'auth' / (platform + '_cookies.txt')).unlink(missing_ok=True)
        _save_status(config, platform, 'logged_out')
        browser = _browser(config)
        if browser:
            browser.clear(platform)
    return {'platform': platform, **_status(config, platform)}
