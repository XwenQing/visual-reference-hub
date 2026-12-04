"""Local visual reference collection, persistent jobs, and browsing API."""
from __future__ import annotations

import concurrent.futures
import hashlib
from functools import lru_cache
import html
import io
import ipaddress
import json
import math
import os
import socket
import re
import shutil
import sys
import threading
import time
import tempfile
import uuid
import urllib.request
import zipfile
from collections import deque
from contextlib import ExitStack
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin, urlparse, urlsplit
from zoneinfo import ZoneInfo

import httpx
from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps
from pydantic import AliasChoices, BaseModel, Field, PrivateAttr, field_validator, model_validator
from precision_search import PrecisionOptions

ROOT = Path(__file__).resolve().parent
VERSION = "0.19.2"
DATA = Path(os.getenv("REFERENCE_HUB_DATA", str(ROOT / "data"))).resolve()
DATA.mkdir(parents=True, exist_ok=True)
LOCK = threading.RLock()
QUEUE = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="reference-job")
EAGLE_QUEUE = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="eagle-import")
VISUAL_QUEUE = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="visual-search")
CANCEL: dict[str, threading.Event] = {}
VISUAL_RESULTS: dict[str, tuple[float, dict]] = {}
VISUAL_CONTEXT: dict[str, dict[str, Any]] = {}
ACTIVE = {"queued", "planning", "searching", "downloading", "classifying", "syncing"}
SOURCES = {
    "weibo": {"label": "微博", "detail": "公开微博帖子链接或画师日更导入；自动携带 Referer 下载原图"},
    "pinterest": {"label": "Pinterest", "detail": "关键词搜图；必要时提供登录态文件"},
    "huaban": {"label": "花瓣", "detail": "专用浏览器关键词搜图与画板采集；需保持浏览器打开"},
    "artstation": {"label": "ArtStation", "detail": "英文关键词搜作品；详情受限时保留封面"},
    "behance": {"label": "Behance", "detail": "关键词搜图（实验支持）；可选作品链接指定导入"},
    "x": {"label": "X", "detail": "关键词搜图（实验支持）；可选公开帖子链接指定导入"},
    "pixiv": {"label": "Pixiv", "detail": "关键词、作品与作者静态图片；支持多图原图，受限时可提供登录文件"},
    "xiaohongshu": {"label": "小红书", "detail": "本机 xiaohongshu-mcp 搜索笔记图片；需启动服务并登录"},
    "douyin": {"label": "抖音", "detail": "本机 TikTokDownloader 搜索图集与视频封面；只下载图片"},
}
MAX_BYTES = 20 * 1024 * 1024
Image.MAX_IMAGE_PIXELS = 64_000_000
_VISUAL_TARGETS = {"eagle", "external"}
VISUAL_ROOT = DATA / "visual-searches"
VISUAL_ROOT.mkdir(parents=True, exist_ok=True)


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
    if job.get('status') in ACTIVE and CANCEL.get(job.get('id', ''), threading.Event()).is_set():
        result['cancel_requested'] = True
    result["items"] = [{k: v for k, v in item.items() if k != "local_path"} for item in job.get("items", [])]
    return result


def _select_job_items(job: dict) -> dict:
    """Derive selection from retained evidence, never discard downloaded files."""
    from precision_search import apply_selection
    options = PrecisionOptions(**job.get('precision_options', {}))
    summary = apply_selection(job.get('items', []), options)
    if options.enabled:
        limit = job.get('result_limit', job.get('limit', 60))
        accepted = [item for item in job.get('items', []) if item.get('selection_status') == 'accepted']
        accepted.sort(key=lambda item: (item.get('feedback', {}).get('vote') == 'like',
                                        item.get('precision_review', {}).get('score', 0)), reverse=True)
        for item in accepted[limit:]:
            if item.get('feedback', {}).get('vote') == 'like':
                continue
            item['selection_status'] = 'rejected'
            item['selection_reason'] = '已达到本次结果数量，保留为备选'
        summary.update(
            accepted_count=sum(item.get('selection_status') == 'accepted' for item in job.get('items', [])),
            rejected_count=sum(item.get('selection_status') == 'rejected' for item in job.get('items', [])),
            pending_count=sum(item.get('selection_status') == 'pending' for item in job.get('items', [])),
        )
        summary['shortfall'] = max(0, limit - summary['accepted_count'])
        if job.get('status') in ACTIVE:
            summary['status'] = 'reviewing' if job['status'] == 'classifying' else 'collecting'
        elif summary['pending_count']:
            summary['status'] = 'partial'
    for status, plural in (('accepted', 'accepted'), ('rejected', 'rejected'), ('pending', 'pending')):
        identifiers = [item['id'] for item in job.get('items', []) if item.get('selection_status') == status]
        summary[plural + '_ids'] = identifiers
        summary[plural] = summary[plural + '_count'] = len(identifiers)
    job['precision'] = summary
    return summary


def _importable_items(job: dict) -> list[dict]:
    if job.get('precision_options', {}).get('enabled') or any(item.get('feedback') for item in job.get('items', [])):
        _select_job_items(job)
        return [item for item in job.get('items', []) if item.get('selection_status') == 'accepted']
    return job.get('items', [])


def _visual_job_results(job: dict) -> dict:
    _select_job_items(job)
    public = public_job(job)
    accepted = [item for item in public['items'] if item.get('selection_status') == 'accepted']
    review = [item for item in public['items'] if item.get('selection_status') != 'accepted']
    return {'external_results': accepted, 'review_results': review, 'precision': public['precision']}


def progress(job: dict, status: str, message: str, done: int = 0, total: int = 0) -> None:
    if job.get('batch_count', 1) > 1 and status in ACTIVE:
        batch = job.get('batches', {})
        prefix = f"第 {batch.get('current', 0)}/{batch.get('total', 1)} 批，"
        if batch.get('current') and not message.startswith('第 '):
            message = prefix + message
    job["status"] = status
    job["progress"] = {"message": message, "done": done, "total": total}
    if status not in ACTIVE and job.get('precision_options', {}).get('enabled'):
        _select_job_items(job)
    write_job(job)


_BEHANCE_IMAGE_HOSTS = {"mir-s3-cdn-cf.behance.net", "mir-s3-cdn.behance.net"}
_PIXIV_IMAGE_HOSTS = {"i.pximg.net", "i-cf.pximg.net"}
_PROXY_CDN_HOSTS = _PIXIV_IMAGE_HOSTS | {
    "i.pinimg.com",
    "cdna.artstation.com",
    "cdnb.artstation.com",
    "pbs.twimg.com",
    "wx1.sinaimg.cn",
    "wx2.sinaimg.cn",
    "wx3.sinaimg.cn",
    "wx4.sinaimg.cn",
}
_TEREDO_NETWORK = ipaddress.ip_network("2001::/32")
_PROXY_FAKE_NETWORK = ipaddress.ip_network("198.18.0.0/15")


def _verify_behance_public_dns(host: str, minute: int) -> None:
    """Confirm a fixed CDN via public DNS when local Teredo answers are polluted.

    Only the existing local HTTP proxy is used; arbitrary hosts/private answers
    never qualify. The cache expires by minute and has a fixed small capacity.
    """
    _verify_cdn_public_dns(host, minute, _BEHANCE_IMAGE_HOSTS)


def _verify_cdn_public_dns(host: str, minute: int, allowed_hosts: set[str]) -> str:
    """Return the current local proxy only after fixed-host public DNS proof."""
    if host not in allowed_hosts:
        raise ValueError("图片地址不是公开网络地址")
    proxy = urllib.request.getproxies().get("https", "")
    parsed_proxy = urlparse(proxy if "://" in proxy else "http://" + proxy)
    if not proxy or parsed_proxy.hostname not in {"127.0.0.1", "::1", "localhost"} or urllib.request.proxy_bypass(host):
        raise ValueError("图片地址不是公开网络地址")
    _cached_cdn_public_dns(host, minute, proxy)
    return proxy


@lru_cache(maxsize=4)
def _cached_cdn_public_dns(host: str, minute: int, proxy: str) -> None:
    try:
        addresses = []
        deadline = time.monotonic() + 12
        with httpx.Client(proxy=proxy, timeout=6, follow_redirects=False) as dns_client:
            for record_type in ("A", "AAAA"):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ValueError("公网域名解析超时，请稍后重试")
                with dns_client.stream("GET", "https://cloudflare-dns.com/dns-query", timeout=min(6, remaining),
                    params={"name": host, "type": record_type}, headers={"Accept": "application/dns-json"}) as response:
                    response.raise_for_status()
                    content = bytearray()
                    for chunk in response.iter_bytes():
                        if time.monotonic() >= deadline:
                            raise ValueError("公网域名解析超时，请稍后重试")
                        content.extend(chunk)
                        if len(content) > 32_768:
                            raise ValueError("公网域名解析返回内容过大")
                data = json.loads(content)
                questions = data.get("Question") if isinstance(data, dict) else None
                if data.get("Status") != 0 or data.get("TC") or not isinstance(questions, list) or len(questions) != 1 or questions[0].get("name", "").rstrip(".").lower() != host or questions[0].get("type") != (1 if record_type == "A" else 28):
                    raise ValueError("公网域名解析无法确认图片地址")
                answers = data.get("Answer", [])
                if not isinstance(answers, list):
                    raise ValueError("公网域名解析无法确认图片地址")
                for answer in answers:
                    if isinstance(answer, dict) and answer.get("type") in (1, 28):
                        address = ipaddress.ip_address(answer.get("data", ""))
                        if not address.is_global:
                            raise ValueError("图片地址不是公开网络地址")
                        addresses.append(address)
        if not addresses:
            raise ValueError("公网域名解析无法确认图片地址")
    except (httpx.HTTPError, TypeError, KeyError, AttributeError):
        raise ValueError("无法验证图片公网域名，请检查网络或稍后重试") from None


def check_public_url(url: str) -> str | None:
    """Validate every hop; a verified Pixiv fake-IP hop requires this proxy."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("图片地址格式不支持")
    if parsed.port not in {None, 80, 443}:
        raise ValueError("图片地址端口不支持")
    addresses = [ipaddress.ip_address(address[4][0]) for address in socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80))]
    if not addresses:
        raise ValueError("图片地址不是公开网络地址")
    invalid = [address for address in addresses if not address.is_global]
    if invalid:
        if (parsed.scheme == "https" and parsed.hostname.lower() in _PROXY_CDN_HOSTS
                and all(address.version == 4 and address in _PROXY_FAKE_NETWORK for address in invalid)):
            return _verify_cdn_public_dns(parsed.hostname.lower(), int(time.monotonic() // 60), _PROXY_CDN_HOSTS)
        # The observed macOS DNS anomaly is a reserved Teredo IPv6 answer.
        # Loopback, LAN, link-local and all other reserved answers stay rejected.
        if parsed.scheme != "https" or parsed.hostname.lower() not in _BEHANCE_IMAGE_HOSTS or any(address.version != 6 or address not in _TEREDO_NETWORK for address in invalid):
            raise ValueError("图片地址不是公开网络地址")
        _verify_behance_public_dns(parsed.hostname.lower(), int(time.monotonic() // 60))


def image_hash(image: Image.Image) -> int:
    gray = ImageOps.exif_transpose(image).convert("L").resize((9, 8))
    pixels = list(gray.get_flattened_data())
    value = 0
    for y in range(8):
        for x in range(8):
            value = (value << 1) | (pixels[y * 9 + x] > pixels[y * 9 + x + 1])
    return int(value)


def download_image(candidate, directory: Path, client: httpx.Client, browser_bridge=None) -> dict:
    url = candidate.image_url
    content = bytearray()
    # Once the dedicated browser bridge is enabled, Huaban media must always
    # go through Chrome's session.  Falling back to a plain HTTP client would
    # both lose the logged-in context and bring back the CDN's HTTP 567
    # protection that the bridge is meant to avoid.
    if candidate.source == "huaban" and browser_bridge is None and os.getenv("HUABAN_BROWSER_CDP_PORT"):
        raise ValueError("专用花瓣浏览器下载失败：浏览器桥不可用，未回退普通 HTTP")
    if candidate.source == "huaban" and browser_bridge is not None:
        from huaban_browser import HuabanBrowserError, user_error
        try:
            browser_image = browser_bridge.download(url, deadline=time.monotonic() + 20)
        except HuabanBrowserError as exc:
            raise ValueError(user_error(exc, "下载")) from exc
        content.extend(browser_image.data)
        url = browser_image.url
    else:
        for _ in range(4):
            if candidate.source in {'xiaohongshu', 'douyin'}:
                from social_collectors import check_social_media_url
                check_social_media_url(url, candidate.source)
            if candidate.source == 'pixiv':
                from pixiv_collector import check_pixiv_media_url
                check_pixiv_media_url(url, candidate.source_url, candidate.image_url)
            proxy = check_public_url(url)
            with ExitStack() as stack:
                transport = client
                if proxy:
                    transport = stack.enter_context(httpx.Client(proxy=proxy, trust_env=False, timeout=20,
                        follow_redirects=False, headers={"User-Agent": client.headers.get("User-Agent", "ReferenceHub/0.11")}))
                host = (urlparse(url).hostname or "").lower()
                referer = "https://weibo.com/" if candidate.source == "weibo" or host.endswith(".sinaimg.cn") or host == "sinaimg.cn" else candidate.source_url or url
                response = stack.enter_context(transport.stream("GET", url, headers={"Referer": referer}))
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
        "download_transport": "browser" if candidate.source == "huaban" and browser_bridge is not None else "http",
        "download_url": url,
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
    sources: list[str] = Field(default_factory=lambda: ["pinterest", "artstation"], min_length=1, max_length=len(SOURCES),
                               description="关键词图源；Behance 和 X 支持搜索，提供对应作品或帖子链接时仅导入指定内容",
                               json_schema_extra={"items": {"type": "string", "enum": list(SOURCES)}})
    limit: int = Field(default=24, ge=1, le=60)
    batch_count: int = Field(default=1, ge=1, le=10, strict=True)
    ai_mode: str = Field(default="api", description="api 使用已配置模型接口，codex 使用本机 Codex，none 仅采集",
                         json_schema_extra={"enum": ["api", "codex", "none"]})
    source_urls: list[str] = Field(default_factory=list, max_length=10)
    discover_following: bool = False
    max_following_authors: int = Field(default=3, ge=1, le=10)
    precision: PrecisionOptions = Field(default_factory=PrecisionOptions)
    pinterest_cookies: str = Field(default="", max_length=2000, repr=False)
    pixiv_cookies: str = Field(default="", max_length=2000, repr=False)
    eagle_import: bool = True
    eagle_folder_name: str = Field(default="", max_length=150)
    eagle_folder_id: str = Field(default="", max_length=100)
    eagle_subfolder_id: str = Field(default="", max_length=100)
    eagle_library_key: str = Field(default="", max_length=100)
    _eagle_library_path: str = PrivateAttr(default="")
    _reference_images: list[dict] = PrivateAttr(default_factory=list)
    _feedback_examples: list[dict] = PrivateAttr(default_factory=list)
    _prior_feedback: dict[str, dict] = PrivateAttr(default_factory=dict)
    _preplanned: dict | None = PrivateAttr(default=None)
    _batch_context: dict = PrivateAttr(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def expand_board_input(cls, value):
        from source_discovery import expand_board_mentions
        return expand_board_mentions(value, "brief")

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

    @field_validator("source_urls")
    @classmethod
    def clean_source_urls(cls, value):
        from source_discovery import normalize_source_input
        if any(len(url) > 2000 for url in value):
            raise ValueError("来源链接太长")
        return list(dict.fromkeys(normalize_source_input(url) for url in value if url.strip()))

    @model_validator(mode="after")
    def validate_source_links(self):
        from collectors import source_url_type

        for url in self.source_urls:
            source = source_url_type(url)
            if not source:
                raise ValueError("来源链接仅支持花瓣画板、Behance/ArtStation/Pixiv 作品或作者、Pinterest Pin/画板、X/微博公开帖子、微博作者主页、小红书笔记或抖音作品/分享短链")
            if source not in self.sources:
                raise ValueError(f"已填写 {SOURCES[source]['label']} 链接，请同时选择该来源")
        if self.precision.enabled and self.ai_mode == 'none':
            raise ValueError('精准筛选需要模型看图，请选择模型 API 或本机 Codex')
        if self.discover_following and not self.source_urls:
            raise ValueError('关注扩展需要提供支持的作者主页链接')
        return self


def make_job(request: NewJob) -> dict:
    if request.eagle_subfolder_id and not request.eagle_folder_id:
        raise HTTPException(400, '选择子合集时，请先选择所属合集')
    if request.eagle_import and (request.eagle_folder_id or request.eagle_library_key):
        request._eagle_library_path = resolve_eagle_target(
            request.eagle_folder_id, request.eagle_subfolder_id, request.eagle_library_key)['library_path']
    job = {
        "id": uuid.uuid4().hex, "brief": request.brief.strip(), "sources": request.sources,
        "owner_pid": os.getpid(),
        "limit": request.limit, "batch_count": request.batch_count,
        "result_limit": request.limit * request.batch_count,
        "batches": {"current": 0, "completed": 0, "total": request.batch_count,
                    "stop_reason": "", "history": []},
        "ai_mode": request.ai_mode, "created_at": now(),
        "source_urls": request.source_urls, "discover_following": request.discover_following,
        "max_following_authors": request.max_following_authors,
        "precision_options": request.precision.model_dump(),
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
    """Run bounded rounds in one manifest, with one plan and incremental review."""
    if request.batch_count == 1:
        job = _execute_job_batch(job_id, request)
        job['batches'] = {'current': 1, 'completed': int(job['status'] != 'cancelled'),
                          'total': 1, 'stop_reason': 'cancelled' if job['status'] == 'cancelled'
                          else 'failed' if job['status'] == 'failed' else 'completed', 'history': []}
        write_job(job)
        return job

    event = CANCEL.setdefault(job_id, threading.Event())
    context = request._batch_context
    context.update(enabled=True, sources={source: {} for source in request.sources},
                   pending=[], seen_urls=set(), model_error=False)
    job = read_job(job_id)
    target = request.limit * request.batch_count
    stop_reason = 'completed'
    for index in range(1, request.batch_count + 1):
        if event.is_set():
            stop_reason = 'cancelled'
            break
        before = len(job['items'])
        duplicates = job['duplicate_count']
        job['batches']['current'] = index
        progress(job, 'searching', f'第 {index}/{request.batch_count} 批，累计保存 {before} 张', before, target)
        context['outcome'] = 'complete'
        job = _execute_job_batch(job_id, request)
        outcome = context['outcome']
        added = len(job['items']) - before
        summary = _select_job_items(job)
        job['batches']['completed'] = index
        job['batches']['history'].append({
            'index': index, 'status': outcome, 'saved': added,
            'duplicates': job['duplicate_count'] - duplicates,
            'accepted': summary['accepted_count'], 'pending': summary['pending_count'],
        })
        write_job(job)
        if event.is_set() or outcome == 'cancelled':
            stop_reason = 'cancelled'
            break
        if outcome == 'failed':
            stop_reason = 'failed'
            break
        if context.get('model_error'):
            stop_reason = 'model_error'
            break
        if not added:
            stop_reason = 'no_new_results'
            break
        if not context['pending'] and all((state.get('exhausted') or state.get('blocked')) and not state.get('has_pending')
                                          for state in context['sources'].values()):
            stop_reason = 'sources_exhausted' if index < request.batch_count else 'completed'
            break
    if event.is_set():
        stop_reason = 'cancelled'
    job['batches']['stop_reason'] = stop_reason
    if stop_reason == 'cancelled':
        job['cancel_requested'] = True
        progress(job, 'cancelled', f"已停止，保留 {len(job['items'])} 张已采集图片", len(job['items']), target)
        return job
    pending = sum(item.get('analysis_status') != 'complete' for item in job['items'])
    status = ('failed' if not job['items'] else 'partial' if job['warnings'] or
              (request.ai_mode != 'none' and pending) else 'complete')
    message = f"已完成 {job['batches']['completed']}/{request.batch_count} 批，累计保存 {len(job['items'])} 张"
    if stop_reason in {'sources_exhausted', 'no_new_results'}:
        message += '；已无可继续采集的新图片'
    elif stop_reason == 'model_error':
        message += '；模型处理未完成，已停止后续批次'
    if request.eagle_import and status != 'failed' and (not request.precision.enabled or _importable_items(job)):
        progress(job, 'syncing', '正在导入 Eagle', 0, len(job['items']))
        run_eagle(job_id, request.eagle_folder_name, final_status=status)
        return read_job(job_id)
    if request.eagle_import:
        job['eagle'] = {'status': 'skipped', 'message': '暂无可导入图片，未写入 Eagle', 'total': 0, 'imported': 0}
    progress(job, status, message, len(job['items']), target)
    return job


def _execute_job_batch(job_id: str, request: NewJob) -> dict:
    from collectors import search_source
    from ai_engine import plan_brief, classify_images

    event = CANCEL.setdefault(job_id, threading.Event())
    job = read_job(job_id)
    directory = job_dir(job_id)
    context = request._batch_context
    batched = context.get('enabled', False)
    prior_ids = {item['id'] for item in job['items']}
    batch_limit = min(60, request.limit * request.precision.candidate_multiplier) if request.precision.enabled else request.limit
    collection_limit = len(job['items']) + batch_limit

    def finish(status, message, done=0, total=0):
        if batched:
            context['outcome'] = status
            if status != 'cancelled':
                status = 'searching'
        progress(job, status, message, done, total)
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
        if batched and context.get('plan') is not None:
            job['plan'] = deepcopy(context['plan'])
        elif request._preplanned is not None:
            job['plan'] = deepcopy(request._preplanned)
        elif request.ai_mode in {"codex", "api"}:
            progress(job, "planning", "AI 正在拆解需求和搜索方向")
            try:
                planning_brief = request.brief
                if request.precision.enabled:
                    planning_brief += '\n重点比较：' + '、'.join(request.precision.focus)
                    if request.precision.must_have:
                        planning_brief += '\n必须满足：' + request.precision.must_have
                    if request.precision.exclude:
                        planning_brief += '\n排除：' + request.precision.exclude
                job["plan"] = plan_brief(planning_brief, request.sources, request.limit, directory / "ai", cancel_event=event, **model_kwargs)
            except Exception as exc:
                if event.is_set():
                    raise InterruptedError() from exc
                job["warnings"].append("AI 需求分析未完成：" + str(exc)[:300])
                context['model_error'] = True
                job["plan"] = {"keywords": request.keywords or [request.brief], "categories": ["待分类"], "intent": request.brief}
        else:
            job["plan"] = {"keywords": request.keywords or [request.brief], "categories": ["待分类"], "intent": request.brief}
        # Explicit search words augment AI's suggestions without silently changing the brief.
        keywords = list(dict.fromkeys(request.keywords + job["plan"].get("keywords", [])))[:8]
        job["plan"]["keywords"] = keywords
        if batched:
            context['plan'] = deepcopy(job['plan'])
        progress(job, "searching", "正在搜集各个平台的参考图", 0, len(request.sources))
        groups = {}
        per_source = max(3, math.ceil(batch_limit / len(request.sources)) * 3)
        settings = {"source_urls": request.source_urls, "discover_following": request.discover_following,
                    "max_following_authors": request.max_following_authors, "cancel_event": event}
        cookie_path = request.pinterest_cookies or os.getenv("PINTEREST_COOKIES", "")
        if cookie_path:
            settings["pinterest_cookies"] = cookie_path
        if request.pixiv_cookies:
            settings["pixiv_cookies"] = request.pixiv_cookies
        elif any(source in {'pixiv', 'weibo'} for source in request.sources):
            from types import SimpleNamespace
            from art_collector.platform_auth import cookie_file, data_directory
            saved = cookie_file(SimpleNamespace(data_dir=data_directory()), 'pixiv')
            if saved:
                settings['pixiv_cookies'] = str(saved)
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            tasks = {}
            for source in request.sources:
                pending = [item for item in context.get('pending', []) if item.source == source]
                source_state = context.get('sources', {}).get(source, {})
                if batched:
                    if source_state.get('download_blocked'):
                        continue
                    if pending:
                        groups[source] = deque(pending)
                    if source_state.get('exhausted') or (source_state.get('blocked') and not source_state.get('has_pending')) or len(context.get('pending', [])) >= batch_limit:
                        continue
                source_settings = {**settings, "warnings": []}
                if batched:
                    source_settings['continuation'] = source_state
                tasks[pool.submit(search_source, source, keywords, per_source, source_settings)] = (source, source_settings)
            for future in concurrent.futures.as_completed(tasks):
                source, source_settings = tasks[future]
                try:
                    groups.setdefault(source, deque()).extend(future.result())
                    job["source_results"][source] = {"status": "ok", "found": len(groups[source])}
                    if not groups[source]:
                        job["warnings"].append(SOURCES[source]["label"] + " 没有返回候选图")
                except Exception as exc:
                    from collectors import SourceError
                    message = _safe_error_message(exc, "采集失败", allow_types=(SourceError,))
                    browser_failure = {}
                    if source == "huaban":
                        from huaban_browser import ERROR_CODES, HuabanBrowserError, user_error
                        cause = exc
                        for _ in range(5):
                            if isinstance(cause, HuabanBrowserError):
                                code = getattr(cause, "code", None)
                                browser_failure["error_code"] = code if isinstance(code, str) and code in ERROR_CODES else "browser_error"
                                status = getattr(cause, "http_status", None)
                                if isinstance(status, int) and not isinstance(status, bool) and 100 <= status <= 599:
                                    browser_failure["http_status"] = status
                                # Preserve controlled diagnostics, never the
                                # upstream page text or a wrapper's message.
                                message = user_error(cause, "搜索")
                                break
                            cause = cause.__cause__
                            if cause is None:
                                break
                    groups.setdefault(source, deque())
                    if batched:
                        context['sources'][source]['blocked'] = True
                    job["source_results"][source] = {"status": "failed", "found": 0, "message": message, **browser_failure}
                    job["warnings"].append(SOURCES[source]["label"] + "：" + message)
                source_warnings = list(dict.fromkeys(message.strip()[:300] for message in source_settings["warnings"] if isinstance(message, str) and message.strip()))
                job["source_results"][source]["warnings"] = source_warnings
                if groups[source] and source_warnings:
                    job["source_results"][source]["status"] = "partial"
                for message in source_warnings:
                    warning = SOURCES[source]["label"] + "：" + message
                    if warning not in job["warnings"]:
                        job["warnings"].append(warning)
                progress(job, "searching", f"已检查 {len(groups)}/{len(request.sources)} 个图源", len(groups), len(request.sources))
        if event.is_set():
            raise InterruptedError()
        candidates = []
        while any(groups.values()):
            for source in request.sources:
                if groups.get(source):
                    candidates.append(groups[source].popleft())
        if not candidates and job['items']:
            if batched:
                context['pending'] = []
            finish('complete', '没有更多可用候选图，保留此前结果', len(job['items']), collection_limit)
            return job
        if not candidates:
            raise RuntimeError("图源没有返回可下载图片。请查看来源提示，核对链接或搜索词后重新采集。")
        progress(job, "downloading", "正在下载、检查尺寸并去重", 0, collection_limit)
        failed_downloads = 0
        download_errors = {}
        pixiv_stop_reason = ''
        pixiv_download_skipped = pixiv_download_succeeded = pixiv_download_duplicates = 0
        huaban_blocked_hosts = set()
        huaban_blocked_skipped = 0
        huaban_download_succeeded = 0
        huaban_download_duplicates = 0
        huaban_browser = None
        huaban_browser_error = ""
        huaban_browser_error_code = ""
        huaban_browser_stop_code = ""
        huaban_browser_skipped = 0
        huaban_browser_last_error_code = ""
        huaban_browser_consecutive_errors = 0
        huaban_browser_required = False
        if any(candidate.source == "huaban" for candidate in candidates):
            browser_port = os.getenv("HUABAN_BROWSER_CDP_PORT", "")
            if browser_port:
                huaban_browser_required = True
                try:
                    from huaban_browser import HuabanBrowserBridge
                    huaban_browser = HuabanBrowserBridge(
                        port=int(browser_port),
                        config_dir=os.getenv("HUABAN_BROWSER_CONFIG_DIR", "") or None,
                    )
                except Exception:
                    huaban_browser_error = "专用花瓣浏览器桥不可用，请打开专用浏览器并检查本机连接配置"
                    huaban_browser_error_code = huaban_browser_stop_code = "browser_disconnected"
                    browser_warning = "花瓣：" + huaban_browser_error
                    if browser_warning not in job["warnings"]:
                        job["warnings"].append(browser_warning)
        seen_urls = context['seen_urls'] if batched else set()
        remaining_index = 0
        with httpx.Client(timeout=httpx.Timeout(18, connect=10), follow_redirects=False,
                          headers={"User-Agent": "Mozilla/5.0"}) as client:
            for candidate_index, candidate in enumerate(candidates):
                if event.is_set():
                    raise InterruptedError()
                if len(job["items"]) >= collection_limit:
                    break
                remaining_index = candidate_index + 1
                # Stopping Huaban does not consume URLs or interrupt downloads
                # from the other sources selected for this task.
                if candidate.source == "huaban" and huaban_browser_stop_code:
                    huaban_browser_skipped += 1
                    continue
                if candidate.source == 'pixiv' and pixiv_stop_reason:
                    pixiv_download_skipped += 1
                    continue
                if candidate.image_url in seen_urls:
                    if batched:
                        job['duplicate_count'] += 1
                    continue
                candidate_host = (urlparse(candidate.image_url).hostname or "").lower()
                if candidate.source == "huaban" and candidate_host in huaban_blocked_hosts:
                    huaban_blocked_skipped += 1
                    continue
                seen_urls.add(candidate.image_url)
                try:
                    item = download_image(candidate, directory, client, huaban_browser)
                    for field in ('seed_url', 'author_url', 'curator', 'discovery_depth'):
                        value = getattr(candidate, field, None)
                        if value is not None:
                            item[field] = value
                    if item['id'] in request._prior_feedback:
                        item['feedback'] = deepcopy(request._prior_feedback[item['id']])
                    if candidate.source == "huaban":
                        huaban_download_succeeded += 1
                        huaban_browser_last_error_code = ""
                        huaban_browser_consecutive_errors = 0
                    if candidate.source == 'pixiv':
                        pixiv_download_succeeded += 1
                    duplicate = find_duplicate(item, job["items"])
                    if duplicate:
                        if candidate.source == 'pixiv':
                            pixiv_download_duplicates += 1
                        if candidate.source == "huaban":
                            huaban_download_duplicates += 1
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
                    if candidate.source == "huaban" and huaban_browser_required:
                        # A failed browser attempt must not hide a matching
                        # image supplied by a different, working source.
                        seen_urls.discard(candidate.image_url)
                        # download_image wraps the bounded bridge exception in
                        # ValueError; its cause retains the structured reason.
                        cause = exc
                        error_code = "download_failed"
                        for _ in range(5):
                            if getattr(cause, "code", None):
                                error_code = str(cause.code)
                                break
                            cause = cause.__cause__
                            if cause is None:
                                break
                        huaban_browser_error_code = error_code
                        if error_code == huaban_browser_last_error_code:
                            huaban_browser_consecutive_errors += 1
                        else:
                            huaban_browser_last_error_code = error_code
                            huaban_browser_consecutive_errors = 1
                        fatal_codes = {"browser_disconnected", "login_required", "verification_required",
                                       "rate_limited", "cdn_blocked", "cancelled", "background_unavailable"}
                        if error_code in fatal_codes or (
                            error_code in {"timeout", "network_error"} and huaban_browser_consecutive_errors >= 2
                        ):
                            huaban_browser_stop_code = error_code
                    if isinstance(exc, httpx.HTTPStatusError):
                        if candidate.source == "huaban" and exc.response.status_code == 567:
                            reason = "花瓣图片CDN防护拦截（HTTP567）"
                            response_host = (exc.request.url.host or "").lower()
                            huaban_blocked_hosts.update(host for host in (candidate_host, response_host) if host)
                            # A blocked Huaban request must not suppress another
                            # source that references the same URL.
                            seen_urls.discard(candidate.image_url)
                        else:
                            reason = f"图片服务器返回 HTTP {exc.response.status_code}"
                    elif isinstance(exc, ValueError):
                        reason = str(exc)[:100]
                    else:
                        reason = "网络或图片检查失败"
                    if candidate.source == 'pixiv':
                        seen_urls.discard(candidate.image_url)
                        if ((isinstance(exc, httpx.HTTPStatusError) and
                             (exc.response.status_code in {401, 403, 429} or exc.response.status_code >= 500))
                                or isinstance(exc, httpx.RequestError)):
                            pixiv_stop_reason = reason + '；已停止后续 Pixiv 图片下载'
                    failure = download_errors.setdefault(candidate.source, {"count": 0, "reasons": []})
                    failure["count"] += 1
                    if reason not in failure["reasons"]:
                        failure["reasons"].append(reason)
                progress(job, "downloading", f"已保存 {len(job['items'])} 张，去重 {job['duplicate_count']} 张", len(job["items"]), request.limit)
        if batched:
            for source, stopped in (('pixiv', pixiv_stop_reason),
                                    ('huaban', huaban_browser_stop_code or huaban_blocked_hosts)):
                if stopped and source in context['sources']:
                    context['sources'][source].update(blocked=True, download_blocked=True, has_pending=False)
            context['pending'] = [item for item in candidates[remaining_index:]
                                  if not context['sources'].get(item.source, {}).get('download_blocked')]
        if failed_downloads:
            for source, failure in download_errors.items():
                reasons = "、".join(failure["reasons"][:3])
                job["warnings"].append(f"{SOURCES[source]['label']}：{failure['count']} 张候选图下载失败（{reasons}），已跳过")
        for source in request.sources:
            job['source_results'].setdefault(source, {})['downloaded'] = sum(item['source'] == source for item in job['items'])
        if 'pixiv' in request.sources:
            source_result = job['source_results'].setdefault('pixiv', {})
            failure = download_errors.get('pixiv', {'count': 0, 'reasons': []})
            source_result.update(download_succeeded=pixiv_download_succeeded, download_duplicates=pixiv_download_duplicates,
                                 download_failed=failure['count'], download_skipped=pixiv_download_skipped)
            if failure['count']:
                message = pixiv_stop_reason or '、'.join(failure['reasons'][:3])
                source_result.update(status='partial' if pixiv_download_succeeded else 'failed', message=message)
                source_result.setdefault('warnings', []).append(message)
            if pixiv_stop_reason:
                job['warnings'].append(f'Pixiv：{pixiv_stop_reason}；{pixiv_download_skipped} 张候选图未请求，其他图源继续。')
        # Surface browser transport failures in the per-source result.  This
        # is intentionally independent of the HTTP 567 bookkeeping below: a
        # browser bridge failure must never look like a successful search with
        # silently missing files.
        if huaban_browser_required:
            source_result = job["source_results"].setdefault("huaban", {})
            source_result.update(transport="browser", download_succeeded=huaban_download_succeeded,
                                 download_duplicates=huaban_download_duplicates, download_failed=0,
                                 browser_skipped=huaban_browser_skipped)
            failure = download_errors.get("huaban", {"count": 0, "reasons": []})
            failure_count = int(failure.get("count", 0) or 0)
            source_result.update(
                download_failed=failure_count,
                download_succeeded=huaban_download_succeeded,
                download_duplicates=huaban_download_duplicates,
            )
            if failure_count or huaban_browser_stop_code:
                error_messages = {
                    "timeout": "花瓣专用浏览器下载超时",
                    "network_error": "花瓣专用浏览器网络请求失败",
                    "browser_disconnected": "花瓣专用浏览器未连接",
                    "background_unavailable": "当前专用 Chrome 不支持后台采集，未打开前台页面",
                    "login_required": "花瓣图片服务器拒绝访问（HTTP401），可能是链接过期或CDN限制",
                    "verification_required": "花瓣图片服务器拒绝访问（HTTP403），可能是链接过期或CDN限制",
                    "rate_limited": "花瓣访问过于频繁",
                    "cdn_blocked": "花瓣图片CDN防护拦截",
                    "cancelled": "花瓣专用浏览器下载已停止",
                }
                message = error_messages.get(huaban_browser_error_code, "花瓣专用浏览器下载失败")
                if huaban_browser_stop_code:
                    message += (
                        "；连续 2 次同类错误，已停止后续花瓣下载"
                        if huaban_browser_stop_code in {"timeout", "network_error"}
                        else "；已停止后续花瓣下载"
                    )
                source_result.update(
                    status="partial" if huaban_download_succeeded else "failed",
                    message=message, error_code=huaban_browser_error_code,
                )
                warnings = source_result.setdefault("warnings", [])
                for reason in ([huaban_browser_error] if huaban_browser_error else []) + failure.get("reasons", []):
                    if reason and reason not in warnings:
                        warnings.append(reason)
                if huaban_browser_skipped:
                    skipped_message = f"{huaban_browser_skipped} 张花瓣候选图因浏览器下载已停止而未请求，其他图源继续。"
                    warnings.append(skipped_message)
                    job["warnings"].append("花瓣：" + skipped_message)
        if huaban_blocked_hosts:
            source_result = job["source_results"].setdefault("huaban", {})
            message = "花瓣图片CDN防护拦截（HTTP567）"
            source_result.update(
                status="partial" if huaban_download_succeeded else "failed", message=message,
                download_failed=download_errors.get("huaban", {}).get("count", 0),
                blocked_skipped=huaban_blocked_skipped, blocked_hosts=sorted(huaban_blocked_hosts),
                download_succeeded=huaban_download_succeeded, download_duplicates=huaban_download_duplicates,
            )
            if message not in source_result.setdefault("warnings", []):
                source_result["warnings"].append(message)
            if huaban_blocked_skipped:
                job["warnings"].append(f"花瓣：{huaban_blocked_skipped} 张候选图因同一图片CDN已被拦截而未请求，其他CDN和图源继续。")
        if event.is_set():
            raise InterruptedError()
        if not job["items"]:
            raise RuntimeError("找到了候选图，但图片下载均未成功")
        new_items = [item for item in job['items'] if item['id'] not in prior_ids]
        can_analyze = not (batched and context.get('model_error'))
        if request.precision.enabled and new_items and can_analyze:
            from precision_search import review_candidates
            from ai_engine import AIError
            progress(job, 'classifying', '正在对照参考图、排除项与反馈筛选候选', 0, len(new_items))
            def review_progress(done, total):
                progress(job, 'classifying', f'已复核 {done}/{total} 张候选', done, total)
            def review_count(*args, **kwargs):
                job['ai_request_count'] += 1
                write_job(job)
            reviews = []
            review_cancelled = False
            try:
                reviews = review_candidates(
                    request.brief, new_items, request.precision, directory / 'precision',
                    reference_images=request._reference_images, feedback_examples=request._feedback_examples,
                    mode=request.ai_mode, api_config=model_kwargs.get('api_config'), cancel_event=event,
                    on_request=review_count, on_progress=review_progress,
                    categories=job['plan'].get('categories', []),
                )
            except Exception as exc:
                reviews = getattr(exc, 'partial_items', [])
                review_cancelled = event.is_set()
                message = str(exc)[:240] if isinstance(exc, AIError) else '模型复核未完成，请检查模型设置后重试'
                if not review_cancelled:
                    job['warnings'].append('精准筛选未完成，未复核图片留待确认：' + message)
                    context['model_error'] = True
            mapping = {item['id']: item for item in reviews}
            for item in job['items']:
                review = mapping.get(item['id'])
                if review:
                    item['precision_review'] = review
                    item['analysis_status'] = 'complete'
                    for key in ('score', 'reason', 'category', 'tags', 'palette'):
                        if key in review:
                            item[key] = review[key]
            job['items'].sort(key=lambda item: item.get('score') if item.get('score') is not None else -1, reverse=True)
            _select_job_items(job)
            if review_cancelled:
                raise InterruptedError()
        elif request.ai_mode in {"codex", "api"} and new_items and can_analyze:
            progress(job, "classifying", "AI 正在看图，判断相关性和分类", 0, len(new_items))
            try:
                def notify(*args, **kwargs):
                    if args and isinstance(args[0], dict):
                        detail = args[0]
                        message = str(detail.get("message", "AI 正在分析参考图"))
                        done = int(detail.get("done", 0))
                    elif args and isinstance(args[0], int):
                        done = args[0]
                        message = f"AI 已分析 {done}/{len(new_items)} 张参考图"
                    else:
                        message = str(kwargs.get("message", args[0] if args else "AI 正在分析参考图"))
                        done = int(kwargs.get("done", args[1] if len(args) > 1 and isinstance(args[1], int) else 0))
                    progress(job, "classifying", message, done, len(new_items))
                classified = classify_images(request.brief, new_items, job["plan"].get("categories", []), directory / "ai", cancel_event=event, on_progress=notify, **model_kwargs)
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
                context['model_error'] = True
        if event.is_set():
            raise InterruptedError()
        pending = sum(item["analysis_status"] != "complete" for item in job["items"])
        status = "partial" if job["warnings"] or (request.ai_mode in {"codex", "api"} and pending) else "complete"
        message = f"已保存 {len(job['items'])} 张参考图"
        if request.ai_mode in {"codex", "api"} and pending:
            message += f"，{pending} 张待 AI 分类"
        if request.precision.enabled:
            accepted_count = len(_importable_items(job))
            message = f"已复核 {len(job['items']) - pending}/{len(job['items'])} 张候选，匹配 {accepted_count}/{request.limit} 张；不足数量不放宽条件"
        if not batched and request.eagle_import and (not request.precision.enabled or _importable_items(job)):
            progress(job, 'syncing', '正在导入 Eagle', 0, len(job['items']))
            run_eagle(job_id, request.eagle_folder_name, final_status=status)
            job = read_job(job_id)
        else:
            if not batched and request.eagle_import:
                job['eagle'] = {'status': 'skipped', 'message': '暂无通过筛选的图片，未写入 Eagle', 'total': 0, 'imported': 0}
            finish(status, message, len(job["items"]), request.limit)
    except InterruptedError:
        finish("cancelled", f"已停止，保留 {len(job['items'])} 张已采集图片", len(job["items"]), request.limit)
    except Exception as exc:
        job["warnings"].append(str(exc)[:400])
        finish("failed", "采集未完成，请查看提示", len(job["items"]), request.limit)
    return job


app = FastAPI(title="参考图工作台", version=VERSION, docs_url='/docs', redoc_url=None,
              description="本机参考图搜集、视觉分类和 Eagle 整理。创建任务异步返回 ID，随后查询进度。")


@app.exception_handler(RequestValidationError)
async def safe_validation_error(request: Request, error: RequestValidationError):
    if request.url.path.startswith(('/api/settings/ai', '/api/art-collector/')):
        details = [{key: entry[key] for key in ['loc', 'msg', 'type']} for entry in error.errors()]
        return JSONResponse({'detail': details}, status_code=422)
    return await request_validation_exception_handler(request, error)


def _redact_secret_text(value: str) -> str:
    text = str(value or "")
    for key, secret in os.environ.items():
        if secret and any(word in key.lower() for word in ("token", "password", "secret", "api_key", "apikey")):
            text = text.replace(secret, "[已隐藏]")
    text = re.sub(r'(?i)\b(cookie|set-cookie)\s*:\s*[^\r\n]+', r'\1: [已隐藏]', text)
    text = re.sub(r'(?i)\b(authorization)\s*[=:]\s*(?:Bearer\s+|Basic\s+)?[^\s;,\"<>]+', r'\1=[已隐藏]', text)
    text = re.sub(r'(?i)\b(SUB|PHPSESSID|SESSDATA|csrftoken|csrf[_-]?token|xsrf[_-]?token|cookie|password|[\w-]*token|api[_-]?key|secret)\s*[=:]\s*[^\s;&,\"<>]+',
                  r'\1=[已隐藏]', text)
    text = re.sub(r'(?i)(https?://)[^/\s@]+@', r'\1[已隐藏]@', text)
    return text[:300]


def _safe_error_message(exc: Exception, fallback: str, allow_types: tuple[type[BaseException], ...] = ()) -> str:
    if allow_types and isinstance(exc, allow_types):
        return _redact_secret_text(str(exc)) or fallback
    return f"{fallback}（{type(exc).__name__}）"


def eagle_status() -> dict:
    from eagle_bridge import EagleClient
    with EagleClient(timeout=2) as client:
        value = client.status()
    return {'available': value['connected'], 'library_name': value.get('library', {}).get('name', ''),
            'detail': '已连接 Eagle 当前素材库' if value['connected'] else value.get('error', 'Eagle 未连接')}


def run_eagle(job_id: str, folder_name: str = '', final_status: str | None = None, selected_ids: list[str] | None = None) -> dict:
    from eagle_bridge import EagleClient, EagleError
    job = read_job(job_id)
    import_items = _importable_items(job)
    if selected_ids is not None:
        allowed = set(selected_ids)
        import_items = [item for item in import_items if item.get('id') in allowed]
        if not import_items or len({item.get('id') for item in import_items}) != len(allowed):
            raise HTTPException(400, '没有可导入的视觉搜索结果')
    if not import_items:
        raise HTTPException(400, '没有通过筛选的图片；请先确认待选结果')
    import_total = len(import_items)
    original_status = final_status or (job['status'] if job['status'] not in ACTIVE else 'partial')
    job['owner_pid'] = os.getpid()
    job['eagle'] = {'status': 'importing', 'message': '正在准备 Eagle 合集并导入图片', 'total': import_total, 'imported': 0}
    progress(job, 'syncing', '正在导入 Eagle', 0, import_total)
    def on_progress(detail):
        job['eagle'].update(message=detail.get('message', '正在导入 Eagle'), imported=detail.get('confirmed', 0))
        progress(job, 'syncing', job['eagle']['message'], job['eagle']['imported'], import_total)
    try:
        with EagleClient() as client:
            target = {}
            if job.get('eagle_folder_id'):
                target['folder_id'] = job['eagle_folder_id']
            if job.get('eagle_subfolder_id'):
                target['subfolder_id'] = job['eagle_subfolder_id']
            if job.get('eagle_library_path'):
                target['library_path'] = job['eagle_library_path']
            # Keep the full collection in its manifest. Only the bridge receives
            # the user's selection, so another import can pick remaining items.
            result = client.sync_job({**job, 'items': import_items}, job_dir(job_id) / 'eagle', folder_name=folder_name, on_progress=on_progress, **target)
        complete = result['status'] == 'complete'
        job['eagle'] = {**result, 'status': 'complete' if complete else 'partial',
                        'imported': result['confirmed'],
                        'skipped': max(0, result['confirmed'] - result['newly_submitted']),
                        'message': f"Eagle 已确认 {result['confirmed']}/{result['total']} 张图片入库"}
        if selected_ids is not None:
            job['eagle']['result_ids'] = list(dict.fromkeys(selected_ids))
        if not complete:
            original_status = 'partial'
            job['warnings'].append('Eagle 尚未全部确认入库，原图和同步状态已保留')
    except Exception as exc:
        safe_msg = _safe_error_message(exc, "Eagle 导入失败", allow_types=(EagleError,))
        job['eagle'] = {'status': 'failed', 'message': safe_msg, 'imported': 0, 'total': import_total}
        job['warnings'].append('Eagle 导入未完成：' + safe_msg)
        original_status = 'partial'
    progress(job, original_status, f"已保存 {len(job['items'])} 张参考图；" + job['eagle']['message'], len(job['items']), job.get('result_limit', job.get('limit', len(job['items']))))
    return job['eagle']


@app.middleware("http")
async def local_only(request: Request, call_next):
    raw_host = request.headers.get("host", "").strip()
    try:
        parsed_host = (urlsplit("//" + raw_host).hostname or "").lower() if raw_host else ""
    except ValueError:
        parsed_host = ""
    if parsed_host not in {"127.0.0.1", "localhost", "::1", "testserver"}:
        return JSONResponse({"detail": "仅允许本机访问"}, status_code=403)
    origin = request.headers.get("origin")
    if origin and origin.strip().lower() != f"http://{raw_host}".lower():
        return JSONResponse({"detail": "请求来源不匹配"}, status_code=403)
    if request.method.upper() in {"POST", "PATCH", "PUT", "DELETE"}:
        sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
        if sec_fetch_site == "cross-site":
            return JSONResponse({"detail": "拒绝跨站请求"}, status_code=403)
        if not origin:
            referer = request.headers.get("referer")
            if referer:
                try:
                    ref_parsed = urlsplit(referer.strip())
                    ref_host = (ref_parsed.hostname or "").lower()
                    valid_ref = (
                        ref_parsed.scheme.lower() == "http"
                        and ref_host in {"127.0.0.1", "localhost", "::1", "testserver"}
                        and ref_parsed.netloc.lower() == raw_host.lower()
                    )
                except ValueError:
                    valid_ref = False
                if not valid_ref:
                    return JSONResponse({"detail": "请求来源不匹配"}, status_code=403)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = "frame-ancestors 'none'"
    return response


@app.get("/")
def index():
    return FileResponse(ROOT / "static" / "index.html")


app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")

from idea_routes import router as idea_router
app.include_router(idea_router)

from art_collector_routes import router as art_collector_router, status as daily_status
app.include_router(art_collector_router)


@app.get('/api/onboarding/status')
def onboarding_status(refresh: bool = False):
    from art_collector.config import Config, DEFAULT_AUTO_RUN
    from art_collector import platform_auth
    from art_collector_routes import _public, schedule_status
    from codex_integration import codex_readiness, REPO_URL
    native = 'macos' if sys.platform == 'darwin' else 'windows' if sys.platform == 'win32' else 'linux'
    eagle = {'online': False, 'library_name': ''}
    auth = {'pixiv_logged_in': False, 'weibo_logged_in': False, 'xhs_online': False, 'chrome_available': False}
    schedule = {'times': [], **DEFAULT_AUTO_RUN, 'installed': False}
    try:
        value = eagle_status()
        eagle = {'online': bool(value.get('available')), 'library_name': str(value.get('library_name') or '')}
    except Exception:
        pass
    try:
        config = Config(root=os.environ.get('ART_COLLECTOR_ROOT') or ROOT / 'art_collector_bundle',
                        data_dir=platform_auth.data_directory())
        schedule = schedule_status(config)
        value = platform_auth.get_all_status(config, refresh=refresh)
        auth = {'pixiv_logged_in': bool(value.get('pixiv', {}).get('logged_in')),
                'weibo_logged_in': bool(value.get('weibo', {}).get('logged_in')),
                'xhs_online': bool(value.get('xiaohongshu', {}).get('online')),
                'chrome_available': bool(value.get('chrome_available'))}
    except Exception:
        pass
    return _public({'version': VERSION, 'os': native, 'root_dir': str(ROOT),
                    'python_executable': sys.executable, 'mcp_entry': str(ROOT / 'reference_mcp.py'),
                    'codex_cli': codex_readiness(ROOT, sys.executable), 'eagle': eagle, 'auth': auth,
                    'platform_status': value if 'value' in locals() else {},
                    'platforms': (value.get('platforms', {}) if 'value' in locals() else {}),
                    'checked_at': (value.get('checked_at') if 'value' in locals() else None),
                    'schedule': schedule, 'github_repo': REPO_URL,
                    'install_commands': {
                        'windows_ps1': 'irm https://raw.githubusercontent.com/XwenQing/visual-reference-hub/main/scripts/install.ps1 | iex',
                        'macos_sh': 'curl -fsSL https://raw.githubusercontent.com/XwenQing/visual-reference-hub/main/scripts/install.sh | bash'}})


@app.get("/api/status")
def status(refresh: bool = False):
    from ai_engine import ai_status
    import api_settings
    config = api_settings.public_config()
    browser = {"enabled": bool(os.getenv("HUABAN_BROWSER_CDP_PORT")), "connected": False,
               "page_open": False, "login_verified": False, "detail": "未启用专用花瓣浏览器"}
    if browser["enabled"]:
        try:
            from huaban_browser import HuabanBrowserBridge
            bridge = HuabanBrowserBridge(
                port=int(os.getenv("HUABAN_BROWSER_CDP_PORT", "9335")),
                config_dir=os.getenv("HUABAN_BROWSER_CONFIG_DIR", "") or None,
            )
            browser = {"enabled": True, **bridge.status(),
                       "detail": "专用花瓣浏览器已连接；登录状态由搜索时确认"}
            if not browser["connected"]:
                browser["detail"] = "专用花瓣浏览器未连接；请启动专用浏览器并登录花瓣"
        except Exception:
            browser["detail"] = "专用花瓣浏览器不可用；请打开已登录的 9335 浏览器"
    try:
        from social_collectors import service_status as social_status
        social = social_status(refresh=refresh)
    except Exception:
        social = {}
    try:
        from art_collector.config import Config
        from art_collector import platform_auth
        platform_config = Config(root=os.environ.get('ART_COLLECTOR_ROOT') or ROOT / 'art_collector_bundle',
                                 data_dir=platform_auth.data_directory())
        platform_status = platform_auth.get_all_status(platform_config, refresh=refresh)
    except Exception:
        platform_status = {}
    return {"app": "visual-reference-hub", "ai": ai_status(),
            "ai_api": {'available': config['available'], 'provider': 'api', 'model': config['model'],
                       'detail': '已配置中转站或模型 API' if config['available'] else '模型 API 尚未配置完整'},
            'eagle': eagle_status(), 'huaban_browser': browser, 'social_collectors': social,
            'platform_status': platform_status, 'platforms': platform_status.get('platforms', {}),
            'checked_at': platform_status.get('checked_at'), 'default_ai_mode': 'api',
            "sources": [{"id": key, **value} for key, value in SOURCES.items()], "version": VERSION}


@app.get('/api/source-capabilities')
def source_capabilities():
    from collectors import source_capabilities as capabilities
    return capabilities()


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
    overview = collection_action(lambda eagle: eagle.overview())
    return {**overview, 'collections': [
        {**folder, 'child_names': [
            child['name'].strip() for child in folder.get('children') or []
            if isinstance(child, dict) and isinstance(child.get('name'), str) and child['name'].strip()
        ][:4]} for folder in overview.get('collections', [])
    ]}


def _summary_count(value, default=0):
    try:
        return max(0, int(value)) if value is not None else default
    except (TypeError, ValueError, OverflowError):
        return default


def _workbench_daily():
    empty = {'available': False, 'pending_count': 0, 'schedule_times': [],
             'latest_imported': None, 'daily_folder_total': None}
    try:
        # Match the daily router's directory precedence without creating missing state.
        root = Path(os.environ.get('ART_COLLECTOR_ROOT') or ROOT / 'art_collector_bundle')
        data = Path(os.environ.get('ART_COLLECTOR_DATA_DIR') or
                    Path(os.environ.get('REFERENCE_HUB_DATA') or ROOT / 'data') / 'art_collector').expanduser()
        if not (root / 'config').is_dir() or not data.is_dir():
            return empty
        daily = daily_status()
        health = daily.get('eagle') or {}
        counts = daily.get('eagle_folder_counts') or {}
        if not health.get('online') or not health.get('folders_complete') or not counts.get('folders'):
            return empty
        runs = daily.get('runs') or []
        latest = (runs[0].get('totals') or {}).get('imported') if runs else None
        return {'available': True, 'pending_count': _summary_count(daily.get('pending_count')),
                'schedule_times': [value for value in (daily.get('schedule') or {}).get('times', [])
                                   if isinstance(value, str) and re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', value)],
                'latest_imported': _summary_count(latest, None),
                'daily_folder_total': _summary_count(counts.get('total'), None)}
    except Exception:
        # Status is optional; exception messages may contain credentials or signed URLs.
        return empty


def _workbench_jobs():
    with LOCK:
        entries = {job['id']: job for job in jobs()}
        for search_id, (cached_at, record) in VISUAL_RESULTS.items():
            context = VISUAL_CONTEXT.get(search_id) or {}
            if cached_at <= time.time() - 60 * 60 and not _visual_context_active(context, record):
                continue
            # External searches persist their collector job; count that job only once.
            identifier = record.get('external_job_id') or search_id
            if identifier not in entries:
                entries[identifier] = {
                    'status': record.get('status', ''),
                    'created_at': context.get('created_at') or
                                  datetime.fromtimestamp(cached_at, ZoneInfo('Asia/Shanghai')).isoformat(),
                }
        latest = max(entries.values(), key=lambda job: str(job.get('created_at') or ''), default={})
        return {'total': len(entries),
                'active': sum(job.get('status') in ACTIVE | {'running', 'waiting'} for job in entries.values()),
                'latest_status': latest.get('status', '')}


@app.get('/api/workbench/summary')
def workbench_summary():
    eagle = {'available': False, 'library_name': '', 'collection_count': 0, 'total_items': 0}
    try:
        overview = eagle_collections()
        if overview.get('available', True):
            collections = overview.get('collections') or []
            folders = collections or overview.get('folders') or []
            eagle = {'available': True, 'library_name': overview.get('library_name') or '',
                     'collection_count': len(collections),
                     'total_items': sum(_summary_count(folder.get('total_count') if folder.get('total_count') is not None
                                                       else folder.get('image_count')) for folder in folders)}
    except Exception:
        # EagleError, HTTPException and configuration failures all use the same safe defaults.
        pass
    return {'version': VERSION, 'eagle': eagle, 'jobs': _workbench_jobs(), 'daily': _workbench_daily()}


def _art_collector_data_dir() -> Path:
    if os.environ.get("ART_COLLECTOR_DATA_DIR"):
        return Path(os.environ["ART_COLLECTOR_DATA_DIR"]).expanduser()
    if os.environ.get("REFERENCE_HUB_DATA"):
        return Path(os.environ["REFERENCE_HUB_DATA"]).expanduser() / "art_collector"
    return DATA / "art_collector"


@app.get('/api/evolution/preferences')
def evolution_preferences():
    from types import SimpleNamespace
    from art_collector.config import Config
    from art_collector.evolution_engine import EvolutionEngine
    from art_collector.storage import Storage
    from art_collector_routes import _public
    data_dir = _art_collector_data_dir()
    root = Path(os.environ.get('ART_COLLECTOR_ROOT') or ROOT / 'art_collector_bundle')
    if (root / 'config').is_dir():
        engine = EvolutionEngine(Config(root=root, data_dir=data_dir))
        if data_dir.exists():
            storage = Storage(data_dir)
            try:
                prefs = engine.summarize_preferences()
                recommended = engine.recommend_queries(storage, limit=6)
            finally:
                storage.close()
        else:
            prefs = engine.summarize_preferences()
            recommended = engine.recommend_queries(None, limit=6)
        return _public({**prefs, 'recommended_queries': recommended})
    engine = EvolutionEngine(SimpleNamespace(data_dir=data_dir))
    prefs = engine.summarize_preferences()
    return _public({**prefs, 'recommended_queries': engine.recommend_queries(None, limit=6)})


@app.get('/api/eagle/search')
def search_eagle_items(q: str = Query(min_length=1, max_length=200),
                       library_key: str = Query(default='', max_length=100),
                       limit: int = Query(default=60, ge=1, le=200),
                       offset: int = Query(default=0, ge=0, le=10000)):
    return collection_action(lambda eagle: eagle.search(q, library_key=library_key, limit=limit, offset=offset))


@app.post('/api/reference-images', status_code=201)
async def upload_reference_image(file: UploadFile = File(...)):
    """Store a short-lived, EXIF-free query image outside job manifests."""
    from image_features import ImageInputError, cleanup_uploads, public_metadata, save_uploaded_image

    cleanup_uploads(DATA)
    try:
        raw = await file.read(20 * 1024 * 1024 + 1)
        metadata = save_uploaded_image(raw, DATA, filename=file.filename or '', content_type=file.content_type or '')
    except ImageInputError as exc:
        raise HTTPException(400, str(exc)) from None
    finally:
        await file.close()
    image_id = metadata['image_id']
    return {
        **public_metadata(metadata),
        'url': f'/api/reference-images/{image_id}',
        'thumbnail_url': f'/api/reference-images/{image_id}/thumbnail',
    }


def _uploaded_image_or_400(image_id: str) -> dict:
    from image_features import ImageInputError, uploaded_image
    try:
        return uploaded_image(DATA, image_id)
    except ImageInputError as exc:
        raise HTTPException(400, str(exc)) from None


def _visual_context_active(context: dict | None, record: dict | None) -> bool:
    return bool(context and record and (context.get('worker_running') or
                record.get('external', {}).get('status') in {'queued', 'searching', 'running'}))


def _freeze_visual_inputs(search_id: str, body, reference_images: list, query_paths: list) -> dict | None:
    needs_images = body.precision.enabled or (body.ai_mode != 'none' and not (body.keywords or body.source_urls))
    if body.batch_count <= 1 or 'external' not in body.targets or not reference_images or not needs_images:
        return None
    parent = VISUAL_ROOT / search_id / 'ai'
    parent.mkdir(parents=True, exist_ok=True)
    owner = tempfile.TemporaryDirectory(prefix='batch-inputs-', dir=parent)
    try:
        remapped, frozen_references = {}, []
        for index, reference in enumerate(reference_images):
            original = str(reference['path'])
            frozen = Path(owner.name) / f'reference-{index}.png'
            shutil.copyfile(original, frozen)
            remapped[original] = str(frozen)
            frozen_references.append({**reference, 'path': str(frozen)})
        return {'owner': owner, 'reference_images': frozen_references,
                'query_paths': [Path(remapped.get(str(path), str(path))) for path in query_paths]}
    except OSError:
        owner.cleanup()
        raise HTTPException(400, '参考图已不可用，请重新上传后重试') from None


def _close_visual_inputs(context: dict) -> None:
    snapshot = context.pop('input_snapshot', None)
    if snapshot:
        snapshot['owner'].cleanup()


def _run_external_visual_search(search_id: str) -> None:
    """Collect from bounded sources, then compare candidates to visual evidence."""
    with LOCK:
        saved_context = VISUAL_CONTEXT.get(search_id)
        cached = VISUAL_RESULTS.get(search_id)
        if not saved_context or not cached or saved_context.get('started'):
            return
        event = saved_context.setdefault('cancel_event', threading.Event())
        if event.is_set():
            return
        saved_context['started'] = True
        saved_context['worker_running'] = True
        context = dict(saved_context)
        response = deepcopy(cached[1]) if cached else None
    if not context or response is None:
        return
    body = context['body']
    query_paths = [Path(path) for path in context.get('query_paths', []) if path]
    if not query_paths and context.get('query_path'):
        query_paths = [Path(context['query_path'])]
    reference_images = context.get('reference_images', [])
    feedback_examples = context.get('feedback_examples', [])
    brief_parts = [body.text or '根据给定来源寻找设计参考']
    if body.precision.enabled:
        brief_parts += ['重点比较：' + '、'.join(body.precision.focus)]
        if body.precision.must_have:
            brief_parts.append('必须满足：' + body.precision.must_have)
        if body.precision.exclude:
            brief_parts.append('排除：' + body.precision.exclude)
    for index, reference in enumerate(reference_images, 1):
        if reference.get('focus'):
            brief_parts.append(f"参考图{index}（{'反例' if reference.get('role') == 'negative' else '正例'}）：{reference['focus']}")
    for example in feedback_examples:
        if example.get('reason'):
            brief_parts.append(('不喜欢：' if example.get('role') == 'negative' else '喜欢：') + example['reason'])
    effective_brief = '\n'.join(brief_parts)[:5800]
    input_stack = ExitStack()
    try:
        snapshot = context.get('input_snapshot') or _freeze_visual_inputs(search_id, body, reference_images, query_paths)
        if snapshot:
            input_stack.callback(snapshot['owner'].cleanup)
            reference_images, query_paths = snapshot['reference_images'], snapshot['query_paths']
        from ai_engine import AIError, plan_brief
        planner = plan_brief
        kwargs: dict[str, Any] = {}
        if body.keywords or body.source_urls:
            plan = {'keywords': body.keywords, 'categories': ['待分类'], 'intent': body.text or '视觉参考'}
        elif body.ai_mode == 'api':
            import api_settings
            from model_api import plan_brief as planner
            try:
                kwargs['api_config'] = api_settings.resolved_config()
            except ValueError as exc:
                raise AIError(str(exc)) from None
            plan = planner(effective_brief, body.sources, min(body.limit, 60), VISUAL_ROOT / search_id / 'ai', image_paths=query_paths, cancel_event=event, **kwargs)
        elif body.ai_mode == 'none':
            words = [word for word in re.split(r'[,，\s]+', body.text) if word][:8]
            if not words:
                raise AIError('关闭模型时，请填写文字描述或外部搜索词后重试。')
            plan = {'keywords': list(dict.fromkeys(words)), 'categories': ['待分类'], 'intent': body.text}
        else:
            plan = planner(effective_brief, body.sources, min(body.limit, 60), VISUAL_ROOT / search_id / 'ai', image_paths=query_paths, cancel_event=event, **kwargs)
        if event.is_set():
            raise InterruptedError()
        response['plan'] = plan
        response['keywords'] = plan.get('keywords', [])
        response['external'] = {'status': 'searching', 'items': [], 'total': 0, 'keywords': response['keywords'], 'ai_mode': body.ai_mode}
        response['status'] = 'searching'
        with LOCK:
            VISUAL_RESULTS[search_id] = (time.time(), deepcopy(response))
        brief = effective_brief if body.precision.enabled else (body.text or plan.get('intent') or '视觉参考')
        if len(brief.strip()) < 2:
            brief = '寻找' + brief.strip()
        job_request = NewJob(brief=brief, keywords=plan.get('keywords', []), sources=body.sources,
                             limit=min(body.limit, 60), batch_count=body.batch_count,
                             ai_mode=body.ai_mode if body.precision.enabled else 'none',
                             eagle_import=False, source_urls=body.source_urls, precision=body.precision,
                             discover_following=body.discover_following, max_following_authors=body.max_following_authors,
                             pixiv_cookies=body.pixiv_cookies)
        job_request._preplanned = plan
        job_request._reference_images = reference_images
        job_request._feedback_examples = feedback_examples
        job_request._prior_feedback = context.get('prior_feedback', {})
        with LOCK:
            if event.is_set():
                raise InterruptedError()
            job = make_job(job_request)
            CANCEL[job['id']] = event
            job['feedback_used'] = [{'role': example['role'], 'reason': example.get('reason', '')} for example in feedback_examples]
            write_job(job)
            response['external_job_id'] = job['id']
            VISUAL_RESULTS[search_id] = (time.time(), deepcopy(response))
        result = execute_job(job['id'], job_request)
        selection = _visual_job_results(result)
        external_items = selection['external_results']
        response['external'] = {'status': 'cancelled' if result['status'] == 'cancelled'
                               else 'complete' if result['status'] in {'complete', 'partial'} else 'failed',
                                'items': external_items, 'total': len(external_items), 'keywords': response['keywords'],
                                'job_id': job['id'], 'batches': result.get('batches', {}),
                                'cancel_requested': event.is_set()}
        response.update(selection)
        response['warnings'] = list(dict.fromkeys(response.get('warnings', []) + result.get('warnings', [])))
        response['cancel_requested'] = event.is_set()
        response['status'] = ('cancelled' if result['status'] == 'cancelled' else
                              'complete' if response['external']['status'] == 'complete' else 'partial')
    except InterruptedError:
        response['status'] = 'cancelled'
        response['cancel_requested'] = True
        response['external'] = {**response.get('external', {}), 'status': 'cancelled',
                                'cancel_requested': True, 'message': '已停止，已保存的结果保留。'}
    except Exception as exc:
        from ai_engine import AIError
        # AIError deliberately contains safe interface messages. Arbitrary
        # provider/runtime exceptions can contain private paths or credentials.
        message = str(exc)[:300] if isinstance(exc, AIError) else '外部搜索未完成，请检查模型和图源设置，补充描述或搜索词后重试。'
        response['external'] = {'status': 'failed', 'items': [], 'total': 0, 'message': message,
                                'keywords': response.get('keywords', []), 'ai_mode': body.ai_mode}
        response['warnings'] = list(dict.fromkeys(response.get('warnings', []) + ['外部图文搜索未完成：' + message]))
        response['status'] = 'partial' if response.get('local_results') else 'failed'
        if event.is_set():
            response['status'] = 'cancelled'
            response['cancel_requested'] = True
            response['external'].update(status='cancelled', cancel_requested=True)
    finally:
        input_stack.close()
        with LOCK:
            current_context = VISUAL_CONTEXT.get(search_id)
            if current_context and current_context.get('cancel_event') is event:
                current_context['worker_running'] = False
                current_context.pop('input_snapshot', None)
                VISUAL_RESULTS[search_id] = (time.time(), deepcopy(response))


@app.get('/api/reference-images/{image_id}')
def reference_image(image_id: str):
    from image_features import ImageInputError, uploaded_image
    try:
        value = uploaded_image(DATA, image_id)
    except ImageInputError as exc:
        raise HTTPException(404, str(exc)) from None
    return FileResponse(value['path'], media_type=value.get('mime_type') or 'image/png')


@app.get('/api/reference-images/{image_id}/thumbnail')
def reference_image_thumbnail(image_id: str):
    from image_features import ImageInputError, uploaded_image
    try:
        value = uploaded_image(DATA, image_id)
    except ImageInputError as exc:
        raise HTTPException(404, str(exc)) from None
    return FileResponse(value['thumbnail_path'], media_type='image/png')


class VisualQueryImage(BaseModel):
    image_id: str = Field(max_length=32)
    crop: dict[str, float] | None = None
    role: str = 'positive'
    focus: str = Field(default='', max_length=200)

    @field_validator('role')
    @classmethod
    def valid_role(cls, value):
        if value not in {'positive', 'negative'}:
            raise ValueError('参考图用途应为正例或反例')
        return value

    @field_validator('image_id')
    @classmethod
    def clean_image_id(cls, value):
        if not isinstance(value, str) or not re.fullmatch(r'[a-f0-9]{32}', value.strip()):
            raise ValueError('图片编号无效')
        return value.strip()

    @field_validator('crop')
    @classmethod
    def clean_crop(cls, value):
        if value is None:
            return None
        if set(value) != {'x', 'y', 'width', 'height'}:
            raise ValueError('裁剪区域格式无效')
        if any(not math.isfinite(number) for number in value.values()):
            raise ValueError('裁剪区域格式无效')
        x, y, width, height = value['x'], value['y'], value['width'], value['height']
        if not (0 <= x < 1 and 0 <= y < 1 and 0 < width <= 1 and 0 < height <= 1 and x + width <= 1 and y + height <= 1):
            raise ValueError('裁剪区域超出图片范围')
        return value


class VisualSearchRequest(BaseModel):
    @model_validator(mode="before")
    @classmethod
    def expand_board_input(cls, value):
        from source_discovery import expand_board_mentions
        return expand_board_mentions(value, "text")

    image_id: str | None = Field(default=None, max_length=32)
    text: str = Field(default='', max_length=200)
    crop: dict[str, float] | None = None
    images: list[VisualQueryImage] | None = Field(default=None, min_length=1, max_length=4)
    targets: list[str] = Field(default_factory=lambda: ['eagle'], min_length=1, max_length=2)
    sources: list[str] = Field(default_factory=lambda: ['pinterest', 'artstation'], max_length=len(SOURCES))
    library_key: str = Field(default='', max_length=100)
    limit: int = Field(default=60, ge=1, le=200)
    batch_count: int = Field(default=1, ge=1, le=10, strict=True)
    offset: int = Field(default=0, ge=0, le=10000)
    ai_mode: str = Field(default='api', description='外部搜索使用 api、codex 或 none')
    keywords: list[str] = Field(default_factory=list, max_length=12, description='手动搜索词；提供后跳过模型直接采集')
    source_urls: list[str] = Field(default_factory=list, max_length=10)
    discover_following: bool = False
    max_following_authors: int = Field(default=3, ge=1, le=10)
    precision: PrecisionOptions = Field(default_factory=PrecisionOptions)

    pixiv_cookies: str = Field(default='', max_length=2000, repr=False)

    @field_validator('source_urls')
    @classmethod
    def clean_source_urls(cls, value):
        return NewJob.clean_source_urls(value)

    @field_validator('keywords')
    @classmethod
    def clean_visual_keywords(cls, value):
        if any(len(word) > 200 for word in value):
            raise ValueError('每个搜索词不能超过 200 字')
        return list(dict.fromkeys(word.strip() for word in value if word.strip()))

    @field_validator('image_id')
    @classmethod
    def clean_image_id(cls, value):
        if value is None or not value.strip():
            return None
        return VisualQueryImage.clean_image_id(value)

    @field_validator('text')
    @classmethod
    def clean_visual_text(cls, value):
        return value.strip()

    @field_validator('crop')
    @classmethod
    def clean_crop(cls, value):
        return VisualQueryImage.clean_crop(value)

    @field_validator('targets')
    @classmethod
    def valid_visual_targets(cls, value):
        values = list(dict.fromkeys(item.strip().lower() for item in value if isinstance(item, str) and item.strip()))
        if not values or any(item not in _VISUAL_TARGETS for item in values):
            raise ValueError('视觉搜索目标不支持')
        return values

    @field_validator('sources')
    @classmethod
    def valid_visual_sources(cls, value):
        values = list(dict.fromkeys(item.strip().lower() for item in value if isinstance(item, str) and item.strip()))
        if any(item not in SOURCES for item in values):
            raise ValueError('外部图源不支持')
        return values

    @field_validator('ai_mode')
    @classmethod
    def valid_visual_ai_mode(cls, value):
        if value not in {'api', 'codex', 'none'}:
            raise ValueError('AI 模式不支持')
        return value

    @model_validator(mode='after')
    def require_visual_query(self):
        if self.images is not None:
            if self.image_id or self.crop:
                raise ValueError('images 与 image_id/crop 不能同时提供')
            image_ids = [image.image_id for image in self.images]
            if len(set(image_ids)) != len(image_ids):
                raise ValueError('查询图片不能重复')
        has_images = any(image.role == 'positive' for image in self.images) if self.images is not None else bool(self.image_id)
        if not has_images and not self.text and not self.keywords and not self.source_urls:
            raise ValueError('请提供正向参考图、搜索描述、搜索词或来源链接')
        if 'external' in self.targets and not self.sources:
            raise ValueError('请至少选择一个外部图源')
        if self.precision.enabled and self.ai_mode == 'none':
            raise ValueError('精准筛选需要模型看图，请选择模型 API 或本机 Codex')
        if self.precision.enabled and 'external' not in self.targets:
            raise ValueError('精准筛选用于外部候选图，请开启外部平台')
        if self.source_urls:
            from collectors import source_url_type
            for url in self.source_urls:
                source = source_url_type(url)
                if not source:
                    raise ValueError('来源链接不支持；可填写花瓣画板、Behance/ArtStation/Pixiv 作者或作品、Pinterest Pin/画板、X/微博公开帖子、微博作者主页、小红书笔记或抖音作品/分享短链')
                if source not in self.sources:
                    raise ValueError(f'已填写 {SOURCES[source]["label"]} 链接，请同时选择该图源')
            if 'external' not in self.targets:
                raise ValueError('来源链接用于外部搜索，请开启外部平台')
        if self.discover_following and not self.source_urls:
            raise ValueError('关注扩展需要提供支持的作者主页链接')
        if self.crop is not None:
            if not self.image_id:
                raise ValueError('请上传图片后再指定裁剪区域')
            keys = set(self.crop)
            if keys != {'x', 'y', 'width', 'height'} or any(not isinstance(self.crop[key], (int, float)) for key in keys):
                raise ValueError('裁剪区域格式无效')
            if any(self.crop[key] < 0 or self.crop[key] > 1 for key in keys) or self.crop['width'] <= 0 or self.crop['height'] <= 0:
                raise ValueError('裁剪区域范围无效')
        return self


@app.post('/api/visual-searches')
def visual_search(body: VisualSearchRequest):
    """Run the local Pillow recall and return a stable external-search slot."""
    specs = body.images if body.images is not None else ([VisualQueryImage(image_id=body.image_id, crop=body.crop)] if body.image_id else [])
    query_paths: list[str] = []
    reference_images: list[dict] = []
    for spec in specs:
        query_image = _uploaded_image_or_400(spec.image_id)
        query_path = query_image['path']
        if spec.crop:
            from image_features import ImageInputError, crop_image
            try:
                query_path = crop_image(query_path, spec.crop)
            except ImageInputError as exc:
                raise HTTPException(400, str(exc)) from None
        reference_images.append({'path': query_path, 'role': spec.role, 'focus': spec.focus})
        if spec.role == 'positive':
            query_paths.append(query_path)
    query_path = query_paths[0] if query_paths else None
    search_id = uuid.uuid4().hex
    local_text = body.text or (' '.join(body.keywords)[:200] if not query_paths else '')
    query_images = ([{key: value for key, value in image.model_dump().items()
                      if key not in {'role', 'focus'} or key in image.model_fields_set} for image in body.images]
                    if body.images is not None else ([{'image_id': body.image_id, 'crop': body.crop}] if body.image_id else []))
    response = {
        'id': search_id,
        'status': 'running',
        'query': {'image_id': body.image_id, 'text': body.text, 'local_text': local_text, 'targets': body.targets, 'crop': body.crop, 'images': query_images, 'image_count': len(query_images), 'ai_mode': body.ai_mode, 'sources': body.sources,
                  'source_urls': body.source_urls, 'precision': body.precision.model_dump(),
                  'discover_following': body.discover_following, 'max_following_authors': body.max_following_authors,
                  'batch_count': body.batch_count},
        'image_count': len(query_images),
        'eagle': {'status': 'not_requested', 'items': [], 'total': 0},
        'external': {'status': 'not_requested', 'items': [], 'total': 0},
        'warnings': [],
    }
    if 'eagle' in body.targets and (query_paths or local_text):
        visual_kwargs = {'text': local_text, 'library_key': body.library_key,
                         'limit': body.limit, 'offset': body.offset}
        if body.images is not None and query_paths:
            visual_kwargs['image_paths'] = query_paths
        else:
            visual_kwargs['image_path'] = query_path
        result = collection_action(lambda eagle: eagle.visual_search(**visual_kwargs))
        response['eagle'] = {**result, 'status': 'complete'}
        response['local_results'] = result.get('items', [])
        response['scanned_count'] = result.get('scanned_count', 0)
    elif 'eagle' in body.targets:
        response['eagle'] = {'status': 'skipped', 'items': [], 'total': 0,
                             'message': '来源链接用于外部搜索；补充文字或正向参考图后可同时搜索 Eagle'}
    if 'external' in body.targets:
        response['external'] = {
            'status': 'queued',
            'items': [],
            'total': 0,
            'message': '正在理解图片并生成外部搜索词。',
            'ai_mode': body.ai_mode,
        }
        response.setdefault('external_results', [])
    response['status'] = 'queued' if 'external' in body.targets else 'complete'
    snapshot = _freeze_visual_inputs(search_id, body, reference_images, query_paths)
    with LOCK:
        # Keep only a short-lived result envelope.  Query images themselves are
        # managed independently by image_features' TTL cleanup.
        cutoff = time.time() - 60 * 60
        for key, (created, cached_record) in list(VISUAL_RESULTS.items()):
            if created <= cutoff and not _visual_context_active(VISUAL_CONTEXT.get(key), cached_record):
                VISUAL_RESULTS.pop(key, None)
                _close_visual_inputs(VISUAL_CONTEXT.pop(key, {}))
        VISUAL_RESULTS[search_id] = (time.time(), deepcopy(response))
        VISUAL_CONTEXT[search_id] = {'body': body, 'created_at': now(), 'query_path': query_path or '', 'query_paths': query_paths,
                                    'reference_images': reference_images, 'feedback_examples': [],
                                    'cancel_event': threading.Event(), 'input_snapshot': snapshot}
        if 'external' in body.targets:
            VISUAL_QUEUE.submit(_run_external_visual_search, search_id)
    return response


@app.get('/api/visual-searches/{search_id}')
def get_visual_search(search_id: str):
    if not re.fullmatch(r'[a-f0-9]{32}', search_id):
        raise HTTPException(404, '视觉搜索不存在')
    with LOCK:
        value = VISUAL_RESULTS.get(search_id)
        record = deepcopy(value[1]) if value else None
        running = _visual_context_active(VISUAL_CONTEXT.get(search_id), record)
        if value and running:
            VISUAL_RESULTS[search_id] = (time.time(), value[1])
    if value is None or (value[0] <= time.time() - 60 * 60 and not running):
        raise HTTPException(404, '视觉搜索不存在或已过期')
    if record.get('external_job_id'):
        try:
            job = public_job(read_job(record['external_job_id']))
        except HTTPException:
            pass
        else:
            # Poll the underlying collection so images appear as each download
            # completes, and saved favorite edits also survive later polls.
            selection = _visual_job_results(job)
            items = selection['external_results']
            external = {**record['external'], 'items': items, 'total': len(items),
                        'progress': job.get('progress', {}), 'job_status': job['status'],
                        'batches': job.get('batches', {}),
                        'cancel_requested': bool(job.get('cancel_requested') or record.get('cancel_requested')),
                        'source_results': job.get('source_results', {})}
            if record['external'].get('status') == 'searching':
                if job['status'] in ACTIVE:
                    external['status'] = 'searching'
                    record['status'] = 'searching'
                else:
                    external['status'] = ('cancelled' if job['status'] == 'cancelled' else
                                          'complete' if job['status'] in {'complete', 'partial'} else 'failed')
                    record['status'] = ('cancelled' if external['status'] == 'cancelled' else
                                        'complete' if external['status'] == 'complete'
                                        else 'partial' if record.get('local_results') else 'failed')
            record.update(**selection, external=external,
                          warnings=list(dict.fromkeys(record.get('warnings', []) + job.get('warnings', []))))
    return record


@app.post('/api/visual-searches/{search_id}/cancel')
def cancel_visual_search(search_id: str):
    """Cancel the external worker, including queued and pre-job planning stages."""
    with LOCK:
        value = VISUAL_RESULTS.get(search_id)
        context = VISUAL_CONTEXT.get(search_id)
        if not value or not context or (value[0] <= time.time() - 60 * 60 and not _visual_context_active(context, value[1])):
            raise HTTPException(404, '视觉搜索不存在或已过期')
        record = deepcopy(value[1])
        if record.get('external', {}).get('status') in {'queued', 'searching', 'running'}:
            event = context.setdefault('cancel_event', threading.Event())
            event.set()
            job_id = record.get('external_job_id')
            if job_id:
                job = read_job(job_id)
                if job['status'] == 'syncing':
                    raise HTTPException(409, 'Eagle 正在确认已提交图片的入库，请等待完成')
                CANCEL.setdefault(job_id, event).set()
            record['cancel_requested'] = True
            record['external']['cancel_requested'] = True
            if not context.get('worker_running') and not job_id:
                record['status'] = 'cancelled'
                record['external'].update(status='cancelled', message='已停止，尚未开始采集。')
                _close_visual_inputs(context)
            VISUAL_RESULTS[search_id] = (time.time(), record)
    return get_visual_search(search_id)


class VisualFeedback(BaseModel):
    result_id: str = Field(min_length=1, max_length=100)
    vote: str
    reason: str = Field(default='', max_length=500)

    @field_validator('vote')
    @classmethod
    def valid_vote(cls, value):
        if value not in {'like', 'dislike', 'none'}:
            raise ValueError('反馈应为喜欢、不喜欢或取消')
        return value


@app.post('/api/visual-searches/{search_id}/feedback')
def visual_feedback(search_id: str, body: VisualFeedback):
    with LOCK:
        value = VISUAL_RESULTS.get(search_id)
        if value is None or value[0] <= time.time() - 60 * 60:
            raise HTTPException(404, '视觉搜索不存在或已过期')
        record = value[1]
        if record.get('external', {}).get('status') in {'queued', 'searching', 'running'}:
            raise HTTPException(409, '请等待外部搜索完成后反馈')
        if not record.get('external_job_id'):
            raise HTTPException(400, '只有外部候选图可以在本次搜索中反馈')
        job = read_job(record['external_job_id'])
        if job['status'] in ACTIVE:
            raise HTTPException(409, '请等待搜索或导入完成后反馈')
        item = next((item for item in job['items'] if item['id'] == body.result_id), None)
        if item is None:
            raise HTTPException(404, '当前搜索没有这张图片')
        if body.vote == 'none':
            item.pop('feedback', None)
        else:
            item['feedback'] = {'vote': body.vote, 'reason': body.reason.strip(), 'updated_at': now()}
            try:
                from types import SimpleNamespace
                from art_collector.evolution_engine import EvolutionEngine
                EvolutionEngine(SimpleNamespace(data_dir=_art_collector_data_dir())).record_visual_feedback(
                    platform=str(item.get('source') or 'unknown'),
                    vote=body.vote,
                    reason=body.reason,
                    category=str(item.get('category') or ''),
                )
            except Exception:
                pass
        selection = _visual_job_results(job)
        write_job(job)
        record.update(selection)
        record['external'] = {**record['external'], 'items': selection['external_results'],
                              'total': len(selection['external_results'])}
        VISUAL_RESULTS[search_id] = (time.time(), deepcopy(record))
    return get_visual_search(search_id)


class VisualExternalRetry(BaseModel):
    keywords: list[str] = Field(default_factory=list, max_length=12)
    text: str | None = Field(default=None, max_length=200)
    sources: list[str] | None = Field(default=None, min_length=1, max_length=len(SOURCES))
    ai_mode: str | None = None
    batch_count: int | None = Field(default=None, ge=1, le=10, strict=True)
    precision: PrecisionOptions | None = None
    source_urls: list[str] | None = Field(default=None, max_length=10)
    discover_following: bool | None = None
    max_following_authors: int | None = Field(default=None, ge=1, le=10)
    pixiv_cookies: str | None = Field(default=None, max_length=2000, repr=False)

    @field_validator('keywords')
    @classmethod
    def clean_keywords(cls, value):
        return VisualSearchRequest.clean_visual_keywords(value)


@app.post('/api/visual-searches/{search_id}/external')
def retry_external_visual_search(search_id: str, body: VisualExternalRetry):
    """Reuse the local recall while collecting edited words or re-reading the image."""
    with LOCK:
        value = VISUAL_RESULTS.get(search_id)
        context = VISUAL_CONTEXT.get(search_id)
        if value is None or context is None or value[0] <= time.time() - 60 * 60:
            raise HTTPException(404, '视觉搜索不存在或已过期')
        record = value[1]
        if context.get('worker_running') or record.get('external', {}).get('status') in {'queued', 'searching', 'running'}:
            raise HTTPException(409, '外部搜索仍在运行，请完成后再重试')
        update = body.model_dump(exclude_none=True)
        original = context['body'].model_dump()
        # Retrying only affects the external query; local items and their recall
        # coverage remain the exact results the user was exploring.
        original.update(update)
        original['targets'] = list(dict.fromkeys(original['targets'] + ['external']))
        try:
            request = VisualSearchRequest(**original)
        except ValueError:
            raise HTTPException(422, '搜索描述、搜索词、图源或模型模式无效') from None
        retained_query_paths = [Path(path) for path in context.get('query_paths', []) if path]
        if not retained_query_paths and context.get('query_path'):
            retained_query_paths = [Path(context['query_path'])]
        if (context.get('reference_images') and request.precision.enabled) or (retained_query_paths and not request.keywords):
            image_ids = ([image.image_id for image in request.images] if request.images is not None
                         else ([request.image_id] if request.image_id else []))
            try:
                for image_id in image_ids:
                    _uploaded_image_or_400(image_id)
            except HTTPException:
                raise HTTPException(400, '查询图片已过期，请重新上传；也可直接填写外部搜索词') from None
            if any(not path.is_file() for path in retained_query_paths):
                raise HTTPException(400, '查询图片已过期，请重新上传；也可直接填写外部搜索词')
        examples_by_id = {example['id']: example for example in context.get('feedback_examples', []) if example.get('id')}
        prior_feedback = dict(context.get('prior_feedback', {}))
        if record.get('external_job_id'):
            prior_job = read_job(record['external_job_id'])
            if prior_job['status'] in ACTIVE:
                raise HTTPException(409, '请等待当前任务或导入完成后重搜')
            for item in prior_job['items']:
                examples_by_id.pop(item['id'], None)
                prior_feedback.pop(item['id'], None)
                feedback = item.get('feedback', {})
                if feedback.get('vote') in {'like', 'dislike'}:
                    prior_feedback[item['id']] = deepcopy(feedback)
                path = Path(item.get('local_path', ''))
                if feedback.get('vote') in {'like', 'dislike'} and path.is_file():
                    examples_by_id[item['id']] = {
                        'id': item['id'], 'path': str(path),
                        'role': 'positive' if feedback['vote'] == 'like' else 'negative',
                        'reason': feedback.get('reason', ''), 'updated_at': feedback.get('updated_at', ''),
                    }
        examples = sorted(examples_by_id.values(), key=lambda example: example.get('updated_at', ''))[-8:]
        response = {**record, 'status': 'queued', 'warnings': [], 'keywords': request.keywords,
                    'cancel_requested': False,
                    'external_results': [], 'review_results': [], 'precision': {'enabled': request.precision.enabled, 'status': 'queued'},
                    'external': {'status': 'queued', 'items': [], 'total': 0,
                                 'keywords': request.keywords, 'ai_mode': request.ai_mode},
                    'query': {**record['query'], 'text': request.text,
                              'sources': request.sources, 'ai_mode': request.ai_mode,
                              'source_urls': request.source_urls, 'precision': request.precision.model_dump(),
                              'discover_following': request.discover_following, 'max_following_authors': request.max_following_authors,
                              'batch_count': request.batch_count}}
        response.pop('external_job_id', None)
        VISUAL_CONTEXT[search_id] = {**context, 'body': request, 'feedback_examples': examples,
                                    'prior_feedback': dict(list(prior_feedback.items())[-200:]),
                                    'cancel_event': threading.Event(), 'started': False, 'worker_running': False,
                                    'input_snapshot': _freeze_visual_inputs(search_id, request, context.get('reference_images', []), retained_query_paths)}
        VISUAL_RESULTS[search_id] = (time.time(), deepcopy(response))
        VISUAL_QUEUE.submit(_run_external_visual_search, search_id)
    return response


class VisualEagleImport(BaseModel):
    result_ids: list[str] = Field(min_length=1, max_length=600)
    folder_name: str = Field(default='', max_length=150, validation_alias=AliasChoices('folder_name', 'eagle_folder_name'))
    folder_id: str = Field(default='', max_length=100, validation_alias=AliasChoices('folder_id', 'eagle_folder_id'))
    subfolder_id: str = Field(default='', max_length=100)
    library_key: str = Field(default='', max_length=100)


@app.post('/api/visual-searches/{search_id}/import-eagle')
def import_visual_to_eagle(search_id: str, body: VisualEagleImport):
    with LOCK:
        result = VISUAL_RESULTS.get(search_id)
        if result is None or result[0] <= time.time() - 60 * 60:
            raise HTTPException(404, '视觉搜索不存在或已过期')
        record = result[1]
        if record.get('external', {}).get('status') in {'queued', 'searching', 'running'}:
            raise HTTPException(409, '外部结果仍在搜索，请稍后再导入')
        job_id = record.get('external_job_id')
        if not job_id:
            raise HTTPException(400, '当前视觉搜索没有可导入的外部结果')
        job = read_job(job_id)
        if job['status'] in ACTIVE:
            raise HTTPException(409, '外部结果仍在搜索或导入，请稍后再导入')
        allowed = {item.get('id') for item in _importable_items(job)}
        selected = list(dict.fromkeys(body.result_ids))
        if not set(selected).issubset(allowed):
            raise HTTPException(400, '选中的搜索结果无效')
        target_body = EagleImport(**{key: value for key, value in body.model_dump().items()
                                     if key != 'result_ids' and value})
        _configure_eagle_import_target(job, target_body)
        original_status = job['status']
        job['eagle'] = {'status': 'queued', 'message': 'Eagle 导入已排队', 'total': len(selected)}
        progress(job, 'syncing', 'Eagle 导入已排队')
        EAGLE_QUEUE.submit(run_eagle, job_id, body.folder_name, original_status, selected)
    return {'status': 'queued', 'job_id': job_id, 'message': '已提交选中结果到 Eagle'}


@app.post('/api/eagle/collections')
def create_collection(body: CollectionCreate):
    return collection_action(lambda eagle: eagle.create(**body.model_dump()))


@app.get('/api/eagle/collections/{folder_id}')
def get_collection(folder_id: str, library_key: str = Query(default='', max_length=100)):
    return collection_action(lambda eagle: eagle.detail(folder_id, library_key=library_key) if library_key else eagle.detail(folder_id))


@app.patch('/api/eagle/collections/{folder_id}')
def edit_collection(folder_id: str, body: CollectionEdit):
    return collection_action(lambda eagle: eagle.update(folder_id, **body.model_dump(exclude_none=True)))


@app.patch('/api/eagle/items/{item_id}')
def star_eagle_item(item_id: str, body: EagleItemEdit):
    def _star_and_record(eagle):
        res = eagle.star(item_id, **body.model_dump())
        if body.starred and isinstance(res, dict) and res.get('starred'):
            try:
                from types import SimpleNamespace
                from art_collector.evolution_engine import EvolutionEngine
                meta = getattr(eagle, '_last_starred_meta', None)
                meta_dict = meta if isinstance(meta, dict) else {}
                EvolutionEngine(SimpleNamespace(data_dir=_art_collector_data_dir())).record_curation_feedback(
                    source='eagle',
                    action='star',
                    category='',
                    tags=meta_dict.get('tags') if isinstance(meta_dict.get('tags'), list) else None,
                    title=str(meta_dict.get('title') or ''),
                )
            except Exception:
                pass
        return res
    return collection_action(_star_and_record)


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
                if (not isinstance(job, dict) or not isinstance(job.get('id'), str)
                        or not isinstance(job.get('status', ''), str)
                        or not isinstance(job.get('items', []), list)
                        or any(not isinstance(item, dict) for item in job.get('items', []))):
                    continue
                # List summaries keep the browser cheap; full items are loaded on selection.
                entries.append({**public_job(job), "item_count": len(job.get("items", [])), "items": []})
            except (ValueError, OSError):
                continue
        return sorted(entries, key=lambda item: str(item.get("created_at", "")), reverse=True)


@app.post("/api/jobs")
def create_job(request: NewJob):
    if request.ai_mode == 'api':
        import api_settings
        if not api_settings.public_config()['available']:
            raise HTTPException(400, '请先配置模型 API，或切换为本机 Codex')
    if request.pinterest_cookies:
        from art_collector.platform_auth import validate_regular_cookie_file
        try:
            resolved = validate_regular_cookie_file(request.pinterest_cookies)
        except ValueError:
            raise HTTPException(400, "Pinterest 登录态文件不存在或不可用") from None
        request.pinterest_cookies = str(resolved)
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
    result_ids: list[str] | None = Field(default=None, min_length=1, max_length=600,
                                        description='仅导入本次任务中明确选中的图片；省略则沿用匹配结果')
    confirm_selection: bool = Field(default=False, strict=True,
                                    description='显式人工确认 result_ids 中的图片，允许覆盖自动筛选')


def _configure_eagle_import_target(job: dict, body: EagleImport) -> None:
    job_id = job['id']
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
        inherited_id = (saved_target or {}).get('root_folder', {}).get('id', '') or job.get('eagle_folder_id', '')
        effective_id = body.folder_id if 'folder_id' in body.model_fields_set else inherited_id
        inherited_sub = (saved_target.get('subfolder_id', '') if saved_target else job.get('eagle_subfolder_id', ''))
        effective_sub = (body.subfolder_id if 'subfolder_id' in body.model_fields_set
                         else inherited_sub if effective_id == inherited_id else '')
        target = resolve_eagle_target(effective_id, effective_sub, body.library_key)
        bound_library = saved_target.get('library_path') if saved_target else job.get('eagle_library_path')
        if bound_library and target['library_path'] != bound_library:
            raise HTTPException(409, '这个搜集记录已绑定 Eagle 素材库，请继续使用原素材库')
        job.update(eagle_folder_id=effective_id, eagle_subfolder_id=effective_sub,
                   eagle_library_key=body.library_key, eagle_library_path=target['library_path'])


@app.post('/api/jobs/{job_id}/eagle')
def import_eagle(job_id: str, body: EagleImport):
    with LOCK:
        job = read_job(job_id)
        if job['status'] in ACTIVE:
            raise HTTPException(409, '请等当前搜集或导入完成')
        selected = list(dict.fromkeys(body.result_ids)) if body.result_ids is not None else None
        if body.confirm_selection and selected is None:
            raise HTTPException(400, '人工确认导入需要明确选择图片')
        selected_set = set(selected) if selected is not None else None
        if selected_set is not None and not selected_set.issubset({item.get('id') for item in job['items']}):
            raise HTTPException(400, '选中的图片不属于当前搜集记录')
        if body.confirm_selection:
            importable = [item for item in job['items'] if item['id'] in selected_set]
        else:
            importable = _importable_items(job)
            if selected_set is not None:
                if not selected_set.issubset({item.get('id') for item in importable}):
                    raise HTTPException(400, '选中的图片尚未确认；请明确选择人工确认导入')
                importable = [item for item in importable if item['id'] in selected_set]
        if not importable:
            raise HTTPException(400, '参考集还没有可导入的图片')
        _configure_eagle_import_target(job, body)
        if body.confirm_selection:
            for item in importable:
                feedback = item.get('feedback')
                if not isinstance(feedback, dict) or feedback.get('vote') != 'like':
                    item['feedback'] = {'vote': 'like', 'reason': '手动选择并导入 Eagle', 'updated_at': now()}
            _select_job_items(job)
        original_status = job['status']
        job['eagle'] = {'status': 'queued', 'message': 'Eagle 导入已排队', 'total': len(importable)}
        if selected is not None:
            job['eagle']['result_ids'] = selected
        progress(job, 'syncing', 'Eagle 导入已排队')
        folder_name = body.folder_name
        if not folder_name.strip() and not (job_dir(job_id) / 'eagle' / 'state.json').exists():
            folder_name = str(job.get('eagle_folder_name') or '')
        if selected is None:
            EAGLE_QUEUE.submit(run_eagle, job_id, folder_name, original_status)
        else:
            EAGLE_QUEUE.submit(run_eagle, job_id, folder_name, original_status, selected)
        return job['eagle']


@app.post('/api/jobs/{job_id}/eagle/selection')
def import_selected_eagle(job_id: str, body: EagleImport):
    if body.result_ids is None or not body.confirm_selection:
        raise HTTPException(400, '一键导入需要明确选择并人工确认图片')
    return import_eagle(job_id, body)


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    job = read_job(job_id)
    if job['status'] == 'syncing':
        raise HTTPException(409, 'Eagle 正在确认已提交图片的入库，请等待完成')
    if job["status"] in ACTIVE:
        CANCEL.setdefault(job_id, threading.Event()).set()
        job['cancel_requested'] = True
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
                category_changed = False
                if body.starred is not None:
                    item["starred"] = body.starred
                if body.category is not None and body.category.strip():
                    item["category"] = body.category.strip()
                    category_changed = True
                if body.starred is True or category_changed:
                    try:
                        from types import SimpleNamespace
                        from art_collector.evolution_engine import EvolutionEngine
                        EvolutionEngine(SimpleNamespace(data_dir=_art_collector_data_dir())).record_curation_feedback(
                            source=str(item.get("source") or "job"),
                            action="star" if body.starred is True else "categorize",
                            category=str(item.get("category") or ""),
                            tags=item.get("tags") if isinstance(item.get("tags"), list) else None,
                            title=str(item.get("title") or ""),
                        )
                    except Exception:
                        pass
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
        tiles.append(f'<article><a href="{source}" target="_blank" rel="noopener noreferrer"><img src="{filename}" loading="lazy" alt="{title}"></a><div><small>{category} · {html.escape(item["source"])}</small><h3>{title}</h3><p>{reason}</p><a href="{source}" target="_blank" rel="noopener noreferrer">查看来源</a></div></article>')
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
                    from process_utils import process_exists
                    if process_exists(job["owner_pid"]):
                        continue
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
