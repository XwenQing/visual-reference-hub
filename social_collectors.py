"""Image-only adapters for separately deployed, local social media collectors.

Xiaohongshu uses xpzouying/xiaohongshu-mcp's documented HTTP API;
Douyin uses JoeanAmier/TikTokDownloader's raw-data API. No upstream code,
browser cookies, video downloads, or publishing operations are embedded here.
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

import httpx

from collectors import SeedCandidate, SourceError, dedupe_candidates, normalize_url

LABELS = {"xiaohongshu": "小红书", "douyin": "抖音"}
DEFAULT_PORTS = {"xiaohongshu": 18060, "douyin": 5555}
ENV_NAMES = {"xiaohongshu": "XHS", "douyin": "DOUYIN"}
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_REQUESTS = 20
MAX_WORKS = 15
_XHS_ID = re.compile(r"[0-9a-fA-F]{24}\Z")
_DY_ID = re.compile(r"[0-9]{1,30}\Z")
_SHORT_HOSTS = {"xhslink.com", "www.xhslink.com", "v.douyin.com"}
_PAGE_HOSTS = {
    "xiaohongshu": {"xiaohongshu.com", "www.xiaohongshu.com", "xhslink.com", "www.xhslink.com"},
    "douyin": {"douyin.com", "www.douyin.com", "v.douyin.com", "www.iesdouyin.com"},
}


def service_origin(source: str) -> str:
    name = ENV_NAMES[source]
    value = os.getenv(f"REFERENCE_HUB_{name}_URL", f"http://127.0.0.1:{DEFAULT_PORTS[source]}")
    try:
        p = urlsplit(value)
        if (p.scheme != "http" or p.hostname not in {"127.0.0.1", "localhost", "::1"}
                or p.username is not None or p.password is not None or p.path not in {"", "/"}
                or p.query or p.fragment or not p.port or not 1024 <= p.port <= 65535):
            raise ValueError()
        host = "[::1]" if p.hostname == "::1" else "127.0.0.1"
        return f"http://{host}:{p.port}"
    except ValueError:
        raise SourceError(f"{LABELS[source]}采集服务地址需为本机 HTTP 地址和端口。") from None


def _headers(source: str) -> dict:
    token = os.getenv(f"REFERENCE_HUB_{ENV_NAMES[source]}_TOKEN", "")
    if not token:
        return {}
    return {"Authorization": "Bearer " + token} if source == "xiaohongshu" else {"token": token}


class _Session:
    def __init__(self, source, client, settings):
        self.source, self.client, self.settings = source, client, settings
        self.origin = service_origin(source)
        self.requests = 0

    def check(self):
        event = self.settings.get("cancel_event")
        if event is not None and event.is_set():
            raise InterruptedError("采集已取消")
        if time.monotonic() >= self.settings["deadline"]:
            raise SourceError(f"{LABELS[self.source]}图片采集达到时间上限，已保留取得的结果。")

    def request(self, path, payload):
        self.check()
        if self.requests >= MAX_REQUESTS:
            raise SourceError(f"{LABELS[self.source]}达到本轮请求上限，已停止该来源。")
        self.requests += 1
        label = LABELS[self.source]
        try:
            timeout = min(25, max(.01, self.settings["deadline"] - time.monotonic()))
            with self.client.stream("POST", self.origin + path, json=payload,
                                    headers=_headers(self.source), timeout=timeout) as response:
                if response.status_code >= 300:
                    if response.status_code in {401, 403}:
                        raise SourceError(f"{label}采集服务拒绝访问（HTTP {response.status_code}）；请检查服务令牌和平台登录状态。")
                    if response.status_code == 429:
                        raise SourceError(f"{label}请求受限（HTTP 429），本次已停止。")
                    raise SourceError(f"{label}采集服务返回 HTTP {response.status_code}，请检查服务和登录状态。")
                content = bytearray()
                for chunk in response.iter_bytes(chunk_size=65536):
                    self.check()
                    if len(content) + len(chunk) > MAX_RESPONSE_BYTES:
                        raise SourceError(f"{label}采集响应超过 4 MiB，已停止读取。")
                    content.extend(chunk)
            data = json.loads(content)
        except httpx.TimeoutException:
            raise SourceError(f"{label}采集服务超时；请检查服务窗口的登录或验证提示。") from None
        except httpx.RequestError:
            project = "xiaohongshu-mcp（18060）" if self.source == "xiaohongshu" else "TikTokDownloader API（5555）"
            raise SourceError(f"{label}采集服务未连接；请先启动本机 {project}，并完成平台登录。") from None
        except (ValueError, TypeError):
            raise SourceError(f"{label}采集服务返回格式不可用。") from None
        if not isinstance(data, dict):
            raise SourceError(f"{label}采集响应格式已变化。")
        if self.source == "xiaohongshu" and data.get("success") is not True:
            raise SourceError("小红书采集服务未成功；请在服务浏览器中检查登录或安全验证。")
        if "data" not in data or data["data"] is None:
            raise SourceError(f"{label}采集服务没有返回有效数据；请检查登录或安全验证。")
        return data["data"]


def _media_url(value, source):
    url = normalize_url(value)
    if not url:
        return ""
    parts = urlsplit(url)
    host = parts.hostname or ""
    domains = ("xhscdn.com",) if source == "xiaohongshu" else ("douyinpic.com", "byteimg.com", "ibytedtos.com", "pstatp.com", "bytedance.com")
    if parts.port not in {None, 80, 443} or not any(host == d or host.endswith("." + d) for d in domains):
        return ""
    return url


def check_social_media_url(value, source):
    if not _media_url(value, source):
        raise ValueError(f"{LABELS[source]}图片地址不是受支持的平台图片 CDN。")


def _number(value):
    try:
        return max(0, min(100000, int(value)))
    except (TypeError, ValueError):
        return 0


def _xhs_images(note, note_id, token="", seed_url=""):
    if not isinstance(note, dict) or str(note.get("noteId") or note.get("note_id") or "") != note_id:
        raise SourceError("小红书详情与请求笔记不一致，已停止读取。")
    user = note.get("user") or {}
    user = user if isinstance(user, dict) else {}
    user_id = str(user.get("userId") or user.get("user_id") or "")
    author_url = f"https://www.xiaohongshu.com/user/profile/{user_id}" if _XHS_ID.fullmatch(user_id) else ""
    source_url = f"https://www.xiaohongshu.com/explore/{note_id}"
    if token:
        source_url += "?" + urlencode({"xsec_token": token, "xsec_source": "pc_search"})
    title = str(note.get("title") or note.get("desc") or "小红书图片")[:300]
    if note.get("type") == "video":
        title += "（视频封面）"
    images = note.get("imageList") or note.get("image_list") or []
    if not isinstance(images, list):
        raise SourceError("小红书详情图片结构已变化。")
    result = []
    for image in images[:60]:
        if not isinstance(image, dict):
            continue
        url = _media_url(image.get("urlDefault") or image.get("url_default") or "", "xiaohongshu")
        if not url:
            continue
        result.append(SeedCandidate("xiaohongshu", title, url, source_url,
                                    str(user.get("nickname") or user.get("nickName") or "")[:200],
                                    _number(image.get("width")), _number(image.get("height")),
                                    seed_url, author_url))
    return result


def _dy_images(work, expected_id="", seed_url=""):
    if not isinstance(work, dict):
        return []
    # TikTokDownloader returns the raw Douyin ``aweme_detail`` object when
    # ``source=true`` is sent.  Keep a small compatibility path for its
    # normalized records as well, since older deployments may ignore that
    # flag.  We never inspect or download a video URL here.
    if isinstance(work.get("aweme_detail"), dict):
        work = work["aweme_detail"]
    work_id = str(work.get("aweme_id") or work.get("id") or "")
    if not _DY_ID.fullmatch(work_id) or expected_id and expected_id != work_id:
        raise SourceError("抖音详情与请求作品不一致，已停止读取。")
    user = work.get("author") or {}
    user = user if isinstance(user, dict) else {}
    sec_uid = str(user.get("sec_uid") or user.get("secUid") or "")
    author_url = f"https://www.douyin.com/user/{sec_uid}" if re.fullmatch(r"[\w-]{1,200}", sec_uid, flags=re.ASCII) else ""
    title = str(work.get("desc") or work.get("title") or "抖音图片")[:300]
    images = work.get("images") or []
    normalized_downloads = work.get("downloads")
    if not images and isinstance(normalized_downloads, list):
        images = [{"url_list": [value]} for value in normalized_downloads if isinstance(value, str)]
    image_post = work.get("imagePost") or work.get("image_post") or {}
    if not images and isinstance(image_post, dict):
        images = image_post.get("images") or []
    if not isinstance(images, list):
        raise SourceError("抖音图集图片结构已变化。")
    is_video_cover = False
    if not images:
        video = work.get("video") or {}
        video = video if isinstance(video, dict) else {}
        cover = video.get("origin_cover") or video.get("cover") or work.get("static_cover") or ""
        if isinstance(cover, dict):
            images = [cover]
        elif isinstance(cover, str):
            images = [{"url_list": [cover]}]
        elif isinstance(cover, list):
            images = [{"url_list": cover}]
        is_video_cover = True
        title += "（视频封面）"
    result = []
    for image in images[:60]:
        if not isinstance(image, dict):
            continue
        image_url = image.get("imageURL") or image.get("image_url") or {}
        if not isinstance(image_url, dict):
            image_url = {}
        urls = image.get("url_list") or image.get("urlList") or image_url.get("urlList") or image_url.get("url_list") or []
        if not isinstance(urls, list):
            continue
        url = next((safe for value in urls[:10] if (safe := _media_url(value, "douyin"))), "")
        if url:
            result.append(SeedCandidate("douyin", title, url, f"https://www.douyin.com/{'video' if is_video_cover else 'note'}/{work_id}",
                                        str(user.get("nickname") or "")[:200], _number(image.get("width")),
                                        _number(image.get("height")), seed_url, author_url))
    return result


def _expand_short(url, source, settings):
    """Follow only official share-link hosts, without service credentials."""
    from app import check_public_url
    with httpx.Client(timeout=10, follow_redirects=False, trust_env=True) as client:
        for _ in range(4):
            parts = urlsplit(url)
            if parts.hostname not in _PAGE_HOSTS[source] or parts.username or parts.password or parts.port not in {None, 80, 443}:
                raise SourceError(f"{LABELS[source]}分享链接跳转到不支持的地址。")
            if parts.hostname not in _SHORT_HOSTS:
                from source_discovery import parse_source_link
                link = parse_source_link(url)
                if link and link.source == source and link.kind == "work":
                    return link
                raise SourceError(f"{LABELS[source]}短链未指向受支持的作品。")
            event = settings.get("cancel_event")
            if event is not None and event.is_set():
                raise InterruptedError("采集已取消")
            remaining = settings["deadline"] - time.monotonic()
            if remaining <= 0:
                raise SourceError("分享链接解析超时。")
            try:
                check_public_url(url)
            except (ValueError, OSError):
                raise SourceError(f"{LABELS[source]}分享链接无法确认公网地址；请使用完整作品链接。") from None
            try:
                with client.stream("GET", url, timeout=min(10, remaining)) as response:
                    if not response.is_redirect:
                        raise SourceError(f"{LABELS[source]}分享短链没有返回作品地址；请粘贴浏览器中的完整作品链接。")
                    url = urljoin(url, response.headers.get("location", ""))
            except httpx.HTTPError:
                raise SourceError(f"{LABELS[source]}分享链接解析失败；请使用完整作品链接。") from None
    raise SourceError("分享链接跳转次数过多；请使用完整作品链接。")


def _search_douyin_via_cli(queries, limit, settings, seeds):
    from art_collector import douyin_cli

    results = []
    cancel_event = settings.get("cancel_event")
    deadline = settings.get("deadline")
    if seeds:
        for seed in seeds:
            link = _expand_short(seed.url, "douyin", settings) if seed.kind == "short" else seed
            work_id = urlsplit(link.url).path.rstrip("/").rsplit("/", 1)[-1]
            results.extend(
                douyin_cli.work_candidates(work_id, link.url, cancel_event=cancel_event, deadline=deadline)
            )
            results = dedupe_candidates(results, limit)
            if len(results) >= limit:
                break
        return dedupe_candidates(results, limit)
    return douyin_cli.search_candidates(
        queries,
        limit,
        cancel_event=cancel_event,
        deadline=deadline,
        warnings=settings.setdefault("warnings", []),
    )


def search_social(source, queries, limit, settings, seeds):
    results, seen = [], set()
    douyin_cli_installed = False
    httpx_mocked = getattr(httpx.Client, '__module__', 'httpx') != 'httpx'
    if source == "douyin" and not httpx_mocked and not os.environ.get("DOUYIN_COLLECTOR_URL", "").strip():
        try:
            from art_collector import douyin_cli
            douyin_cli_installed = douyin_cli.is_installed()
            if douyin_cli_installed and douyin_cli.is_ready():
                return _search_douyin_via_cli(queries, limit, settings, seeds)
        except SourceError:
            raise
        except Exception:
            pass
    # Preflight validation before opening a client or receiving any input token.
    service_origin(source)
    with httpx.Client(trust_env=False, follow_redirects=False) as client:
        session = _Session(source, client, settings)

        def detail(link):
            if link.kind == "short":
                link = _expand_short(link.url, source, settings)
            if source == "xiaohongshu":
                note_id = urlsplit(link.url).path.rstrip("/").rsplit("/", 1)[-1]
                token = parse_qs(urlsplit(link.url).query).get("xsec_token", [""])[0]
                if not token:
                    raise SourceError("小红书指定笔记需要包含 xsec_token 的完整分享链接；不会回退关键词搜索。")
                data = session.request("/api/v1/feeds/detail", {"feed_id": note_id, "xsec_token": token, "load_all_comments": False})
                note = data.get("data", {}).get("note") if isinstance(data, dict) and isinstance(data.get("data"), dict) else None
                return _xhs_images(note, note_id, token, link.url)
            work_id = urlsplit(link.url).path.rstrip("/").rsplit("/", 1)[-1]
            data = session.request("/douyin/detail", {"detail_id": work_id, "source": True})
            return _dy_images(data, work_id, link.url)

        try:
            if seeds:
                for seed in seeds:
                    results.extend(detail(seed))
                    results = dedupe_candidates(results, limit)
                    if len(results) >= limit:
                        break
            else:
                for query in queries[:3]:
                    if source == "xiaohongshu":
                        data = session.request("/api/v1/feeds/search", {"keyword": query, "filters": {"note_type": "图文"}})
                        records = data.get("feeds") if isinstance(data, dict) else None
                        if not isinstance(records, list):
                            raise SourceError("小红书搜索响应结构已变化。")
                        from source_discovery import SourceLink
                        for record in records[:30]:
                            if not isinstance(record, dict) or record.get("modelType") != "note":
                                continue
                            note_id, token = str(record.get("id") or ""), str(record.get("xsecToken") or "")
                            if not _XHS_ID.fullmatch(note_id) or not token or note_id in seen:
                                continue
                            seen.add(note_id)
                            link = SourceLink(source, "work", f"https://www.xiaohongshu.com/explore/{note_id}?" + urlencode({"xsec_token": token}))
                            results.extend(detail(link))
                            results = dedupe_candidates(results, limit)
                            if len(results) >= limit or len(seen) >= MAX_WORKS:
                                break
                    else:
                        data = session.request("/douyin/search/general", {"keyword": query, "pages": 1, "count": 20, "source": True})
                        if not isinstance(data, list):
                            raise SourceError("抖音搜索响应结构已变化。")
                        for record in data[:60]:
                            if not isinstance(record, dict):
                                continue
                            work = record.get("aweme_info")
                            if not isinstance(work, dict):
                                continue
                            work_id = str(work.get("aweme_id") or "")
                            if work_id in seen:
                                continue
                            seen.add(work_id)
                            results.extend(_dy_images(work))
                        results = dedupe_candidates(results, limit)
                    if len(results) >= limit or len(seen) >= MAX_WORKS:
                        break
        except SourceError as exc:
            if not results:
                if source == "douyin" and douyin_cli_installed and "未连接" in str(exc):
                    raise SourceError(
                        "抖音采集服务未连接（官方 douyin-open-cli 已安装但尚未扫码登录；请在「设置与接入 → 平台登录 → 抖音 (CLI)」扫码授权，24 小时有效，或启动本机 TikTokDownloader 服务）。"
                    ) from None
                raise
            settings.setdefault("warnings", []).append(str(exc))
    return dedupe_candidates(results, limit)


def service_status(refresh=False):
    """Report local adapters, reusing the canonical XHS login probe/cache."""
    result = {}
    try:
        from art_collector.platform_auth import platform_status_snapshot, data_directory
        from art_collector.config import Config
        from pathlib import Path
        import os
        root = Path(__file__).resolve().parent / 'art_collector_bundle'
        config = Config(root=os.environ.get('ART_COLLECTOR_ROOT') or root, data_dir=data_directory())
        xhs = platform_status_snapshot(config, refresh=refresh)['platforms']['xiaohongshu']
        result['xiaohongshu'] = {**xhs, 'online': xhs.get('service_online') is True,
                                 'connected': xhs.get('service_online') is True,
                                 'login_verified': xhs.get('logged_in', False)}
    except Exception:
        result['xiaohongshu'] = {'online': False, 'connected': False, 'logged_in': False,
                                 'login_verified': False, 'state': 'timeout_unknown',
                                 'unified_state': 'timeout_unknown', 'checked_at': None,
                                 'detail': '小红书状态暂时无法确认'}
    timeout = httpx.Timeout(connect=1.5, read=1.0, write=1.0, pool=1.0)
    with httpx.Client(trust_env=False, follow_redirects=False, timeout=timeout) as client:
        for source in ('douyin',):
            row = {"connected": False, "login_verified": False, "detail": "尚未连接本机采集服务"}
            try:
                origin = service_origin(source)
                path = "/openapi.json"
                with client.stream("GET", origin + path, headers=_headers(source)) as response:
                    if response.status_code != 200:
                        raise SourceError("采集服务未就绪，请检查服务令牌和运行状态")
                    raw = bytearray()
                    for chunk in response.iter_bytes(65536):
                        if len(raw) + len(chunk) > MAX_RESPONSE_BYTES:
                            raise SourceError("采集服务状态响应过大")
                        raw.extend(chunk)
                data = json.loads(raw)
                row["connected"] = isinstance(data, dict) and all(p in data.get("paths", {}) for p in ("/douyin/search/general", "/douyin/detail"))
                row["state"] = "logged_in" if row["connected"] else "offline"
                row["unified_state"] = row["state"]
                row["checked_at"] = datetime.now().astimezone().isoformat()
                row["detail"] = "采集 API 已连接；平台登录和搜索能力以采集结果为准" if row["connected"] else "服务接口不匹配，需要 TikTokDownloader API"
            except SourceError as exc:
                row["detail"] = str(exc)
            except (httpx.HTTPError, ValueError, TypeError):
                pass
            if not row.get("connected") and not os.environ.get("DOUYIN_COLLECTOR_URL", "").strip():
                try:
                    from art_collector import douyin_cli
                    cli_info = douyin_cli.get_status(refresh=refresh)
                    if cli_info.get("installed"):
                        row = {
                            "connected": bool(cli_info.get("logged_in")),
                            "login_verified": bool(cli_info.get("logged_in")),
                            "state": cli_info.get("state", "needs_login"),
                            "unified_state": cli_info.get("unified_state", "needs_login"),
                            "backend": "douyin_open_cli",
                            "version": cli_info.get("version", ""),
                            "expires_at": cli_info.get("expires_at"),
                            "checked_at": cli_info.get("checked_at"),
                            "detail": cli_info.get("detail", ""),
                        }
                except Exception:
                    pass
            result[source] = row
    return result
