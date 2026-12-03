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

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator

from art_collector.config import Config
from art_collector.eagle_client import EagleError, flatten_folders
from art_collector.evolution_engine import EvolutionEngine
from art_collector.service import Application
from art_collector.scheduler import schedule, LABEL
from art_collector import platform_auth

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


def _auth_action(action, platform=None):
    if platform is not None:
        _auth_platform(platform)
    with _application() as app:
        try:
            return _public(action(app.config))
        except Exception:
            raise HTTPException(400, '登录操作未完成，请检查专用 Chrome 或有效的 Cookies 文件后重试。') from None


@router.get('/auth/status')
def auth_status():
    return _auth_action(platform_auth.get_all_status)


@router.post('/auth/{platform}/start', dependencies=[Depends(_auth_platform)])
def auth_start(platform: str, body: AuthStartRequest | None = None):
    return _auth_action(lambda config: platform_auth.start_login(config, platform, refresh=body.refresh if body else False), platform)


@router.get('/auth/{platform}/status', dependencies=[Depends(_auth_platform)])
def auth_poll(platform: str):
    return _auth_action(lambda config: platform_auth.poll_status(config, platform), platform)


@router.post('/auth/{platform}/logout', dependencies=[Depends(_auth_platform)])
def auth_logout(platform: str):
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
            'installed': bool(artifact and not artifact.is_symlink() and artifact.is_file())}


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
                counts = app.eagle.counts()
                mapping = (_read(config.data_dir / 'eagle_mapping.json', {}) or {}).get('folders', {})
                for folder in config.folders['folders']:
                    fid = mapping.get(folder['code'], folder['id'])
                    cnt = int(counts.get(fid, 0))
                    eagle_folder_counts['folders'].append({'code': folder['code'], 'id': fid, 'name': folder['name'], 'count': cnt})
                    eagle_folder_counts['total'] += cnt
            except EagleError:
                pass
        engine = EvolutionEngine(config)
        return _public({'eagle': health,
                        'eagle_folder_counts': eagle_folder_counts,
                        'pending_count': sum(e.get('status') != 'replayed_verified' for e in app.queue.entries()),
                        'schedule': schedule_status(config, app.eagle, health.get('online', False)),
                        'runs': [{k: v for k, v in run.items() if k in ('run_id', 'status', 'started_at', 'finished_at', 'totals')} for run in runs[:10]],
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
        result = app.auto_run(platforms=body.platforms, query=body.query, limit=body.limit, slot='manual', dry_run=body.dry_run,
                              target_folder_id=body.target_folder_id)
        base = (app.config.data_dir / 'staging').resolve()
        for item in result.get('imported_items', []):
            local = item.pop('local_path', None)
            if local:
                path = Path(local).resolve()
                if path.is_relative_to(base) and len(path.relative_to(base).parts) == 2:
                    run, filename = path.relative_to(base).parts
                    item['preview_url'] = '/api/art-collector/files/' + quote(run, safe='') + '/' + quote(filename, safe='')
        return _public(result)
