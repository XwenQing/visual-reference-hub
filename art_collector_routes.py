"""Local Art Collector integration. Runtime state always lives outside the bundle."""
from __future__ import annotations

from contextlib import contextmanager
import json
import mimetypes
import os
from pathlib import Path
import re
import sys
import subprocess
from typing import Literal
from urllib.parse import quote
import ipaddress
import threading
import time
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator

from art_collector.config import Config
from art_collector.eagle_client import EagleError, flatten_folders
from art_collector.evolution_engine import EvolutionEngine
from art_collector.service import Application
from art_collector.downloader import diagnose_download, MEDIA_HOSTS, _resolve_addresses, _TUN_FAKE_IP, is_tun_fake_ip
from art_collector.scheduler import schedule, LABEL
from art_collector import douyin_cli, platform_auth, xhs_service
from art_collector.storage import FileLock, atomic_json
from art_collector.config import DEFAULT_AUTO_RUN, now
from art_collector.service import AlreadyRunningError, RunCancelled, new_run_id
from file_lock import lock_file, unlock_file

_preflight_lock = threading.Lock()
_preflight_pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix='media-preflight')
_schedule_health_lock = threading.Lock()
_schedule_health_cache = None
_run_events = {}
_run_threads = {}
_PREFLIGHT_CANARIES = {'pixiv':'i.pximg.net', 'artstation':'cdna.artstation.com', 'weibo':'wx1.sinaimg.cn',
                       'pinterest':'i.pinimg.com', 'x_twitter':'pbs.twimg.com',
                       'xiaohongshu':'sns-webpic-qc.xhscdn.com'}

ROOT = Path(__file__).resolve().parent
router = APIRouter(prefix='/api/art-collector')


def _get_app(data_dir=None):
    root = Path(os.environ.get('ART_COLLECTOR_ROOT') or ROOT / 'art_collector_bundle')
    if data_dir is None:
        if os.environ.get('ART_COLLECTOR_DATA_DIR'):
            data_dir = Path(os.environ['ART_COLLECTOR_DATA_DIR'])
        elif os.environ.get('REFERENCE_HUB_DATA'):
            data_dir = Path(os.environ['REFERENCE_HUB_DATA']) / 'art_collector'
        else:
            data_dir = ROOT / 'data/art_collector'
    return Application(Config(root=root, data_dir=data_dir))


@contextmanager
def _application():
    app = _get_app()
    try:
        yield app
    except EagleError:
        raise HTTPException(503, 'Eagle 暂不可用，请打开 Eagle（41595）后重试；离线队列已保留。') from None
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError):
        raise HTTPException(400, '操作未完成，请检查输入、文件权限或任务是否正在运行。') from None
    finally:
        app.close()
        app.eagle.client.close()


def _is_safe_evo_preferences(key: str, val) -> bool:
    return (
        key == 'preferences'
        and isinstance(val, dict)
        and set(val.keys()) == {'total_feedback', 'liked_cues', 'disliked_cues', 'platform_affinity'}
    )


def _public(value):
    """Drop credential fields recursively, including Eagle application preferences."""
    if isinstance(value, dict):
        return {k: _public(v) for k, v in value.items()
                if (k.lower().replace('_', '') not in {'sub', 'phpsessid', 'sessionid', 'csrftoken', 'xsrf', 'xsrftoken', 'sessdata'}
                    and not any(word in k.lower().replace('_', '').replace('-', '') for word in ('cookie', 'authorization', 'token', 'apikey', 'preferences', 'password', 'secret', 'csrftoken', 'xsrf', 'sessdata')))
                or _is_safe_evo_preferences(k, v)}
    if isinstance(value, list):
        return [_public(v) for v in value]
    if isinstance(value, str):
        for key, secret in os.environ.items():
            if secret and any(word in key.lower() for word in ('token', 'password', 'secret', 'api_key', 'apikey')):
                value = value.replace(secret, '[已隐藏]')
        value = re.sub(r'(?m)^(?:#HttpOnly_)?\.?[A-Za-z0-9.-]+\t(?:TRUE|FALSE)\t[^\t\r\n]*\t(?:TRUE|FALSE)\t\d+\t[^\t\r\n]+\t[^\r\n]+', '[Netscape Cookie 已隐藏]', value)
        value = re.sub(r'(?i)\b(cookie|set-cookie)\s*:\s*[^\r\n]+', r'\1: [已隐藏]', value)
        value = re.sub(r'(?i)\b(authorization)\s*[=:]\s*(?:Bearer\s+|Basic\s+)?[^\s;,\"<>]+', r'\1=[已隐藏]', value)
        value = re.sub(r'(?i)\b(SUB|PHPSESSID|SESSDATA|csrftoken|csrf[_-]?token|xsrf[_-]?token|cookie|password|[\w-]*token|api[_-]?key|secret)\s*[=:]\s*[^\s;&,\"<>]+',
                       r'\1=[已隐藏]', value)
        value = re.sub(r'(?i)(https?://)[^/\s@]+@', r'\1[已隐藏]@', value)
        return value
    return value


def _read(path, default=None):
    return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else default


def _confined(base, *parts):
    base = base.resolve()
    path = base.joinpath(*parts).resolve()
    if not path.is_relative_to(base) or path == base:
        raise HTTPException(404, '文件不存在')
    return path


def _identifier(value):
    if not re.fullmatch(r'[\w-]+', value):
        raise HTTPException(404, '文件不存在')
    return value


def _manifests(config):
    directory = config.data_dir / 'manifests'
    values = []
    for path in directory.glob('*.json'):
        if not path.resolve().is_relative_to(directory.resolve()):
            continue
        try:
            value = _read(path)
            if isinstance(value, dict):
                values.append(value)
        except (ValueError, OSError):
            continue
    return sorted(values, key=lambda value: str(value.get('finished_at') or value.get('run_id', '')), reverse=True)


class DryRun(BaseModel):
    dry_run: bool = True


class ScheduleRequest(DryRun):
    times: str = Field(default='09:00,21:00', max_length=200)
    os: Literal['auto', 'macos', 'windows'] = 'auto'
    platforms: list[str] | None = None
    limit: int | None = Field(default=None, ge=1, le=100, strict=True)
    target_folder_id: str | None = Field(default=None, max_length=100, pattern=r'^[A-Za-z0-9_-]{0,100}$')
    query: str | None = Field(default=None, max_length=500)


class ReplayRequest(DryRun):
    limit: int = Field(default=100, ge=1, le=1000)


class SearchRequest(BaseModel):
    query: str = Field(default='', max_length=2000)
    image_path: str | None = None
    limit: int = Field(default=10, ge=1, le=100)


class EvolveRequest(DryRun):
    mode: Literal['post-run', 'weekly'] = 'post-run'
    apply_safe_updates: bool = False


class AutoRunRequest(DryRun):
    dry_run: bool = False
    platforms: list[str] = Field(default_factory=lambda: ['artstation', 'pinterest', 'x_twitter', 'pixiv', 'weibo', 'xiaohongshu'])
    query: str = Field(default='', max_length=500)
    limit: int = Field(default=10, ge=1, le=100, strict=True)
    target_folder_id: str = Field(default='', max_length=100)
    strategy: Literal['balanced', 'priority_fill'] = 'balanced'

    @field_validator('target_folder_id')
    @classmethod
    def valid_target_folder_id(cls, value: str):
        cleaned = value.strip()
        if cleaned and not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', cleaned):
            raise ValueError('指定的 Eagle 文件夹 ID 无效')
        return cleaned


class SeedActionRequest(BaseModel):
    seed_id: str = Field(min_length=1, max_length=120)
    action: Literal['boost', 'demote', 'cooldown', 'activate', 'reset']

    @field_validator('seed_id')
    @classmethod
    def valid_seed_id(cls, value: str):
        cleaned = value.strip()
        if not re.fullmatch(r'[A-Za-z0-9._:-]{1,120}', cleaned):
            raise ValueError('无效的种子 ID')
        return cleaned


class AuthStartRequest(BaseModel):
    refresh: bool = False


class AuthCookiesRequest(BaseModel):
    cookie_path: str = Field(min_length=1, max_length=4096, repr=False)

    @field_validator('cookie_path')
    @classmethod
    def valid_cookie_path(cls, value: str):
        if '\x00' in value or not value.strip():
            raise ValueError('无效的 Cookies 路径')
        return value


def _auth_platform(platform: str):
    if platform not in platform_auth.PLATFORMS:
        raise HTTPException(400, '不支持的登录平台')
    return platform


def _auth_login_platform(platform: str):
    if platform not in (*platform_auth.PLATFORMS, 'douyin'):
        raise HTTPException(400, '不支持的登录平台')
    return platform


def _auth_action(action, platform=None):
    if platform is not None:
        _auth_login_platform(platform)
    with _application() as app:
        try:
            return _public(action(app.config))
        except Exception:
            raise HTTPException(400, '登录操作未完成，请检查专用 Chrome、抖音 CLI 或有效的 Cookies 文件后重试。') from None


@router.get('/capabilities')
def capabilities(request: Request):
    return _public({'version': request.app.version, 'repo_url': platform_auth.REPO_URL,
        'platforms': platform_auth.PLATFORM_CAPABILITIES,
        'codex_auto_login_prompt': platform_auth.CODEX_AUTO_LOGIN_PROMPT,
        'fast_install_commands': platform_auth.FAST_INSTALL_COMMANDS})


@router.get('/xhs/service')
def xhs_service_status():
    with _application() as app:
        return _public(xhs_service.get_status(app.config))


@router.post('/xhs/service/install', status_code=202)
def xhs_service_install():
    with _application() as app:
        return _public(xhs_service.start_install(app.config))


@router.post('/xhs/service/start')
def xhs_service_start():
    with _application() as app:
        return _public(xhs_service.start_service(app.config))


@router.post('/xhs/service/stop')
def xhs_service_stop():
    with _application() as app:
        return _public(xhs_service.stop_service(app.config))


@router.get('/douyin/cli')
def douyin_cli_status(refresh: bool = False):
    return _public(douyin_cli.get_status(refresh=refresh))


@router.get('/auth/status')
def auth_status(refresh: bool = False):
    return _auth_action(lambda config: platform_auth.get_all_status(config, refresh=refresh))


@router.get('/platforms/status')
def platforms_status(refresh: bool = False):
    with _application() as app:
        return _public(platform_auth.platform_status_snapshot(app.config, refresh=refresh))


class DownloadPreflightRequest(BaseModel):
    model_config = {'extra': 'forbid'}
    platforms: list[Literal['pixiv', 'artstation', 'weibo', 'x_twitter', 'pinterest', 'xiaohongshu']]


@router.post('/download/preflight')
def download_preflight(body: DownloadPreflightRequest):
    if not _preflight_lock.acquire(timeout=0.1):
        raise HTTPException(503, '下载预检正在运行，请稍后重试。')
    try:
        result = _download_preflight_locked(body)
        global _preflight_snapshot
        _preflight_snapshot = result
        return result
    finally:
        _preflight_lock.release()


def _download_preflight_locked(body):
    checked_at = __import__('datetime').datetime.now().astimezone().isoformat()
    hosts = []
    pending = []
    for platform in dict.fromkeys(body.platforms):
        host = _PREFLIGHT_CANARIES[platform]
        row = {'platform': platform, 'host': host, 'resolved_class': 'unresolvable',
               'verdict': 'dns_failed', 'error_code': 'dns_unresolvable', 'http_status': None}
        pending.append((row, _preflight_pool.submit(_resolve_addresses, host, 443)))
    for row, future in pending:
        try:
            answers = future.result(timeout=4.5)
            addresses = [ipaddress.ip_address(item[4][0].split('%', 1)[0]) for item in answers]
            fake = [is_tun_fake_ip(addr) for addr in addresses]
            if fake and all(fake):
                row.update(resolved_class='fake_ip', verdict='ok_fake_ip_allowlisted', error_code=None)
            elif any(not addr.is_global for addr in addresses):
                if any(addr.is_loopback for addr in addresses):
                    klass = 'loopback'
                elif any(addr.is_link_local for addr in addresses):
                    klass = 'link_local'
                elif any(addr.is_global for addr in addresses) or any(fake):
                    klass = 'mixed'
                else:
                    klass = 'private'
                row.update(resolved_class=klass, verdict='blocked_non_public', error_code='media_host_non_public')
            else:
                row.update(resolved_class='public', verdict='ok', error_code=None)
        except FutureTimeout:
            future.cancel()
            row.update(resolved_class='unresolvable', verdict='timeout', error_code='timeout')
        except Exception:
            pass
        hosts.append(row)
    if os.environ.get('REFERENCE_HUB_FAKE_IP_POLICY', 'allowlist').strip().lower() == 'off':
        for row in hosts:
            if row['resolved_class'] == 'fake_ip':
                row.update(verdict='blocked_fake_ip', error_code='download_fake_ip_blocked')
    failed = next((row for row in hosts if row['error_code']), None)
    network_mode = ('fake_ip_tun' if any(h['resolved_class']=='fake_ip' for h in hosts) else
                    'direct' if hosts and all(h['resolved_class']=='public' for h in hosts) else 'unknown')
    return _public({'checked_at': checked_at, 'network_mode': network_mode,
                    'proxy_env_detected': bool(os.environ.get('REFERENCE_HUB_MEDIA_PROXY') or os.environ.get('HTTPS_PROXY') or os.environ.get('HTTP_PROXY')),
                    'fake_ip_policy': os.environ.get('REFERENCE_HUB_FAKE_IP_POLICY', 'allowlist'), 'hosts': hosts,
                    'summary': {'ok': failed is None, 'error_code': failed['error_code'] if failed else None,
                                'message': '下载链路预检通过' if failed is None else '部分图片主机无法通过安全预检',
                                'next_action': None if failed is None else {'kind':'network_diagnostic','label':'检查网络和 DNS','zone':'D'}}})


@router.post('/auth/{platform}/start', dependencies=[Depends(_auth_login_platform)])
def auth_start(platform: str, body: AuthStartRequest | None = None):
    if platform == 'douyin':
        return _public(douyin_cli.start_login(refresh=body.refresh if body else False))
    return _auth_action(lambda config: platform_auth.start_login(config, platform, refresh=body.refresh if body else False), platform)


@router.get('/auth/{platform}/status', dependencies=[Depends(_auth_login_platform)])
def auth_poll(platform: str):
    if platform == 'douyin':
        return _public(douyin_cli.poll_login())
    return _auth_action(lambda config: platform_auth.poll_status(config, platform), platform)


@router.post('/auth/{platform}/logout', dependencies=[Depends(_auth_login_platform)])
def auth_logout(platform: str):
    if platform == 'douyin':
        return _public(douyin_cli.logout())
    return _auth_action(lambda config: platform_auth.logout(config, platform), platform)


@router.post('/auth/{platform}/cookies', dependencies=[Depends(_auth_platform)])
def auth_cookies(platform: str, body: AuthCookiesRequest):
    return _auth_action(lambda config: platform_auth.save_cookie_file(config, platform, body.cookie_path), platform)


def schedule_status(config, eagle=None, online=False):
    schedule_config = config.pipeline['schedule']
    native = 'macos' if sys.platform == 'darwin' else 'windows' if sys.platform == 'win32' else 'unsupported'
    artifact = (Path.home() / 'Library/LaunchAgents' / (LABEL + '.plist') if native == 'macos'
                else config.data_dir / 'art-collector-task.xml' if native == 'windows' else None)
    prefs = dict(config.auto_run)
    folder_name = ''
    if prefs['target_folder_id'] and online and eagle is not None:
        try:
            folder_name = next((f.get('name', '') for f in flatten_folders(eagle.list_folders())
                                if f.get('id') == prefs['target_folder_id']), '')
        except (EagleError, OSError, ValueError):
            pass
    return {'times': [entry['time_24h'] for entry in schedule_config['cron_times']],
            'timezone': schedule_config['timezone'], 'native_os': native,
            **prefs, 'target_folder_name': folder_name,
            'installed': bool(artifact and not artifact.is_symlink() and artifact.is_file()),
            'os_health': _schedule_health_cache,
            'defaults': dict(DEFAULT_AUTO_RUN),
            'saved_at': _saved_schedule_at(config.data_dir)}


def _saved_schedule_at(data_dir):
    path = Path(data_dir) / 'schedule_override.json'
    if not path.is_file():
        return None
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).astimezone().isoformat()
    except OSError:
        return None


def _schedule_artifact(data_dir, native):
    return (Path.home() / 'Library/LaunchAgents' / (LABEL + '.plist') if native == 'macos'
            else Path(data_dir) / 'art-collector-task.xml' if native == 'windows' else None)


def _schedule_health(config, refresh=False):
    global _schedule_health_cache
    if not refresh and _schedule_health_cache is not None:
        return _schedule_health_cache
    native = 'macos' if sys.platform == 'darwin' else 'windows' if sys.platform == 'win32' else 'unsupported'
    artifact = _schedule_artifact(config.data_dir, native)
    artifact_present = bool(artifact and artifact.is_file() and not artifact.is_symlink())
    task = {'queried': False, 'exists': None, 'enabled': None, 'state': 'unknown', 'next_run_at': None,
            'last_run_at': None, 'last_result_code': None, 'last_result_meaning': None, 'error_code': None}
    if native == 'windows':
        ps = ("$t=Get-ScheduledTask -TaskName '" + LABEL + "' -ErrorAction Stop; "
              "$i=$t|Get-ScheduledTaskInfo; [pscustomobject]@{State=[string]$t.State;Enabled=[bool]$t.Settings.Enabled;"
              "NextRunTime=$(if($i.NextRunTime){$i.NextRunTime.ToString('o')}else{$null});"
              "LastRunTime=$(if($i.LastRunTime){$i.LastRunTime.ToString('o')}else{$null});"
              "LastTaskResult=$i.LastTaskResult}|ConvertTo-Json -Compress")
        try:
            result = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', ps],
                                    shell=False, capture_output=True, text=True, timeout=5,
                                    creationflags=0x08000000)
            task['queried'] = True
            if result.returncode == 0:
                raw = json.loads(result.stdout)
                task.update(exists=True, enabled=bool(raw.get('Enabled')), state=str(raw.get('State') or 'unknown'),
                            next_run_at=str(raw.get('NextRunTime')) if raw.get('NextRunTime') else None,
                            last_run_at=str(raw.get('LastRunTime')) if raw.get('LastRunTime') else None,
                            last_result_code=raw.get('LastTaskResult'))
                task['last_result_meaning'] = {0:'success', 1:'preflight_failed', 2:'pending_import',
                    3:'halted_compliance', 4:'import_verification_failed', 6:'partial_success',
                    7:'access_failed', 8:'download_failed', 9:'screening_failed',
                    10:'cancelled', 11:'already_running'}.get(task['last_result_code'], 'other')
            else:
                task.update(exists=False, error_code='task_not_found')
        except subprocess.TimeoutExpired:
            task.update(queried=True, exists=None, error_code='timeout')
        except Exception:
            task.update(queried=True, exists=None, error_code='query_failed')
    elif native == 'macos':
        uid = os.getuid() if hasattr(os, 'getuid') else 0
        try:
            result = subprocess.run(['launchctl', 'print', f'gui/{uid}/{LABEL}'], shell=False,
                                    capture_output=True, text=True, timeout=5)
            task['queried'] = True
            if result.returncode == 0:
                match = re.search(r'(?m)^\s*state\s*=\s*(\S+)', result.stdout)
                task.update(exists=True, enabled=True, state=match.group(1) if match else 'loaded')
            else:
                task.update(exists=False, error_code='task_not_found')
        except subprocess.TimeoutExpired:
            task.update(queried=True, exists=None, error_code='timeout')
        except Exception:
            task.update(queried=True, exists=None, error_code='query_failed')
    else:
        task['error_code'] = 'unsupported_os'
    business = None
    manifests = _manifests(config)
    if manifests:
        row = manifests[0]
        business = {k: row.get(k) for k in ('run_id', 'outcome', 'finished_at')}
        business['slot'] = row.get('schedule_slot')
    service_artifact = None
    if native == 'windows':
        from local_service import windows_directory
        service_artifact = windows_directory() / 'service-task.xml'
    elif native == 'macos':
        from local_service import service_paths
        service_artifact = service_paths()[0]
    service_state = 'installed' if service_artifact and service_artifact.is_file() and not service_artifact.is_symlink() else 'missing' if native in {'windows','macos'} else 'unknown'
    try:
        xhs = platform_auth.platform_status_snapshot(config).get('platforms', {}).get('xiaohongshu', {}).get('state', 'unknown')
    except Exception:
        xhs = 'unknown'
    exists = task.get('exists')
    health = ('not_installed' if not artifact_present and exists is not True else
              'unknown' if exists is None else 'failing' if exists is False or task.get('enabled') is False else
              'degraded' if not artifact_present or service_state != 'installed' or xhs not in {'logged_in','needs_login'} else
              'healthy')
    snapshot = {'native_os': native, 'artifact_present': artifact_present, 'os_task': task,
                'last_business_run': business,
                'dependencies': {'workbench_service': service_state, 'xiaohongshu': xhs},
                'health': health, 'checked_at': now()}
    with _schedule_health_lock:
        _schedule_health_cache = snapshot
    return snapshot


@router.get('/schedule/health')
def schedule_health(refresh: bool = False):
    with _application() as app:
        return _public(_schedule_health(app.config, refresh=refresh))


def _stage(id_, state, detail, error_code=None, next_action=None):
    return {'id': id_, 'state': state, 'detail': detail, 'error_code': error_code,
            'next_action': next_action, 'checked_at': now()}


@router.get('/setup/verify')
def setup_verify():
    with _application() as app:
        config = app.config
        schedule = _schedule_health_cache
        stages = [_stage('app', 'ok', '应用配置可读取'),
                  _stage('dependencies', 'ok', '后端依赖已加载')]
        service_state = (schedule or {}).get('dependencies', {}).get('workbench_service', 'unknown')
        stages.append(_stage('background_service', 'ok' if service_state == 'installed' else 'unknown',
                             '后台服务已安装' if service_state == 'installed' else '后台服务状态未知'))
        try:
            from codex_integration import codex_readiness
            codex = codex_readiness(config.root, probe=False)
            mcp_state = 'failed' if not codex.get('installed') else 'ok' if codex.get('logged_in') else 'unknown'
            mcp_detail = str(codex.get('detail') or 'Codex MCP 状态已检查')[:160]
        except Exception:
            mcp_state, mcp_detail = 'unknown', 'Codex MCP 状态暂不可确认'
        stages.append(_stage('mcp', mcp_state, mcp_detail))
        daily_state = 'unknown' if schedule is None else 'ok' if schedule.get('health') == 'healthy' else 'failed' if schedule.get('health') in {'failing','not_installed'} else 'unknown'
        stages.append(_stage('daily_task', daily_state, '系统定时任务状态已缓存' if schedule else '请运行定时任务健康检查'))
        try:
            eagle = app.eagle.healthcheck()
            eagle_state = 'ok' if eagle.get('online') else 'failed'
            eagle_detail = 'Eagle 已连接' if eagle.get('online') else 'Eagle 未连接'
        except Exception:
            eagle_state, eagle_detail = 'unknown', 'Eagle 状态暂不可确认'
        stages.append(_stage('eagle', eagle_state, eagle_detail))
        try:
            platforms = platform_auth.platform_status_snapshot(config)
            pstate = 'ok' if any(p.get('state') in {'online','logged_in','needs_login'} for p in platforms['platforms'].values()) else 'unknown'
        except Exception:
            pstate = 'unknown'
        stages.append(_stage('platforms', pstate, '平台状态已读取'))
        preflight = globals().get('_preflight_snapshot')
        dstate = 'unknown' if not preflight else 'ok' if preflight.get('summary', {}).get('ok') else 'failed'
        stages.append(_stage('download_path', dstate, '下载链路预检结果已复用' if preflight else '尚无下载链路预检结果'))
        overall = 'ready' if all(s['state'] == 'ok' for s in stages) else 'not_ready' if any(s['state'] == 'failed' for s in stages) else 'partial'
        return _public({'overall': overall, 'stages': stages})


@router.get('/status')
def status():
    with _application() as app:
        health = app.healthcheck()
        config = app.config
        evolution_dir = config.data_dir / 'evolution'
        events = evolution_dir / 'events.jsonl'
        alerts = []
        if events.is_file():
            for line in events.read_text(encoding='utf-8').splitlines():
                try:
                    event = json.loads(line)
                    if event.get('event_type') == 'drift_alert':
                        alerts.append(event['mutation']['after'])
                except (ValueError, KeyError):
                    continue
        lessons = evolution_dir / 'lessons.jsonl'
        runs = _manifests(config)
        eagle_folder_counts = {'total': 0, 'folders': []}
        if health.get('online'):
            try:
                mapping = (_read(config.data_dir / 'eagle_mapping.json', {}) or {}).get('folders', {})
                daily_fids = [mapping.get(folder['code'], folder['id']) for folder in config.folders['folders']]
                try:
                    counts = app.eagle.counts(daily_fids)
                except TypeError:
                    counts = app.eagle.counts()
                for folder in config.folders['folders']:
                    fid = mapping.get(folder['code'], folder['id'])
                    cnt = int(counts.get(fid, 0))
                    eagle_folder_counts['folders'].append({'code': folder['code'], 'id': fid, 'name': folder['name'], 'count': cnt})
                    eagle_folder_counts['total'] += cnt
            except EagleError:
                pass
        engine = EvolutionEngine(config)
        platform_snapshot = platform_auth.platform_status_snapshot(config)
        return _public({'eagle': health, 'platforms': platform_snapshot['platforms'], 'checked_at': platform_snapshot['checked_at'],
                        'eagle_folder_counts': eagle_folder_counts,
                        'pending_count': sum(e.get('status') != 'replayed_verified' for e in app.queue.entries()),
                        'schedule': schedule_status(config, app.eagle, health.get('online', False)),
                        'active_run': _active_progress(config.data_dir),
                        'runs': [{k: v for k, v in run.items() if k in ('run_id', 'status', 'outcome', 'no_new_reason', 'funnel', 'platform_breakdown', 'structured_errors', 'strategy', 'started_at', 'finished_at', 'totals')} for run in runs[:10]],
                        'evolution': {'overrides': engine.status()['overrides'], 'alerts': alerts[-20:],
                                      'lessons_count': sum(bool(line.strip()) for line in lessons.read_text(encoding='utf-8').splitlines()) if lessons.is_file() else 0},
                        'observatory': engine.build_observatory(app.storage)})


@router.post('/init-eagle')
def init_eagle(body: DryRun):
    with _application() as app:
        return _public(app.init_eagle(dry_run=body.dry_run))


@router.post('/schedule')
def configure_schedule(body: ScheduleRequest):
    with _application() as app:
        return _public(schedule(app.config.root / 'config/pipeline.json', body.times,
                                os_name=body.os, dry_run=body.dry_run,
                                data_dir=app.config.data_dir, root=app.config.root,
                                platforms=body.platforms, limit=body.limit, target_folder_id=body.target_folder_id, query=body.query))


@router.post('/replay-pending')
def replay_pending(body: ReplayRequest):
    with _application() as app:
        return _public(app.replay_pending(limit=body.limit, dry_run=body.dry_run))


@router.post('/search')
def search(body: SearchRequest):
    with _application() as app:
        image = None
        if body.image_path:
            image = _confined(app.config.data_dir / 'staging', body.image_path)
            if not image.is_file():
                raise HTTPException(404, '参考图片不存在')
        results = app.search_index.search(body.query, image_path=image, limit=body.limit)
        for item in results:
            local = item.get('local_path')
            item.pop('preview_url', None)
            if local:
                base = (app.config.data_dir / 'staging').resolve()
                path = Path(local).resolve()
                if path.is_relative_to(base) and len(path.relative_to(base).parts) == 2:
                    run, filename = path.relative_to(base).parts
                    item['preview_url'] = '/api/art-collector/files/' + quote(run, safe='') + '/' + quote(filename, safe='')
        return _public({'backend': 'sqlite-fts5-hybrid' if app.search_index.fts else 'sqlite-hybrid', 'results': results})


@router.get('/runs')
def runs():
    with _application() as app:
        return _public({'runs': _manifests(app.config)})


@router.get('/runs/{run_id}')
def run_detail(run_id: str):
    with _application() as app:
        path = _confined(app.config.data_dir / 'manifests', _identifier(run_id) + '.json')
        if not path.is_file():
            raise HTTPException(404, '运行记录不存在')
        return _public(_read(path))


@router.get('/files/{run_id}/{filename}')
def staged_file(run_id: str, filename: str):
    with _application() as app:
        staging = app.config.data_dir / 'staging'
        directory = _confined(staging, _identifier(run_id))
        if Path(filename).name != filename or '\\' in filename:
            raise HTTPException(404, '文件不存在')
        path = _confined(directory, filename)
        media = mimetypes.guess_type(path.name)[0] or ''
        if not path.is_file() or media not in {'image/png', 'image/jpeg', 'image/webp', 'image/gif', 'image/avif'}:
            raise HTTPException(404, '图片不存在')
        return FileResponse(path, media_type=media)


@router.post('/evolve')
def evolve(body: EvolveRequest):
    with _application() as app:
        engine = EvolutionEngine(app.config)
        items = app.eagle.list_items()
        query_stats, metrics = engine.collect_run_signals(app.storage, items)
        result = engine.run(items, query_stats=query_stats, metrics=metrics, apply=body.apply_safe_updates, dry_run=body.dry_run)
        return _public({'mode': body.mode, **result, 'observatory': engine.build_observatory(app.storage, eagle_items=items)})


@router.get('/evolution/observatory')
def evolution_observatory():
    with _application() as app:
        return _public(EvolutionEngine(app.config).build_observatory(app.storage))


@router.post('/evolution/seed')
def evolution_seed(body: SeedActionRequest):
    with _application() as app:
        engine = EvolutionEngine(app.config)
        result = engine.mutate_seed(body.seed_id, body.action)
        return _public({**result, 'observatory': engine.build_observatory(app.storage)})


@router.post('/evolution/preferences/clear')
def evolution_clear_preferences():
    with _application() as app:
        return _public(EvolutionEngine(app.config).clear_preferences())


@router.post('/auto-run')
def auto_run(body: AutoRunRequest):
    with _application() as app:
        try:
            result = app.auto_run(platforms=body.platforms, query=body.query, limit=body.limit, slot='manual', dry_run=body.dry_run,
                                  target_folder_id=body.target_folder_id, strategy=body.strategy)
        except AlreadyRunningError:
            active = _active_progress(app.config.data_dir, small=True)
            return JSONResponse(status_code=409, content=_public({'detail': '已有自动采集任务正在运行',
                'error': {'error_code':'already_running','failed_stage':'preflight','platform':None,
                          'message':'已有自动采集任务正在运行','recoverable':True,'retryable':True,
                          'next_action':{'kind':'none','label':'等待当前任务结束','zone':'A'},'count':1,
                          'run_id':None}, 'active_run_id': active.get('run_id') if active else None}))
        base = (app.config.data_dir / 'staging').resolve()
        for item in result.get('imported_items', []):
            local = item.pop('local_path', None)
            if local:
                path = Path(local).resolve()
                if path.is_relative_to(base) and len(path.relative_to(base).parts) == 2:
                    run, filename = path.relative_to(base).parts
                    item['preview_url'] = '/api/art-collector/files/' + quote(run, safe='') + '/' + quote(filename, safe='')
        return _public(result)


def _progress_path(data_dir, run_id):
    return Path(data_dir) / 'runs' / (run_id + '.progress.json')


def _progress_read(data_dir, run_id):
    path = _progress_path(data_dir, run_id)
    try:
        value = _read(path)
    except (OSError, ValueError):
        return None
    if not isinstance(value, dict):
        return None
    state = value.get('state')
    updated = value.get('updated_at')
    if state not in {'completed','failed','cancelled','interrupted'} and updated:
        try:
            stamp = datetime.fromisoformat(updated)
            stale = (datetime.now(stamp.tzinfo or timezone.utc) - stamp).total_seconds() > 120
        except (TypeError, ValueError):
            stale = False
        if stale:
            lock_path = Path(data_dir) / '.auto_run.lock'
            locked = False
            if lock_path.is_file():
                stream = lock_path.open('a+b')
                try:
                    lock_file(stream, blocking=False)
                except (BlockingIOError, OSError):
                    locked = True
                else:
                    unlock_file(stream)
                finally:
                    stream.close()
            if not locked:
                value['state'] = 'interrupted'
                value['stage'] = value.get('stage') or 'report'
    return value


def _active_progress(data_dir, small=False):
    directory = Path(data_dir) / 'runs'
    values = []
    for path in directory.glob('*.progress.json') if directory.is_dir() else ():
        run_id = path.name[:-len('.progress.json')]
        if not re.fullmatch(r'[\w-]+', run_id):
            continue
        row = _progress_read(data_dir, run_id)
        if row and row.get('state') in {'queued','running'}:
            values.append(row)
    if not values:
        return None
    value = max(values, key=lambda row: str(row.get('updated_at') or ''))
    if small:
        return {k: value.get(k) for k in ('run_id','state','stage','current_platform','funnel','platform_breakdown','started_at','updated_at','finished_at','cancel_requested')}
    return value


_progress_lock = threading.Lock()


def _update_progress(data_dir, run_id, updates):
    with _progress_lock:
        path = _progress_path(data_dir, run_id)
        old = _read(path, {}) or {}
        old.update(updates)
        old['run_id'] = run_id
        old['updated_at'] = now()
        atomic_json(path, old)
        return old


@router.post('/auto-run/start', status_code=202)
def auto_run_start(body: AutoRunRequest):
    # The reservation is held before returning 202 and transferred to the worker.
    app = _get_app()
    guard = FileLock(app.config.data_dir / '.auto_run.lock')
    try:
        guard.__enter__()
    except RuntimeError:
        active = _active_progress(app.config.data_dir, small=True)
        app.close(); app.eagle.client.close()
        return JSONResponse(status_code=409, content=_public({'detail':'已有自动采集任务正在运行',
            'error': {'error_code':'already_running','failed_stage':'preflight','platform':None,
                      'message':'已有自动采集任务正在运行','recoverable':True,'retryable':True,
                      'next_action':{'kind':'none','label':'等待当前任务结束','zone':'A'},'count':1,
                      'run_id':None}, 'active_run_id': active.get('run_id') if active else None}))
    config = app.config
    app.close(); app.eagle.client.close()
    run_id = new_run_id()
    started = now()
    _run_events[run_id] = threading.Event()
    base = {'run_id':run_id,'state':'queued','stage':'replay','current_platform':None,
            'funnel':{'discovered':0,'downloaded':0,'inspected':0,'passed':0,'imported_verified':0,
                      'deduped_known':0,'pending_import':0,'replayed_from_pending':0},
            'platform_breakdown':[],'started_at':started,'updated_at':started,'finished_at':None,
            'cancel_requested':False,'result':None}
    atomic_json(_progress_path(config.data_dir, run_id), base)
    heartbeat_lock = threading.Lock()
    def update(delta):
        with heartbeat_lock:
            _update_progress(config.data_dir, run_id, delta)
    def worker():
        result = None
        terminal = 'completed'
        try:
            own_app = _get_app(config.data_dir)
            try:
                update({'state':'running','stage':'replay'})
                result = own_app.auto_run(platforms=body.platforms, query=body.query, limit=body.limit,
                    slot='manual', dry_run=body.dry_run, target_folder_id=body.target_folder_id,
                    strategy=body.strategy, run_id=run_id, cancel_event=_run_events[run_id],
                    progress_callback=update, _lock_acquired=True)
                base_dir = (own_app.config.data_dir / 'staging').resolve()
                for item in result.get('imported_items', []):
                    local = item.pop('local_path', None)
                    if local:
                        target = Path(local).resolve()
                        if target.is_relative_to(base_dir) and len(target.relative_to(base_dir).parts) == 2:
                            run, filename = target.relative_to(base_dir).parts
                            item['preview_url'] = '/api/art-collector/files/' + quote(run, safe='') + '/' + quote(filename, safe='')
                result = _public(result)
            finally:
                own_app.close(); own_app.eagle.client.close()
        except RunCancelled:
            terminal = 'cancelled'
            result = {'run_id':run_id,'outcome':'cancelled','status':'aborted_error'}
        except Exception:
            terminal = 'failed'
            result = {'run_id':run_id,'outcome':'error','status':'aborted_error',
                      'structured_errors':[{'error_code':'internal_error','failed_stage':'report','platform':None,
                          'message':'自动采集未能完成，请查看本机运行日志','recoverable':True,'retryable':True,
                          'next_action':{'kind':'retry','label':'检查本机服务后重试','zone':'C'},'count':1,'run_id':run_id}]}
        finally:
            progress = _progress_read(config.data_dir, run_id) or base
            update({'state':terminal,'stage':'report','finished_at':now(),'current_platform':None,
                    'result':result,'funnel':(result or {}).get('funnel', progress.get('funnel')),
                    'platform_breakdown':(result or {}).get('platform_breakdown', progress.get('platform_breakdown'))})
            _run_events.pop(run_id, None)
            _run_threads.pop(run_id, None)
            guard.__exit__(None, None, None)
    thread = threading.Thread(target=worker, name='auto-run-worker', daemon=True)
    _run_threads[run_id] = thread
    thread.start()
    return {'run_id':run_id,'state':'queued','poll_url':f'/api/art-collector/auto-run/{run_id}'}


@router.get('/auto-run/active')
def auto_run_active():
    app = _get_app()
    try:
        return _public(_active_progress(app.config.data_dir, small=True))
    finally:
        app.close(); app.eagle.client.close()


@router.get('/auto-run/{run_id}')
def auto_run_progress(run_id: str):
    app = _get_app()
    try:
        run_id = _identifier(run_id)
        value = _progress_read(app.config.data_dir, run_id)
        if value is None:
            raise HTTPException(404, '自动采集任务不存在')
        keys = ('run_id','state','stage','current_platform','funnel','platform_breakdown','started_at','updated_at','finished_at','cancel_requested','result')
        return _public({k:value.get(k) for k in keys})
    finally:
        app.close(); app.eagle.client.close()


@router.post('/auto-run/{run_id}/cancel')
def auto_run_cancel(run_id: str):
    app = _get_app()
    try:
        run_id = _identifier(run_id)
        value = _progress_read(app.config.data_dir, run_id)
        if value is None:
            raise HTTPException(404, '自动采集任务不存在')
        if value.get('state') not in {'queued','running'}:
            return _public(value)
        updated = _update_progress(app.config.data_dir, run_id, {'cancel_requested':True})
        event = _run_events.get(run_id)
        if event:
            event.set()
        return _public(updated)
    finally:
        app.close(); app.eagle.client.close()
