"""Adapter for ByteDance's official `douyin-open-cli` (v1.0.8+).

Supports:
- Cross-platform binary discovery (macOS/Linux `~/.local/bin/douyin-open-cli`,
  Windows `%LOCALAPPDATA%\\douyin-open-cli\\bin\\douyin-open-cli.exe`, PATH,
  or `DOUYIN_OPEN_CLI_BIN` override).
- Read-only status checks (`auth status --output json`).
- Serialized non-blocking QR login (`auth login --begin` / `--complete`)
  with local PNG QR embedding as a `data:image/png;base64,...` URL for the
  workbench modal. Single QR authorization lasts 24 hours (1 day).
- Logout (`auth logout --output json`).
- Read-only V3 search (`search image-text`, `search all`) and work detail
  (`video get --video-id`), extracting image posts and video covers only
  (strictly verified against Douyin image CDN suffixes; never downloads video).
"""
from __future__ import annotations

import base64
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Any

OFFICIAL_INSTALL_GUIDE_URL = (
    'https://lf-aihub.douyinpic.com/obj/developer/douyin-open-cli/'
    'douyin-open-cli-installation-guide.md'
)
MAX_QR_BYTES = 2 * 1024 * 1024
STATUS_TTL_SECONDS = 60.0
_WORK_ID_RE = re.compile(r'^\d{6,30}$')
_VERSION_RE = re.compile(r'(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)')
_PNG_HEADER = b'\x89PNG\r\n\x1a\n'

_auth_lock = threading.Lock()
_status_lock = threading.Lock()
_status_cache: tuple[float, dict[str, Any]] | None = None
_status_inflight = False
_pending_state: dict[str, Any] = {
    'active': False,
    'qr_image_data_url': None,
    'expires_at': None,
    'retry_after_seconds': 3,
    'verification_url': None,
}


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat()


def _invalidate_status_cache() -> None:
    global _status_cache
    with _status_lock:
        _status_cache = None


def _clear_pending() -> None:
    _pending_state.update(
        active=False,
        qr_image_data_url=None,
        expires_at=None,
        retry_after_seconds=3,
        verification_url=None,
    )


def find_binary(env: dict[str, str] | None = None, platform: str | None = None) -> Path | None:
    """Locate official `douyin-open-cli` executable without shell invocation."""
    environ = os.environ if env is None else env
    plat = sys.platform if platform is None else platform
    candidates: list[Path] = []

    override = str(environ.get('DOUYIN_OPEN_CLI_BIN') or '').strip()
    if override:
        candidates.append(Path(override).expanduser())

    which_hit = shutil.which('douyin-open-cli', path=environ.get('PATH'))
    if which_hit:
        candidates.append(Path(which_hit))

    home = Path.home()
    if plat == 'win32':
        local_app = environ.get('LOCALAPPDATA')
        if local_app:
            candidates.append(Path(local_app) / 'douyin-open-cli' / 'bin' / 'douyin-open-cli.exe')
        candidates.append(home / 'AppData' / 'Local' / 'douyin-open-cli' / 'bin' / 'douyin-open-cli.exe')
        candidates.append(home / '.local' / 'bin' / 'douyin-open-cli.exe')
    else:
        candidates.append(home / '.local' / 'bin' / 'douyin-open-cli')
        candidates.append(Path('/usr/local/bin/douyin-open-cli'))
        candidates.append(Path('/opt/homebrew/bin/douyin-open-cli'))

    seen: set[str] = set()
    for path in candidates:
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        try:
            if path.is_file() and (plat == 'win32' or os.access(path, os.X_OK)):
                return path
        except OSError:
            continue
    return None


def is_installed() -> bool:
    return find_binary() is not None


def _subprocess_kwargs(timeout: float) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        'stdin': subprocess.DEVNULL,
        'capture_output': True,
        'text': True,
        'encoding': 'utf-8',
        'errors': 'replace',
        'timeout': max(1.0, float(timeout)),
    }
    if sys.platform == 'win32':
        kwargs['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000)
    return kwargs


def _parse_json_stdout(stdout: str) -> dict[str, Any] | None:
    text = (stdout or '').strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        pass
    # Fallback: pick the last JSON object line if stdout contains preamble.
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith('{') and line.endswith('}'):
            try:
                parsed = json.loads(line)
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                continue
    return None


def _run_cli(args: list[str], timeout: float = 20.0) -> tuple[int, dict[str, Any] | None, str]:
    binary = find_binary()
    if binary is None:
        return 127, None, 'not_installed'
    try:
        proc = subprocess.run([str(binary), *args], **_subprocess_kwargs(timeout))
    except subprocess.TimeoutExpired:
        return 124, None, 'timeout'
    except OSError:
        return 126, None, 'exec_failed'
    payload = _parse_json_stdout(proc.stdout)
    return proc.returncode, payload, ''


def _cli_version(binary: Path) -> str:
    try:
        proc = subprocess.run([str(binary), '--version'], **_subprocess_kwargs(5.0))
        match = _VERSION_RE.search((proc.stdout or '') + ' ' + (proc.stderr or ''))
        return match.group(1) if match else ''
    except (OSError, subprocess.SubprocessError):
        return ''


def _read_qr_data_url(path_value: Any) -> str | None:
    if not isinstance(path_value, str) or not path_value.strip():
        return None
    try:
        qr_path = Path(path_value.strip()).expanduser()
        if qr_path.is_symlink() or not qr_path.is_file():
            return None
        size = qr_path.stat().st_size
        if size <= 0 or size > MAX_QR_BYTES:
            return None
        raw = qr_path.read_bytes()
        if not raw.startswith(_PNG_HEADER):
            return None
        return 'data:image/png;base64,' + base64.b64encode(raw).decode('ascii')
    except OSError:
        return None


def _error_code(payload: dict[str, Any] | None) -> str:
    if not isinstance(payload, dict):
        return ''
    err = payload.get('error')
    if isinstance(err, dict):
        return str(err.get('code') or err.get('type') or '').strip()
    return str(payload.get('error_code') or payload.get('code') or '').strip()


def _error_message(payload: dict[str, Any] | None) -> str:
    if not isinstance(payload, dict):
        return ''
    err = payload.get('error')
    if isinstance(err, dict):
        return str(err.get('message') or err.get('detail') or '').strip()[:240]
    return str(payload.get('message') or '').strip()[:240]


def _public_status(
    *,
    installed: bool,
    version: str = '',
    logged_in: bool = False,
    state: str = 'not_installed',
    detail: str = '',
    expires_at: str | None = None,
    qr_image_data_url: str | None = None,
    qr_expired: bool = False,
    retry_after_seconds: int | None = None,
) -> dict[str, Any]:
    unified = {
        'logged_in': 'logged_in',
        'needs_login': 'needs_login',
        'waiting_scan': 'needs_login',
        'qr_expired': 'needs_login',
        'logged_out': 'needs_login',
        'checking': 'checking',
        'not_installed': 'not_running',
    }.get(state, 'error')
    result: dict[str, Any] = {
        'platform': 'douyin',
        'installed': bool(installed),
        'version': str(version or ''),
        'logged_in': bool(logged_in),
        'state': state,
        'unified_state': unified,
        'expires_at': str(expires_at) if expires_at else None,
        'detail': str(detail or ''),
        'checked_at': _now_iso(),
        'install_guide_url': OFFICIAL_INSTALL_GUIDE_URL,
    }
    if qr_image_data_url is not None:
        result['qr_image_data_url'] = qr_image_data_url
    if qr_expired:
        result['qr_expired'] = True
    if retry_after_seconds is not None:
        result['retry_after_seconds'] = int(retry_after_seconds)
    return result


def _probe_status_sync() -> dict[str, Any]:
    global _status_cache
    binary = find_binary()
    if binary is None:
        result = _public_status(
            installed=False,
            logged_in=False,
            state='not_installed',
            detail='未检测到官方 douyin-open-cli；安装后可在工作台扫码连接抖音（单次授权有效期 24 小时）',
        )
        with _status_lock:
            _status_cache = (time.monotonic(), result)
        return dict(result)

    version = _cli_version(binary)
    rc, payload, err = _run_cli(['auth', 'status', '--output', 'json'], timeout=12.0)
    if err == 'timeout':
        result = _public_status(
            installed=True,
            version=version,
            logged_in=False,
            state='error',
            detail='检测 douyin-open-cli 登录状态超时，请稍后重试',
        )
    elif not isinstance(payload, dict):
        result = _public_status(
            installed=True,
            version=version,
            logged_in=False,
            state='error',
            detail=f'无法读取 douyin-open-cli 登录状态（退出码 {rc}）',
        )
    else:
        data = payload.get('data') if isinstance(payload.get('data'), dict) else {}
        logged_in = bool(data.get('logged_in'))
        cred_status = str(data.get('credential_status') or '').lower()
        expires_at = data.get('expires_at')
        if logged_in and cred_status not in {'missing', 'expired'}:
            detail = '已通过官方 douyin-open-cli 登录（单次授权有效期 24 小时，过期需重扫）'
            if version:
                detail = f'官方 douyin-open-cli v{version} 已登录（授权有效期 24 小时，过期需重扫）'
            result = _public_status(
                installed=True,
                version=version,
                logged_in=True,
                state='logged_in',
                expires_at=expires_at,
                detail=detail,
            )
        else:
            reason = str(data.get('reauthorization_reason') or cred_status or '').lower()
            if 'expired' in reason:
                detail = '抖音 CLI 登录票据已过期（单次授权 24 小时有效），请重新扫码登录'
            else:
                detail = '官方 douyin-open-cli 已安装，待用抖音 App 扫码登录（单次授权 24 小时有效）'
            result = _public_status(
                installed=True,
                version=version,
                logged_in=False,
                state='needs_login',
                expires_at=expires_at,
                detail=detail,
            )

    with _status_lock:
        _status_cache = (time.monotonic(), result)
    return dict(result)


def get_status(refresh: bool = False) -> dict[str, Any]:
    """Return read-only install & auth status of `douyin-open-cli` without blocking UI loads."""
    global _status_inflight
    if refresh:
        return _probe_status_sync()

    with _status_lock:
        if _status_cache and (time.monotonic() - _status_cache[0]) <= STATUS_TTL_SECONDS:
            return dict(_status_cache[1])
        binary = find_binary()
        if binary is None:
            return _public_status(
                installed=False,
                logged_in=False,
                state='not_installed',
                detail='未检测到官方 douyin-open-cli；安装后可在工作台扫码连接抖音（单次授权有效期 24 小时）',
            )
        stale = dict(_status_cache[1]) if _status_cache else None
        if not _status_inflight:
            _status_inflight = True
            def _worker():
                global _status_inflight
                try:
                    _probe_status_sync()
                except Exception:
                    pass
                finally:
                    with _status_lock:
                        _status_inflight = False
            threading.Thread(target=_worker, name='douyin-cli-status', daemon=True).start()
        if stale is not None:
            return stale
    return _public_status(
        installed=True,
        logged_in=False,
        state='checking',
        detail='已检测到官方 douyin-open-cli，正在检测登录状态…',
    )


def is_ready(refresh: bool = False) -> bool:
    """True only when official `douyin-open-cli` is installed AND logged in."""
    if not is_installed():
        return False
    return bool(get_status(refresh=refresh).get('logged_in'))


def start_login(refresh: bool = False) -> dict[str, Any]:
    """Begin non-blocking QR authorization via `douyin-open-cli auth login --begin`."""
    with _auth_lock:
        _invalidate_status_cache()
        binary = find_binary()
        if binary is None:
            _clear_pending()
            return _public_status(
                installed=False,
                logged_in=False,
                state='not_installed',
                detail='未检测到官方 douyin-open-cli；请先按官方安装指南安装后再扫码登录',
            )
        version = _cli_version(binary)
        args = ['auth', 'login', '--begin', '--output', 'json']
        if refresh:
            args.insert(3, '--force')
        rc, payload, err = _run_cli(args, timeout=25.0)
        if err == 'timeout':
            return _public_status(
                installed=True,
                version=version,
                logged_in=False,
                state='error',
                detail='获取抖音登录二维码超时，请检查网络后重试',
            )
        if not isinstance(payload, dict):
            return _public_status(
                installed=True,
                version=version,
                logged_in=False,
                state='error',
                detail=f'无法启动抖音 CLI 扫码登录（退出码 {rc}）',
            )
        if payload.get('ok') is False:
            code = _error_code(payload)
            msg = _error_message(payload)
            detail = f'抖音 CLI 登录暂不可用（{code or "请求失败"}）'
            if code == 'AUTH_DEVICE_UNAVAILABLE':
                detail = '抖音设备身份初始化失败（AUTH_DEVICE_UNAVAILABLE），请稍后重试'
            elif msg:
                detail = f'未能获取抖音二维码：{msg}'
            return _public_status(
                installed=True,
                version=version,
                logged_in=False,
                state='error',
                detail=detail,
            )

        data = payload.get('data') if isinstance(payload.get('data'), dict) else {}
        status = str(data.get('status') or '').lower()
        expires_at = data.get('expires_at')
        if status == 'success' or data.get('logged_in') is True:
            _clear_pending()
            return _public_status(
                installed=True,
                version=version,
                logged_in=True,
                state='logged_in',
                expires_at=expires_at,
                detail='已复用有效的抖音 CLI 登录态（单次授权有效期 24 小时）',
            )

        qr_data_url = _read_qr_data_url(data.get('qr_image_path'))
        retry_after = int(data.get('retry_after_seconds') or 3)
        retry_after = max(2, min(15, retry_after))
        _pending_state.update(
            active=True,
            qr_image_data_url=qr_data_url,
            expires_at=expires_at,
            retry_after_seconds=retry_after,
            verification_url=data.get('verification_url') if isinstance(data.get('verification_url'), str) else None,
        )
        detail = '请用手机抖音 App「扫一扫」扫描下方二维码确认登录（单次授权有效期 24 小时）'
        if not qr_data_url:
            detail = '已发起抖音登录流程，但未读取到二维码图片；请点击刷新二维码重试'
        return _public_status(
            installed=True,
            version=version,
            logged_in=False,
            state='waiting_scan',
            expires_at=expires_at,
            qr_image_data_url=qr_data_url,
            retry_after_seconds=retry_after,
            detail=detail,
        )


def poll_login() -> dict[str, Any]:
    """Check pending QR login serially (`auth login --complete`) or local auth status."""
    with _auth_lock:
        _invalidate_status_cache()
        binary = find_binary()
        if binary is None:
            _clear_pending()
            return _public_status(
                installed=False,
                logged_in=False,
                state='not_installed',
                detail='未检测到官方 douyin-open-cli',
            )
        version = _cli_version(binary)
        if not _pending_state.get('active'):
            return get_status(refresh=True)

        rc, payload, err = _run_cli(['auth', 'login', '--complete', '--output', 'json'], timeout=20.0)
        if err == 'timeout':
            return _public_status(
                installed=True,
                version=version,
                logged_in=False,
                state='waiting_scan',
                expires_at=_pending_state.get('expires_at'),
                qr_image_data_url=_pending_state.get('qr_image_data_url'),
                retry_after_seconds=int(_pending_state.get('retry_after_seconds') or 3),
                detail='等待扫码确认中（本次查询超时，将继续轮询）',
            )
        if not isinstance(payload, dict):
            return _public_status(
                installed=True,
                version=version,
                logged_in=False,
                state='waiting_scan',
                expires_at=_pending_state.get('expires_at'),
                qr_image_data_url=_pending_state.get('qr_image_data_url'),
                retry_after_seconds=int(_pending_state.get('retry_after_seconds') or 3),
                detail=f'正在确认抖音扫码状态（退出码 {rc}）',
            )

        data = payload.get('data') if isinstance(payload.get('data'), dict) else {}
        status = str(data.get('status') or '').lower()
        code = _error_code(payload).lower()
        msg = _error_message(payload).lower()

        if payload.get('ok') is not False and (status == 'success' or data.get('logged_in') is True):
            _clear_pending()
            return _public_status(
                installed=True,
                version=version,
                logged_in=True,
                state='logged_in',
                expires_at=data.get('expires_at'),
                detail='✓ 抖音 CLI 扫码登录成功（单次授权有效期 24 小时，过期需重扫）',
            )

        if (
            status in {'expired', 'qr_expired', 'cancelled', 'canceled'}
            or 'expired' in code
            or 'expired' in msg
            or '过期' in msg
        ):
            _clear_pending()
            return _public_status(
                installed=True,
                version=version,
                logged_in=False,
                state='qr_expired',
                qr_expired=True,
                detail='抖音二维码已过期，请点击「获取 / 刷新二维码」重新生成',
            )

        if payload.get('ok') is False and status != 'pending':
            _clear_pending()
            return _public_status(
                installed=True,
                version=version,
                logged_in=False,
                state='needs_login',
                detail=f'抖音扫码未完成：{_error_message(payload) or _error_code(payload) or "请重新获取二维码"}',
            )

        qr_data_url = _read_qr_data_url(data.get('qr_image_path')) or _pending_state.get('qr_image_data_url')
        expires_at = data.get('expires_at') or _pending_state.get('expires_at')
        retry_after = max(2, min(15, int(data.get('retry_after_seconds') or _pending_state.get('retry_after_seconds') or 3)))
        _pending_state.update(
            active=True,
            qr_image_data_url=qr_data_url,
            expires_at=expires_at,
            retry_after_seconds=retry_after,
        )
        return _public_status(
            installed=True,
            version=version,
            logged_in=False,
            state='waiting_scan',
            expires_at=expires_at,
            qr_image_data_url=qr_data_url,
            retry_after_seconds=retry_after,
            detail='等待手机抖音 App 扫码并确认授权（单次授权有效期 24 小时）',
        )


def logout() -> dict[str, Any]:
    """Clear local `douyin-open-cli` credentials and pending state."""
    with _auth_lock:
        _invalidate_status_cache()
        _clear_pending()
        binary = find_binary()
        if binary is None:
            return _public_status(
                installed=False,
                logged_in=False,
                state='not_installed',
                detail='未检测到官方 douyin-open-cli',
            )
        version = _cli_version(binary)
        _run_cli(['auth', 'logout', '--output', 'json'], timeout=12.0)
        return _public_status(
            installed=True,
            version=version,
            logged_in=False,
            state='logged_out',
            detail='已退出抖音 CLI 登录态，需要时可重新扫码授权',
        )


def _iter_url_candidates(value: Any) -> list[str]:
    urls: list[str] = []
    if isinstance(value, str):
        urls.append(value)
    elif isinstance(value, list):
        for item in value[:10]:
            if isinstance(item, str):
                urls.append(item)
            elif isinstance(item, dict):
                urls.extend(_iter_url_candidates(item))
    elif isinstance(value, dict):
        for key in ('url_list', 'urlList', 'urls', 'url', 'uri', 'src', 'origin_url', 'default_url'):
            if key in value:
                urls.extend(_iter_url_candidates(value[key]))
        for nested in ('imageURL', 'image_url', 'origin_cover', 'cover', 'dynamic_cover'):
            if nested in value:
                urls.extend(_iter_url_candidates(value[nested]))
    return urls


def _positive_int(value: Any) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if 0 < number < 100000 else None


def _extract_records(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []
    inner = payload.get('data', payload)
    if isinstance(inner, list):
        return [item for item in inner if isinstance(item, dict)]
    if not isinstance(inner, dict):
        return []
    for key in ('data', 'result', 'video_list', 'VideoInfo', 'video_info', 'items', 'aweme_list', 'list'):
        val = inner.get(key)
        if isinstance(val, list):
            return [item for item in val if isinstance(item, dict)]
        if isinstance(val, dict):
            # Some endpoints return a map keyed by video_id or nested list
            nested = _extract_records(val)
            if nested:
                return nested
            if any(k in val for k in ('aweme_id', 'item_id', 'video_id', 'VideoId', 'desc', 'title')):
                return [val]
    if any(k in inner for k in ('aweme_id', 'item_id', 'video_id', 'VideoId', 'desc', 'title')):
        return [inner]
    return []


def _record_to_candidates(record: dict[str, Any], seed_url: str = '') -> list[Any]:
    from collectors import SeedCandidate
    from social_collectors import _media_url

    work = record
    for wrapper_key in ('aweme_info', 'aweme_detail', 'item', 'video_info', 'VideoInfo'):
        if isinstance(work.get(wrapper_key), dict):
            work = work[wrapper_key]
            break

    # Skip pure live rooms or user-only cards that carry no work ID or visual media
    rec_type = str(record.get('type') or work.get('type') or '').lower()
    if rec_type in {'live', 'user', 'room'}:
        return []

    raw_id = (
        work.get('aweme_id')
        or work.get('item_id')
        or work.get('video_id')
        or work.get('VideoId')
        or work.get('id')
        or record.get('item_id')
        or record.get('aweme_id')
        or ''
    )
    work_id = str(raw_id).strip()

    author_obj = work.get('author') or work.get('user') or work.get('Author') or {}
    author_obj = author_obj if isinstance(author_obj, dict) else {}
    author_name = str(
        author_obj.get('nickname')
        or author_obj.get('nick_name')
        or author_obj.get('name')
        or work.get('author_name')
        or work.get('nickname')
        or ''
    )[:200]
    sec_uid = str(author_obj.get('sec_uid') or author_obj.get('secUid') or '').strip()
    author_url = (
        f'https://www.douyin.com/user/{sec_uid}'
        if re.fullmatch(r'[\w-]{1,200}', sec_uid, flags=re.ASCII)
        else ''
    )

    title = str(
        work.get('title')
        or work.get('desc')
        or work.get('Title')
        or work.get('Desc')
        or work.get('caption')
        or '抖音图片'
    ).strip()[:300] or '抖音图片'

    # Collect image-post gallery first (never video streams!)
    raw_images: list[Any] = []
    for key in ('images', 'image_list', 'Images', 'ImageList'):
        val = work.get(key)
        if isinstance(val, list) and val:
            raw_images = val
            break
    if not raw_images:
        img_post = work.get('imagePost') or work.get('image_post') or {}
        if isinstance(img_post, dict) and isinstance(img_post.get('images'), list):
            raw_images = img_post['images']

    is_video_cover = False
    if not raw_images:
        video = work.get('video') or work.get('Video') or {}
        video = video if isinstance(video, dict) else {}
        cover_sources = [
            video.get('origin_cover'),
            video.get('cover'),
            work.get('cover'),
            work.get('cover_url'),
            work.get('CoverUrl'),
            work.get('origin_cover'),
            work.get('static_cover'),
            work.get('thumb_url'),
            work.get('poster'),
        ]
        for cover in cover_sources:
            if cover:
                raw_images = [cover]
                is_video_cover = True
                break

    if is_video_cover and '视频封面' not in title:
        title = f'{title}（视频封面）'[:300]

    share_url = str(work.get('share_url') or work.get('url') or '').strip()
    if share_url.startswith('https://www.douyin.com/'):
        source_url = share_url
    elif _WORK_ID_RE.fullmatch(work_id):
        source_url = f"https://www.douyin.com/{'video' if is_video_cover else 'note'}/{work_id}"
    else:
        source_url = seed_url or 'https://www.douyin.com/'

    results: list[Any] = []
    for image in raw_images[:60]:
        urls = _iter_url_candidates(image)
        safe = next((u for raw in urls[:12] if (u := _media_url(raw, 'douyin'))), '')
        if not safe:
            continue
        width = _positive_int(image.get('width')) if isinstance(image, dict) else None
        height = _positive_int(image.get('height')) if isinstance(image, dict) else None
        results.append(
            SeedCandidate(
                'douyin',
                title,
                safe,
                source_url,
                author_name,
                width,
                height,
                seed_url,
                author_url,
            )
        )
    return results


def _remaining_timeout(deadline: float | None, default: float = 25.0) -> float:
    if deadline is None:
        return default
    remaining = float(deadline) - time.monotonic()
    if remaining <= 0:
        from collectors import SourceError
        raise SourceError('抖音 CLI 请求超时。')
    return min(default, max(1.0, remaining))


def search_candidates(
    queries: list[str],
    limit: int,
    *,
    cancel_event: Any = None,
    deadline: float | None = None,
    warnings: list[str] | None = None,
) -> list[Any]:
    """Search Douyin image-text & comprehensive results via official `douyin-open-cli`."""
    from collectors import SourceError, dedupe_candidates

    if not is_installed():
        raise SourceError('未检测到官方 douyin-open-cli，也未连接 TikTokDownloader 服务。')

    results: list[Any] = []
    per_call = max(5, min(20, int(limit or 12)))
    auth_error_seen = False

    for query in [q.strip() for q in (queries or []) if isinstance(q, str) and q.strip()][:3]:
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError('采集已取消')
        for subcmd in ('image-text', 'all'):
            if len(results) >= limit:
                break
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError('采集已取消')
            timeout = _remaining_timeout(deadline, default=25.0)
            rc, payload, err = _run_cli(
                ['search', subcmd, '--keyword', query, '--count', str(per_call), '--output', 'json'],
                timeout=timeout,
            )
            if err == 'timeout':
                if warnings is not None:
                    warnings.append(f'抖音 CLI 搜索（{subcmd}）超时')
                continue
            if not isinstance(payload, dict):
                if warnings is not None:
                    warnings.append(f'抖音 CLI 返回异常（退出码 {rc}）')
                continue
            if payload.get('ok') is False:
                code = _error_code(payload).upper()
                if code in {'AUTH_REQUIRED', 'AUTH_REFRESH_FAILED', 'TOKEN_EXPIRED', 'UNAUTHORIZED'}:
                    auth_error_seen = True
                    break
                if warnings is not None:
                    msg = _error_message(payload) or code or '搜索接口返回错误'
                    warnings.append(f'抖音 CLI（{subcmd}）：{msg}')
                continue
            for record in _extract_records(payload)[:60]:
                results.extend(_record_to_candidates(record))
            results = dedupe_candidates(results, limit)
            if subcmd == 'image-text' and len(results) >= limit:
                break
        if auth_error_seen or len(results) >= limit:
            break

    if auth_error_seen and not results:
        _invalidate_status_cache()
        raise SourceError('抖音 CLI 登录已过期或尚未授权（单次授权有效期 24 小时），请在「设置与接入 → 平台登录 → 抖音 (CLI)」重新扫码。')
    return dedupe_candidates(results, limit)


def work_candidates(
    work_id: str,
    seed_url: str = '',
    *,
    cancel_event: Any = None,
    deadline: float | None = None,
) -> list[Any]:
    """Fetch a single Douyin work's image gallery or cover via `douyin-open-cli video get`."""
    from collectors import SourceError

    clean_id = str(work_id or '').strip()
    if not _WORK_ID_RE.fullmatch(clean_id):
        raise SourceError('抖音作品 ID 格式不受支持。')
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError('采集已取消')
    timeout = _remaining_timeout(deadline, default=20.0)
    rc, payload, err = _run_cli(['video', 'get', '--video-id', clean_id, '--output', 'json'], timeout=timeout)
    if err == 'timeout':
        raise SourceError('抖音 CLI 读取作品详情超时。')
    if not isinstance(payload, dict):
        raise SourceError(f'抖音 CLI 未返回有效作品详情（退出码 {rc}）。')
    if payload.get('ok') is False:
        code = _error_code(payload).upper()
        if code in {'AUTH_REQUIRED', 'AUTH_REFRESH_FAILED', 'TOKEN_EXPIRED', 'UNAUTHORIZED'}:
            _invalidate_status_cache()
            raise SourceError('抖音 CLI 登录已过期或尚未授权，请先在工作台重新扫码。')
        raise SourceError(f'抖音 CLI 读取作品失败：{_error_message(payload) or code or "接口错误"}')

    items: list[Any] = []
    for record in _extract_records(payload):
        items.extend(_record_to_candidates(record, seed_url=seed_url))
    return items
