"""Ephemeral, bounded idea previews, independent of collection and Eagle jobs."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
import tempfile
import threading
import time
from typing import Annotated, Literal
import uuid

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from ai_engine import AIError, AICancelled

router = APIRouter()
EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix='idea-optimizer')
LOCK = threading.RLock()
TASKS: dict[str, dict] = {}
CONTROLS: dict[str, dict] = {}
TTL = 3600
MAX_PENDING = 4
MAX_HISTORY = 50
Source = Literal['pinterest', 'huaban', 'artstation', 'behance', 'x', 'pixiv']
Focus = Literal['layout', 'color', 'typography', 'texture', 'subject', 'composition']
Keyword = Annotated[str, Field(min_length=1, max_length=120)]


def optimize_idea(*args, **kwargs):
    from idea_optimizer import optimize_idea as run
    return run(*args, **kwargs)


class IdeaPlan(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    optimized_text: str = Field(min_length=1, max_length=200)
    keywords: list[Keyword] = Field(min_length=2, max_length=10)
    sources: list[Source] = Field(min_length=1, max_length=6)
    must_have: str = Field(max_length=1200)
    exclude: str = Field(max_length=1200)
    focus: list[Focus] = Field(min_length=1, max_length=6)
    explanation: str = Field(min_length=1, max_length=1000)
    assumptions: list[Annotated[str, Field(min_length=1, max_length=200)]] = Field(max_length=3)


class IdeaRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    text: str = Field(min_length=1, max_length=5000)
    ai_mode: Literal['api', 'codex'] = 'api'
    sources: list[Source] = Field(default_factory=lambda: ['pinterest', 'behance'], max_length=6)
    keywords: list[Annotated[str, Field(min_length=1, max_length=200)]] = Field(default_factory=list, max_length=12)
    must_have: str = Field(default='', max_length=1200)
    exclude: str = Field(default='', max_length=1200)
    focus: list[Focus] = Field(default_factory=list, max_length=6)
    source_urls: list[Annotated[str, Field(min_length=1, max_length=2000)]] = Field(default_factory=list, max_length=10)
    previous_plan: IdeaPlan | None = None
    instruction: str = Field(default='', max_length=1000)

    @field_validator('source_urls')
    @classmethod
    def valid_links(cls, values):
        from collectors import source_url_type
        if any(not source_url_type(url) for url in values):
            raise ValueError('请提供支持的作者、作品或画板链接')
        return list(dict.fromkeys(values))


def _api_config():
    import api_settings
    return api_settings.resolved_config()


def _check_provider(mode):
    if mode == 'codex':
        from ai_engine import ai_status
        status = ai_status()
    else:
        from model_api import status as api_status
        try:
            status = api_status(_api_config())
        except (ValueError, OSError, TypeError):
            raise HTTPException(400, '模型 API 配置无法读取，请在模型设置中检查并保存') from None
    if not status.get('available'):
        raise HTTPException(400, status.get('detail') or '所选模型尚不可用，请检查配置')


def _prune():
    cutoff = time.time() - TTL
    for key, task in list(TASKS.items()):
        if key not in CONTROLS and task['updated_at'] < cutoff:
            TASKS.pop(key, None)
    terminal = sorted((item for item in TASKS.values() if item['id'] not in CONTROLS), key=lambda item: item['updated_at'])
    for item in terminal[:max(0, len(TASKS) - MAX_HISTORY)]:
        TASKS.pop(item['id'], None)


def _public(task):
    return deepcopy({key: task[key] for key in ('id', 'status', 'ai_mode', 'result', 'error', 'ai_request_count')})


def _get(ident):
    _prune()
    task = TASKS.get(ident)
    if task is None:
        raise HTTPException(404, '优化预览已过期或不存在，请重新优化')
    return task


def _run(ident: str, body: IdeaRequest):
    with LOCK:
        task = TASKS.get(ident)
        control = CONTROLS.get(ident)
        if not task or not control or task['status'] == 'cancelled':
            CONTROLS.pop(ident, None)
            return
        event = control['event']
        task.update(status='running', updated_at=time.time())
    config = None
    def counted():
        with LOCK:
            task['ai_request_count'] += 1
    try:
        if body.ai_mode == 'api':
            config = _api_config()
        with tempfile.TemporaryDirectory(prefix='reference-idea-') as directory:
            values = body.model_dump(exclude={'ai_mode'})
            text = values.pop('text')
            plan = optimize_idea(text, Path(directory), mode=body.ai_mode, api_config=config,
                                 cancel_event=event, on_request=counted, **values)
            result = IdeaPlan.model_validate(plan).model_dump()
            # A model suggestion cannot invalidate the user's exact source links.
            from collectors import source_url_type
            for link in body.source_urls:
                source = source_url_type(link)
                if source not in result['sources']:
                    result['sources'].append(source)
        with LOCK:
            if not event.is_set():
                task.update(status='complete', result=result)
    except Exception as exc:
        with LOCK:
            if not event.is_set():
                if isinstance(exc, AICancelled):
                    task.update(status='cancelled', error='已停止优化')
                else:
                    message = str(exc) if isinstance(exc, AIError) else '想法优化未完成，请检查所选模型后重试'
                    secret = (config or {}).get('api_key', '')
                    if secret:
                        message = message.replace(secret, '[已隐藏]')
                    task.update(status='failed', error=message[:400], result=None)
    finally:
        with LOCK:
            if event.is_set():
                task.update(status='cancelled', result=None, error='已停止优化')
            task['updated_at'] = time.time()
            CONTROLS.pop(ident, None)
            _prune()


@router.post('/api/idea-optimizations')
def create_idea(body: IdeaRequest):
    _check_provider(body.ai_mode)
    with LOCK:
        _prune()
        if len(CONTROLS) >= MAX_PENDING:
            raise HTTPException(429, '已有优化正在进行，请等待完成或停止后重试')
        ident = uuid.uuid4().hex
        task = {'id': ident, 'status': 'queued', 'ai_mode': body.ai_mode, 'result': None,
                'error': '', 'ai_request_count': 0, 'updated_at': time.time()}
        TASKS[ident] = task
        CONTROLS[ident] = {'event': threading.Event(), 'future': None}
        try:
            future = EXECUTOR.submit(_run, ident, body)
        except Exception:
            TASKS.pop(ident, None); CONTROLS.pop(ident, None)
            raise HTTPException(503, '优化服务暂不可用，请稍后重试') from None
        if ident in CONTROLS:
            CONTROLS[ident]['future'] = future
        return _public(task)


@router.get('/api/idea-optimizations/{ident}')
def get_idea(ident: str):
    with LOCK:
        return _public(_get(ident))


@router.post('/api/idea-optimizations/{ident}/cancel')
def cancel_idea(ident: str):
    with LOCK:
        task = _get(ident)
        control = CONTROLS.get(ident)
        if control:
            control['event'].set()
            task.update(status='cancelled', result=None, error='已停止优化', updated_at=time.time())
            future = control.get('future')
            if future and future.cancel():
                CONTROLS.pop(ident, None)
        return _public(task)
