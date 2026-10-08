"""Local visual reference collection, persistent jobs, and browsing API."""
from __future__ import annotations

import concurrent.futures
import hashlib
import html
import io
import ipaddress
import json
import math
import os
import socket
import re
import threading
import time
import uuid
import zipfile
from collections import deque
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps
from pydantic import BaseModel, Field, PrivateAttr, field_validator

ROOT = Path(__file__).resolve().parent
DATA = Path(os.getenv("REFERENCE_HUB_DATA", str(ROOT / "data"))).resolve()
DATA.mkdir(parents=True, exist_ok=True)
LOCK = threading.RLock()
QUEUE = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="reference-job")
EAGLE_QUEUE = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="eagle-import")
CANCEL: dict[str, threading.Event] = {}
ACTIVE = {"queued", "planning", "searching", "downloading", "classifying", "syncing"}
SOURCES = {
    "pinterest": {"label": "Pinterest", "detail": "关键词搜图；必要时提供登录态文件"},
    "huaban": {"label": "花瓣", "detail": "实验支持；当前图片下载受限"},
    "artstation": {"label": "ArtStation", "detail": "英文关键词搜作品；详情受限时保留封面"},
    "behance": {"label": "Behance", "detail": "补充指定作品链接（实验支持）"},
}
MAX_BYTES = 20 * 1024 * 1024
Image.MAX_IMAGE_PIXELS = 64_000_000


def now() -> str:
    return datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")


def job_dir(job_id: str) -> Path:
    if not (len(job_id) == 32 and all(c in "0123456789abcdef" for c in job_id)):
        raise HTTPException(404, "参考集不存在")
    return DATA / job_id


def read_job(job_id: str) -> dict:
    with LOCK:
        try:
            return json.loads((job_dir(job_id) / "job.json").read_text())
        except FileNotFoundError:
            raise HTTPException(404, "参考集不存在") from None


def write_job(job: dict) -> None:
    with LOCK:
        directory = job_dir(job["id"])
        directory.mkdir(parents=True, exist_ok=True)
        job["updated_at"] = now()
        tmp = directory / "job.json.tmp"
        tmp.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(directory / "job.json")


def public_job(job: dict) -> dict:
    result = dict(job)
    result.pop('eagle_library_path', None)
    result["items"] = [{k: v for k, v in item.items() if k != "local_path"} for item in job.get("items", [])]
    return result


def progress(job: dict, status: str, message: str, done: int = 0, total: int = 0) -> None:
    job["status"] = status
    job["progress"] = {"message": message, "done": done, "total": total}
    write_job(job)


def check_public_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("图片地址格式不支持")
    if parsed.port not in {None, 80, 443}:
        raise ValueError("图片地址端口不支持")
    for address in socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)):
        if not ipaddress.ip_address(address[4][0]).is_global:
            raise ValueError("图片地址不是公开网络地址")


def image_hash(image: Image.Image) -> int:
    gray = ImageOps.exif_transpose(image).convert("L").resize((9, 8))
    pixels = list(gray.get_flattened_data())
    value = 0
    for y in range(8):
        for x in range(8):
            value = (value << 1) | (pixels[y * 9 + x] > pixels[y * 9 + x + 1])
    return int(value)


def download_image(candidate, directory: Path, client: httpx.Client) -> dict:
    url = candidate.image_url
    content = bytearray()
    for _ in range(4):
        check_public_url(url)
        with client.stream("GET", url, headers={"Referer": candidate.source_url or url}) as response:
            if response.is_redirect:
                url = urljoin(url, response.headers.get("location", ""))
                continue
            response.raise_for_status()
            if int(response.headers.get("content-length", "0") or 0) > MAX_BYTES:
                raise ValueError("图片超过 20MB")
            for chunk in response.iter_bytes():
                content.extend(chunk)
                if len(content) > MAX_BYTES:
                    raise ValueError("图片超过 20MB")
            break
    else:
        raise ValueError("图片地址重定向次数过多")
    with Image.open(io.BytesIO(content)) as img:
        img.load()
        if img.width * img.height > 40_000_000:
            raise ValueError("图片像素超过 4000 万")
        if min(img.size) < 160:
            raise ValueError("图片尺寸太小")
        width, height = img.size
        dhash = image_hash(img)
        visual_fingerprint = list(ImageOps.exif_transpose(img).convert("RGB").resize((8, 8)).tobytes())
        extension = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp", "GIF": ".gif"}.get(img.format)
        if not extension:
            raise ValueError("图片格式不支持")
        digest = hashlib.sha256(content).hexdigest()
        item_id = digest[:16]
        filename = item_id + extension
        (directory / "images").mkdir(exist_ok=True)
        (directory / "thumbnails").mkdir(exist_ok=True)
        local_path = directory / "images" / filename
        thumb_path = directory / "thumbnails" / (item_id + ".jpg")
        local_path.write_bytes(content)
        thumbnail = ImageOps.exif_transpose(img).convert("RGB")
        thumbnail.thumbnail((900, 900))
        thumbnail.save(thumb_path, quality=88)
    return {
        "id": item_id, "source": candidate.source, "title": candidate.title or "未命名参考图",
        "source_url": candidate.source_url, "image_url": candidate.image_url, "author": candidate.author,
        "width": width, "height": height, "sha256": digest, "dhash": f"{dhash:016x}",
        "visual_fingerprint": visual_fingerprint,
        "filename": filename, "local_path": str(local_path),
        "local_url": f"/api/jobs/{directory.name}/files/images/{filename}",
        "thumbnail_url": f"/api/jobs/{directory.name}/files/thumbnails/{item_id}.jpg",
        "category": "待分类", "tags": [], "palette": [], "reason": "", "score": None,
        "starred": False, "analysis_status": "pending", "duplicate_sources": [],
    }


def find_duplicate(item: dict, items: list[dict]) -> dict | None:
    # Compare only images with similar aspect ratios; flat graphics otherwise collide easily.
    ratio = item["width"] / item["height"]
    for existing in items:
        if item["sha256"] == existing["sha256"]:
            return existing
        other_ratio = existing["width"] / existing["height"]
        if abs(math.log(ratio / other_ratio)) < 0.03:
            distance = (int(item["dhash"], 16) ^ int(existing["dhash"], 16)).bit_count()
            left, right = item.get("visual_fingerprint", []), existing.get("visual_fingerprint", [])
            color_distance = math.sqrt(sum((a - b) ** 2 for a, b in zip(left, right)) / len(left)) if len(left) == len(right) and left else 255
            if distance <= 2 and color_distance <= 18:
                return existing
    return None


class NewJob(BaseModel):
    brief: str = Field(min_length=2, max_length=6000)
    keywords: list[str] = Field(default_factory=list, max_length=12)
    sources: list[str] = Field(default_factory=lambda: ["pinterest", "artstation"], min_length=1, max_length=4)
    limit: int = Field(default=24, ge=1, le=60)
    ai_mode: str = "api"
    source_urls: list[str] = Field(default_factory=list, max_length=10)
    pinterest_cookies: str = ""
    eagle_import: bool = True
    eagle_folder_name: str = Field(default="", max_length=150)
    eagle_folder_id: str = Field(default="", max_length=100)
    eagle_subfolder_id: str = Field(default="", max_length=100)
    eagle_library_key: str = Field(default="", max_length=100)
    _eagle_library_path: str = PrivateAttr(default="")

    @field_validator("sources")
    @classmethod
    def valid_sources(cls, value):
        if any(source not in SOURCES for source in value):
            raise ValueError("图源不支持")
        return list(dict.fromkeys(value))

    @field_validator("ai_mode")
    @classmethod
    def valid_mode(cls, value):
        if value not in {"api", "codex", "none"}:
            raise ValueError("AI 模式不支持")
        return value

    @field_validator("keywords")
    @classmethod
    def clean_keywords(cls, value):
        if any(len(word) > 200 for word in value):
            raise ValueError("搜索词太长")
        return [word.strip() for word in value if word.strip()]


def make_job(request: NewJob) -> dict:
    if request.eagle_subfolder_id and not request.eagle_folder_id:
        raise HTTPException(400, '选择子合集时，请先选择所属合集')
    if request.eagle_import and (request.eagle_folder_id or request.eagle_library_key):
        request._eagle_library_path = resolve_eagle_target(
            request.eagle_folder_id, request.eagle_subfolder_id, request.eagle_library_key)['library_path']
    job = {
        "id": uuid.uuid4().hex, "brief": request.brief.strip(), "sources": request.sources,
        "owner_pid": os.getpid(),
        "limit": request.limit, "ai_mode": request.ai_mode, "created_at": now(),
        "status": "queued", "progress": {"message": "已排队", "done": 0, "total": request.limit},
        "warnings": [], "items": [], "plan": {}, "source_results": {}, "duplicate_count": 0,
        "eagle_import": request.eagle_import, "eagle_folder_name": request.eagle_folder_name,
        "eagle_folder_id": request.eagle_folder_id, "eagle_subfolder_id": request.eagle_subfolder_id,
        "eagle_library_key": request.eagle_library_key, "eagle_library_path": request._eagle_library_path,
        "eagle": {"status": "waiting" if request.eagle_import else "disabled", "message": "搜集完成后导入 Eagle" if request.eagle_import else "自动导入已关闭"},
        "ai_request_count": 0,
    }
    write_job(job)
    CANCEL[job["id"]] = threading.Event()
    return job


def execute_job(job_id: str, request: NewJob) -> dict:
    from collectors import search_source
    from ai_engine import plan_brief, classify_images

    event = CANCEL.setdefault(job_id, threading.Event())
    job = read_job(job_id)
    directory = job_dir(job_id)
    try:
        model_kwargs = {}
        if request.ai_mode == "api":
            import api_settings
            from model_api import plan_brief, classify_images
            api_config = api_settings.resolved_config()
            job['ai_model'] = api_config['model']
            def count_request(*args, **kwargs):
                job['ai_request_count'] += 1
                write_job(job)
            model_kwargs = {'api_config': api_config, 'on_request': count_request}
        if event.is_set():
            raise InterruptedError()
        if request.ai_mode in {"codex", "api"}:
            progress(job, "planning", "AI 正在拆解需求和搜索方向")
            try:
                job["plan"] = plan_brief(request.brief, request.sources, request.limit, directory / "ai", cancel_event=event, **model_kwargs)
            except Exception as exc:
                if event.is_set():
                    raise InterruptedError() from exc
                job["warnings"].append("AI 需求分析未完成：" + str(exc)[:300])
                job["plan"] = {"keywords": request.keywords or [request.brief], "categories": ["待分类"], "intent": request.brief}
        else:
            job["plan"] = {"keywords": request.keywords or [request.brief], "categories": ["待分类"], "intent": request.brief}
        # Explicit search words augment AI's suggestions without silently changing the brief.
        keywords = list(dict.fromkeys(request.keywords + job["plan"].get("keywords", [])))[:8]
        job["plan"]["keywords"] = keywords
        progress(job, "searching", "正在搜索各个平台的参考图", 0, len(request.sources))
        groups = {}
        per_source = max(3, math.ceil(request.limit / len(request.sources)) * 3)
        settings = {"source_urls": request.source_urls}
        cookie_path = request.pinterest_cookies or os.getenv("PINTEREST_COOKIES", "")
        if cookie_path:
            settings["pinterest_cookies"] = cookie_path
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            tasks = {pool.submit(search_source, source, keywords, per_source, settings): source for source in request.sources}
            for future in concurrent.futures.as_completed(tasks):
                source = tasks[future]
                try:
                    groups[source] = deque(future.result())
                    job["source_results"][source] = {"status": "ok", "found": len(groups[source])}
                    if not groups[source]:
                        job["warnings"].append(SOURCES[source]["label"] + " 没有返回候选图")
                except Exception as exc:
                    message = str(exc)[:300]
                    groups[source] = deque()
                    job["source_results"][source] = {"status": "failed", "found": 0, "message": message}
                    job["warnings"].append(SOURCES[source]["label"] + "：" + message)
                progress(job, "searching", f"已检查 {len(groups)}/{len(request.sources)} 个图源", len(groups), len(request.sources))
        if event.is_set():
            raise InterruptedError()
        candidates = []
        while any(groups.values()):
            for source in request.sources:
                if groups.get(source):
                    candidates.append(groups[source].popleft())
        if not candidates:
            raise RuntimeError("图源没有返回可下载图片。查看各平台提示，连接 Pinterest 后可重新采集。")
        progress(job, "downloading", "正在下载、检查尺寸并去重", 0, request.limit)
        failed_downloads = 0
        download_errors = {}
        seen_urls = set()
        with httpx.Client(timeout=httpx.Timeout(18, connect=10), follow_redirects=False,
                          headers={"User-Agent": "Mozilla/5.0"}) as client:
            for candidate in candidates:
                if event.is_set():
                    raise InterruptedError()
                if len(job["items"]) >= request.limit:
                    break
                if candidate.image_url in seen_urls:
                    continue
                seen_urls.add(candidate.image_url)
                try:
                    item = download_image(candidate, directory, client)
                    duplicate = find_duplicate(item, job["items"])
                    if duplicate:
                        duplicate["duplicate_sources"].append({"source": candidate.source, "source_url": candidate.source_url})
                        # Exact duplicates use the same filename: retain the original file.
                        if item["id"] != duplicate["id"]:
                            Path(item["local_path"]).unlink(missing_ok=True)
                            (directory / "thumbnails" / (item["id"] + ".jpg")).unlink(missing_ok=True)
                        job["duplicate_count"] += 1
                    else:
                        job["items"].append(item)
                except Exception as exc:
                    failed_downloads += 1
                    if isinstance(exc, httpx.HTTPStatusError):
                        reason = f"图片服务器返回 HTTP {exc.response.status_code}"
                    elif isinstance(exc, ValueError):
                        reason = str(exc)[:100]
                    else:
                        reason = "网络或图片检查失败"
                    failure = download_errors.setdefault(candidate.source, {"count": 0, "reasons": []})
                    failure["count"] += 1
                    if reason not in failure["reasons"]:
                        failure["reasons"].append(reason)
                progress(job, "downloading", f"已保存 {len(job['items'])} 张，去重 {job['duplicate_count']} 张", len(job["items"]), request.limit)
        if failed_downloads:
            for source, failure in download_errors.items():
                reasons = "、".join(failure["reasons"][:3])
                job["warnings"].append(f"{SOURCES[source]['label']}：{failure['count']} 张候选图下载失败（{reasons}），已跳过")
        for source in request.sources:
            job['source_results'].setdefault(source, {})['downloaded'] = sum(item['source'] == source for item in job['items'])
        if not job["items"]:
            raise RuntimeError("找到了候选图，但图片下载均未成功")
        if request.ai_mode in {"codex", "api"}:
            progress(job, "classifying", "AI 正在看图，判断相关性和分类", 0, len(job["items"]))
            try:
                def notify(*args, **kwargs):
                    if args and isinstance(args[0], dict):
                        detail = args[0]
                        message = str(detail.get("message", "AI 正在分析参考图"))
                        done = int(detail.get("done", 0))
                    elif args and isinstance(args[0], int):
                        done = args[0]
                        message = f"AI 已分析 {done}/{len(job['items'])} 张参考图"
                    else:
                        message = str(kwargs.get("message", args[0] if args else "AI 正在分析参考图"))
                        done = int(kwargs.get("done", args[1] if len(args) > 1 and isinstance(args[1], int) else 0))
                    progress(job, "classifying", message, done, len(job["items"]))
                classified = classify_images(request.brief, job["items"], job["plan"].get("categories", []), directory / "ai", cancel_event=event, on_progress=notify, **model_kwargs)
                mapping = {item["id"]: item for item in classified}
                for item in job["items"]:
                    result = mapping.get(item["id"], {})
                    for key in ["category", "tags", "palette", "reason", "score", "analysis_status"]:
                        if key in result:
                            item[key] = result[key]
                job["items"].sort(key=lambda item: item.get("score") if item.get("score") is not None else -1, reverse=True)
            except Exception as exc:
                if event.is_set():
                    raise InterruptedError() from exc
                partial = {item['id']: item for item in getattr(exc, 'partial_items', [])}
                for item in job['items']:
                    for key in ['category', 'tags', 'palette', 'reason', 'score', 'analysis_status']:
                        if key in partial.get(item['id'], {}):
                            item[key] = partial[item['id']][key]
                job["warnings"].append("图片已保存，AI 分类未完成：" + str(exc)[:300])
        if event.is_set():
            raise InterruptedError()
        pending = sum(item["analysis_status"] != "complete" for item in job["items"])
        status = "partial" if job["warnings"] or (request.ai_mode in {"codex", "api"} and pending) else "complete"
        message = f"已保存 {len(job['items'])} 张参考图"
        if request.ai_mode in {"codex", "api"} and pending:
            message += f"，{pending} 张待 AI 分类"
        if request.eagle_import:
            progress(job, 'syncing', '正在导入 Eagle', 0, len(job['items']))
            run_eagle(job_id, request.eagle_folder_name, final_status=status)
            job = read_job(job_id)
        else:
            progress(job, status, message, len(job["items"]), request.limit)
    except InterruptedError:
        progress(job, "cancelled", f"已停止，保留 {len(job['items'])} 张已采集图片", len(job["items"]), request.limit)
    except Exception as exc:
        job["warnings"].append(str(exc)[:400])
        progress(job, "failed", "采集未完成，请查看提示", len(job["items"]), request.limit)
    return job


app = FastAPI(title="参考图工作台", docs_url='/docs', redoc_url=None)


@app.exception_handler(RequestValidationError)
async def safe_validation_error(request: Request, error: RequestValidationError):
    if request.url.path.startswith('/api/settings/ai'):
        details = [{key: entry[key] for key in ['loc', 'msg', 'type']} for entry in error.errors()]
        return JSONResponse({'detail': details}, status_code=422)
    return await request_validation_exception_handler(request, error)


def eagle_status() -> dict:
    from eagle_bridge import EagleClient
    with EagleClient(timeout=2) as client:
        value = client.status()
    return {'available': value['connected'], 'library_name': value.get('library', {}).get('name', ''),
            'detail': '已连接 Eagle 当前素材库' if value['connected'] else value.get('error', 'Eagle 未连接')}


def run_eagle(job_id: str, folder_name: str = '', final_status: str | None = None) -> dict:
    from eagle_bridge import EagleClient
    job = read_job(job_id)
    original_status = final_status or (job['status'] if job['status'] not in ACTIVE else 'partial')
    job['owner_pid'] = os.getpid()
    job['eagle'] = {'status': 'importing', 'message': '正在准备 Eagle 合集并导入图片', 'total': len(job['items']), 'imported': 0}
    progress(job, 'syncing', '正在导入 Eagle', 0, len(job['items']))
    def on_progress(detail):
        job['eagle'].update(message=detail.get('message', '正在导入 Eagle'), imported=detail.get('confirmed', 0))
        progress(job, 'syncing', job['eagle']['message'], job['eagle']['imported'], len(job['items']))
    try:
        with EagleClient() as client:
            target = {}
            if job.get('eagle_folder_id'):
                target['folder_id'] = job['eagle_folder_id']
            if job.get('eagle_subfolder_id'):
                target['subfolder_id'] = job['eagle_subfolder_id']
            if job.get('eagle_library_path'):
                target['library_path'] = job['eagle_library_path']
            result = client.sync_job(job, job_dir(job_id) / 'eagle', folder_name=folder_name, on_progress=on_progress, **target)
        complete = result['status'] == 'complete'
        job['eagle'] = {**result, 'status': 'complete' if complete else 'partial',
                        'imported': result['confirmed'],
                        'skipped': max(0, result['confirmed'] - result['newly_submitted']),
                        'message': f"Eagle 已确认 {result['confirmed']}/{result['total']} 张图片入库"}
        if not complete:
            original_status = 'partial'
            job['warnings'].append('Eagle 尚未全部确认入库，原图和同步状态已保留')
    except Exception as exc:
        job['eagle'] = {'status': 'failed', 'message': str(exc)[:300], 'imported': 0, 'total': len(job['items'])}
        job['warnings'].append('Eagle 导入未完成：' + str(exc)[:300])
        original_status = 'partial'
    progress(job, original_status, f"已保存 {len(job['items'])} 张参考图；" + job['eagle']['message'], len(job['items']), job.get('limit', len(job['items'])))
    return job['eagle']


@app.middleware("http")
async def local_only(request: Request, call_next):
    host = request.headers.get("host", "").split(":")[0]
    if host not in {"127.0.0.1", "localhost", "testserver"}:
        return JSONResponse({"detail": "仅允许本机访问"}, status_code=403)
    origin = request.headers.get("origin")
    if origin and origin != f"http://{request.headers.get('host')}":
        return JSONResponse({"detail": "请求来源不匹配"}, status_code=403)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get("/")
def index():
    return FileResponse(ROOT / "static" / "index.html")


app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")


@app.get("/api/status")
def status():
    from ai_engine import ai_status
    import api_settings
    config = api_settings.public_config()
    return {"app": "visual-reference-hub", "ai": ai_status(),
            "ai_api": {'available': config['available'], 'provider': 'api', 'model': config['model'],
                       'detail': '已配置中转站或模型 API' if config['available'] else '模型 API 尚未配置完整'},
            'eagle': eagle_status(), 'default_ai_mode': 'api',
            "sources": [{"id": key, **value} for key, value in SOURCES.items()], "version": "0.3.1"}


class APISettings(BaseModel):
    base_url: str | None = Field(default=None, max_length=1000)
    model: str | None = Field(default=None, max_length=150)
    api_format: str | None = None
    api_key: str | None = Field(default=None, max_length=5000)


class ModelCatalogSettings(BaseModel):
    base_url: str | None = Field(default=None, max_length=1000)
    api_key: str | None = Field(default=None, max_length=5000)


def model_catalog_response(values: dict | None = None):
    import api_settings
    from model_catalog import discover_models
    try:
        config = api_settings.catalog_config(values)
        return {**discover_models(config), 'current_model': config['current_model']}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@app.get('/api/settings/ai/models')
def get_ai_models():
    return model_catalog_response()


@app.post('/api/settings/ai/models')
def get_draft_ai_models(body: ModelCatalogSettings):
    return model_catalog_response(body.model_dump(exclude_none=True))


@app.get('/api/settings/ai')
def get_ai_settings():
    import api_settings
    return api_settings.public_config()


@app.post('/api/settings/ai')
def set_ai_settings(body: APISettings):
    import api_settings
    try:
        return api_settings.save_config(body.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@app.post('/api/settings/ai/test')
def test_ai_settings():
    import api_settings
    from model_api import probe
    try:
        config = api_settings.resolved_config()
        probe(api_config=config)
        return {'ok': True, 'message': '模型 API 实际请求成功', 'model': config['model']}
    except Exception as exc:
        return {'ok': False, 'message': str(exc)[:300], 'model': ''}


def collection_action(action):
    from eagle_bridge import EagleError
    from eagle_collections import EagleCollections
    try:
        with EagleCollections(DATA) as eagle:
            return action(eagle)
    except EagleError as exc:
        raise HTTPException(400, str(exc)) from None


def resolve_eagle_target(folder_id: str, subfolder_id: str = '', library_key: str = '') -> dict:
    return collection_action(lambda eagle: eagle.resolve_target(folder_id, subfolder_id, library_key))


class CollectionCreate(BaseModel):
    name: str = Field(min_length=1, max_length=150)
    description: str = Field(default='', max_length=3000)
    parent_id: str = Field(default='', max_length=100)
    library_key: str = Field(min_length=1, max_length=100)


class CollectionEdit(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=150)
    description: str | None = Field(default=None, max_length=3000)
    library_key: str = Field(min_length=1, max_length=100)


class EagleItemEdit(BaseModel):
    starred: bool
    library_key: str = Field(min_length=1, max_length=100)


@app.get('/api/eagle/collections')
def eagle_collections():
    return collection_action(lambda eagle: eagle.overview())


@app.post('/api/eagle/collections')
def create_collection(body: CollectionCreate):
    return collection_action(lambda eagle: eagle.create(**body.model_dump()))


@app.get('/api/eagle/collections/{folder_id}')
def get_collection(folder_id: str):
    return collection_action(lambda eagle: eagle.detail(folder_id))


@app.patch('/api/eagle/collections/{folder_id}')
def edit_collection(folder_id: str, body: CollectionEdit):
    return collection_action(lambda eagle: eagle.update(folder_id, **body.model_dump(exclude_none=True)))


@app.patch('/api/eagle/items/{item_id}')
def star_eagle_item(item_id: str, body: EagleItemEdit):
    return collection_action(lambda eagle: eagle.star(item_id, **body.model_dump()))


@app.get('/api/eagle/items/{item_id}/thumbnail')
def eagle_thumbnail(item_id: str, library_key: str = ''):
    path = collection_action(lambda eagle: eagle.media_path(item_id, thumbnail=True, library_key=library_key))
    return FileResponse(path)


@app.get('/api/eagle/items/{item_id}/image')
def eagle_image(item_id: str, library_key: str = ''):
    path = collection_action(lambda eagle: eagle.media_path(item_id, thumbnail=False, library_key=library_key))
    return FileResponse(path)


@app.get("/api/jobs")
def jobs():
    with LOCK:
        entries = []
        for path in DATA.glob("*/job.json"):
            try:
                job = json.loads(path.read_text())
                # List summaries keep the browser cheap; full items are loaded on selection.
                entries.append({**public_job(job), "item_count": len(job.get("items", [])), "items": []})
            except (ValueError, OSError):
                continue
        return sorted(entries, key=lambda item: item["created_at"], reverse=True)


@app.post("/api/jobs")
def create_job(request: NewJob):
    if request.ai_mode == 'api':
        import api_settings
        if not api_settings.public_config()['available']:
            raise HTTPException(400, '请先配置模型 API，或切换为本机 Codex')
    if request.pinterest_cookies and not Path(request.pinterest_cookies).expanduser().is_file():
        raise HTTPException(400, "Pinterest 登录态文件不存在")
    if request.pinterest_cookies:
        request.pinterest_cookies = str(Path(request.pinterest_cookies).expanduser().resolve())
    job = make_job(request)
    QUEUE.submit(execute_job, job["id"], request)
    return public_job(job)


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    return public_job(read_job(job_id))


class EagleImport(BaseModel):
    folder_name: str = Field(default='', max_length=150)
    folder_id: str = Field(default='', max_length=100)
    subfolder_id: str = Field(default='', max_length=100)
    library_key: str = Field(default='', max_length=100)


@app.post('/api/jobs/{job_id}/eagle')
def import_eagle(job_id: str, body: EagleImport):
    with LOCK:
        job = read_job(job_id)
        if job['status'] in ACTIVE:
            raise HTTPException(409, '请等当前搜集或导入完成')
        if not job['items']:
            raise HTTPException(400, '参考集还没有可导入的图片')
        if body.subfolder_id and not body.folder_id:
            if not (job_dir(job_id) / 'eagle' / 'state.json').exists():
                raise HTTPException(400, '选择子合集时，请先选择所属合集')
        state_path = job_dir(job_id) / 'eagle' / 'state.json'
        saved_target = None
        if state_path.exists():
            try:
                saved_target = json.loads(state_path.read_text())
                root_id = saved_target['root_folder']['id']
            except (ValueError, OSError, KeyError, TypeError):
                raise HTTPException(409, '已有 Eagle 同步记录无法读取，已停止更改目标合集') from None
            if (('folder_id' in body.model_fields_set and body.folder_id != root_id)
                    or ('subfolder_id' in body.model_fields_set and body.subfolder_id != saved_target.get('subfolder_id', ''))
                    or (body.folder_name.strip() and saved_target.get('target_mode') != 'existing'
                        and body.folder_name.strip() != saved_target['root_folder'].get('name', ''))):
                raise HTTPException(409, '这个搜集记录已绑定 Eagle 合集，请继续使用原目标')
        if body.folder_id or body.subfolder_id or body.library_key:
            effective_id = body.folder_id or (saved_target or {}).get('root_folder', {}).get('id', '')
            effective_sub = (body.subfolder_id if 'subfolder_id' in body.model_fields_set
                             else (saved_target or {}).get('subfolder_id', ''))
            target = resolve_eagle_target(effective_id, effective_sub, body.library_key)
            if saved_target and target['library_path'] != saved_target.get('library_path'):
                raise HTTPException(409, '这个搜集记录已绑定 Eagle 素材库，请继续使用原素材库')
            job.update(eagle_folder_id=effective_id, eagle_subfolder_id=effective_sub,
                       eagle_library_key=body.library_key, eagle_library_path=target['library_path'])
        original_status = job['status']
        job['eagle'] = {'status': 'queued', 'message': 'Eagle 导入已排队', 'total': len(job['items'])}
        progress(job, 'syncing', 'Eagle 导入已排队')
        EAGLE_QUEUE.submit(run_eagle, job_id, body.folder_name, original_status)
        return job['eagle']


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    job = read_job(job_id)
    if job['status'] == 'syncing':
        raise HTTPException(409, 'Eagle 正在确认已提交图片的入库，请等待完成')
    if job["status"] in ACTIVE:
        CANCEL.setdefault(job_id, threading.Event()).set()
    return public_job(job)


class ItemEdit(BaseModel):
    starred: bool | None = None
    category: str | None = Field(default=None, max_length=80)


@app.patch("/api/jobs/{job_id}/items/{item_id}")
def edit_item(job_id: str, item_id: str, body: ItemEdit):
    with LOCK:
        job = read_job(job_id)
        if job["status"] in ACTIVE:
            raise HTTPException(409, "采集完成后可编辑和收藏")
        for item in job["items"]:
            if item["id"] == item_id:
                if body.starred is not None:
                    item["starred"] = body.starred
                if body.category is not None and body.category.strip():
                    item["category"] = body.category.strip()
                write_job(job)
                return {k: v for k, v in item.items() if k != "local_path"}
        raise HTTPException(404, "图片不存在")


@app.get("/api/jobs/{job_id}/files/{kind}/{filename}")
def local_file(job_id: str, kind: str, filename: str):
    if kind not in {"images", "thumbnails"} or Path(filename).name != filename:
        raise HTTPException(404, "图片不存在")
    path = job_dir(job_id) / kind / filename
    if not path.is_file():
        raise HTTPException(404, "图片不存在")
    return FileResponse(path)


def export_manifest(job: dict) -> dict:
    result = public_job(job)
    for item in result["items"]:
        item["file"] = "images/" + category_folder(item.get("category", "待分类")) + "/" + item["filename"]
    return result


def category_folder(value: str) -> str:
    return re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", value).strip(". ")[:80] or "待分类"


def export_html(job: dict) -> str:
    tiles = []
    for item in export_manifest(job)["items"]:
        source = html.escape(item.get("source_url", ""), quote=True)
        title = html.escape(item["title"])
        reason = html.escape(item.get("reason", ""))
        category = html.escape(item.get("category", "待分类"))
        filename = html.escape(item["file"], quote=True)
        tiles.append(f'<article><a href="{source}" target="_blank" rel="noopener"><img src="{filename}" loading="lazy" alt="{title}"></a><div><small>{category} · {html.escape(item["source"])}</small><h3>{title}</h3><p>{reason}</p><a href="{source}" target="_blank" rel="noopener">查看来源</a></div></article>')
    return '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>参考图工作台 · 导出</title><style>body{margin:0;background:#f6f5f1;color:#282b31;font:15px/1.7 system-ui;padding:32px}main{max-width:1400px;margin:auto}section{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:20px}article{background:white;border:1px solid #ddd;border-radius:16px;overflow:hidden}article img{width:100%;height:300px;object-fit:contain;background:#eeede8}article div{padding:18px}h3{font-size:16px;margin:6px 0}small{color:#666}a{color:#315ac7}p{overflow-wrap:anywhere}</style><main><h1>参考图工作台</h1><p>' + html.escape(job['brief']) + '</p><p>' + html.escape(job['created_at']) + ' · ' + str(len(job['items'])) + ' 张参考图</p><section>' + ''.join(tiles) + '</section></main></html>'


@app.get("/api/jobs/{job_id}/manifest.json")
def manifest(job_id: str):
    return Response(json.dumps(export_manifest(read_job(job_id)), ensure_ascii=False, indent=2), media_type="application/json",
                    headers={"Content-Disposition": 'attachment; filename="reference-manifest.json"'})


@app.get("/api/jobs/{job_id}/export.zip")
def export_zip(job_id: str):
    job = read_job(job_id)
    if job["status"] in ACTIVE:
        raise HTTPException(409, "采集完成或停止后可导出")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("manifest.json", json.dumps(export_manifest(job), ensure_ascii=False, indent=2))
        archive.writestr("index.html", export_html(job))
        for item in job["items"]:
            path = Path(item["local_path"])
            if path.is_file() and path.is_relative_to(job_dir(job_id)):
                archive.write(path, "images/" + category_folder(item.get("category", "待分类")) + "/" + item["filename"])
    return Response(buffer.getvalue(), media_type="application/zip", headers={"Content-Disposition": 'attachment; filename="reference-board.zip"'})


def recover_interrupted_jobs():
    for path in DATA.glob("*/job.json"):
        try:
            job = json.loads(path.read_text())
            if job.get("status") in ACTIVE:
                if isinstance(job.get("owner_pid"), int) and job["owner_pid"] > 0:
                    try:
                        os.kill(job["owner_pid"], 0)
                        continue
                    except OSError:
                        pass
                job["warnings"].append("上次进程已退出，未自动重跑；已保存的图片仍可查看")
                progress(job, "partial" if job.get("items") else "failed", "上次采集已中断，已保留结果")
        except (ValueError, OSError):
            continue


if __name__ == "__main__":
    import argparse
    import uvicorn
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8766)
    args = parser.parse_args()
    recover_interrupted_jobs()
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
