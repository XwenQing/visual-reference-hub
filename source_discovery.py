"""Bounded public seed collection using the installed gallery-dl extractors.

No gallery-dl user configuration, browser cookies, downloads, or recursive
following discovery are used. The subprocess isolates library state and can be
stopped while an upstream request is in progress.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
import subprocess
from process_utils import quiet_subprocess
import sys
import time
from pathlib import Path
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit


@dataclass(frozen=True)
class SourceLink:
    source: str
    kind: str
    url: str
    owner: str = ""


class DiscoveryError(RuntimeError):
    pass


_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}\Z")
_BOARD = re.compile(r"[\w][\w.-]{0,199}\Z")
_RESERVED = {"search", "gallery", "artwork", "projects", "pin", "settings", "login",
             "signup", "about", "jobs", "following", "followers", "discover", "collection",
             "collections", "moodboard", "challenges", "contests", "marketplace", "learning"}
_LABELS = {"weibo": "微博", "behance": "Behance", "artstation": "ArtStation", "pinterest": "Pinterest", "x": "X", "huaban": "花瓣", "pixiv": "Pixiv", "xiaohongshu": "小红书", "douyin": "抖音"}


def normalize_source_input(value: str) -> str:
    """Allow the optional @ prefix; canonicalize only recognized links."""
    cleaned = re.sub(r"^@\s*", "", value.strip())
    link = parse_source_link(cleaned)
    return link.url if link else cleaned


def split_board_mentions(value: str) -> tuple[str, list[str]]:
    urls = []
    def replace(match):
        link = parse_source_link(match.group(1))
        if link and link.source == "huaban" and link.kind == "board":
            urls.append(link.url)
            return ""
        try:
            host = urlsplit(match.group(1)).hostname
        except ValueError:
            host = None
        if host and host.lower() in {"huaban.com", "www.huaban.com"}:
            raise ValueError("花瓣来源链接仅支持 https://huaban.com/boards/数字画板ID")
        return match.group(0)
    text = re.sub(r"(?<!\S)@\s*(https?://\S+)", replace, value, flags=re.I)
    return text.strip(), list(dict.fromkeys(urls))


def expand_board_mentions(value: object, field: str) -> object:
    """Translate inline board references before request field validation."""
    if not isinstance(value, dict) or not isinstance(value.get(field), str):
        return value
    for key in ("source_urls", "sources", "targets"):
        if key in value and (not isinstance(value[key], list) or not all(isinstance(item, str) for item in value[key])):
            return value  # Leave malformed fields to the request schema.
    text, urls = split_board_mentions(value[field])
    if not urls:
        return value
    result = dict(value)
    result[field] = text or ("花瓣画板参考" if field == "brief" else "")
    result["source_urls"] = list(dict.fromkeys([*value.get("source_urls", []), *urls]))
    keep_sources = bool(text or value.get("source_urls"))
    result["sources"] = list(dict.fromkeys([*(value.get("sources", []) if keep_sources else []), "huaban"]))
    has_images = bool(value.get("image_id") or value.get("images"))
    if not text and not has_images and "precision" not in value:
        result.setdefault("ai_mode", "none")
    if field == "text":
        result["targets"] = list(dict.fromkeys([*(value.get("targets", []) if text or has_images else []), "external"]))
    return result


def parse_source_link(value: object) -> SourceLink | None:
    """Strict supported URL parser; no DNS, guesses, redirects, or short links."""
    if not isinstance(value, str) or len(value) > 2000:
        return None
    try:
        parts = urlsplit(re.sub(r"^@\s*", "", value.strip()))
        if (parts.scheme.lower() not in {"http", "https"} or not parts.hostname
                or parts.username is not None or parts.password is not None
                or parts.port not in (None, 443 if parts.scheme.lower() == "https" else 80)):
            return None
        host, raw_path = parts.hostname.lower(), parts.path
        if re.search(r"%(?![0-9a-fA-F]{2})|%2[fF]|%5[cC]", raw_path):
            return None
        path = unquote(raw_path, errors="strict")
        if "%" in path or "//" in path or "\\" in path or any(ord(c) < 32 or ord(c) == 127 for c in path) or any(x in {".", ".."} for x in path.split("/")):
            return None
        segments = path.strip("/").split("/")
        owner = segments[0]
        valid_owner = bool(_NAME.fullmatch(owner)) and owner.lower() not in _RESERVED
        if host in {"weibo.com", "www.weibo.com", "weibo.cn", "www.weibo.cn"}:
            match = re.fullmatch(r"/([0-9]{1,30})/([A-Za-z0-9]{1,30})/?", raw_path)
            if match:
                return SourceLink("weibo", "work", f"https://weibo.com/{match[1]}/{match[2]}", match[1])
            match = re.fullmatch(r"/u/([0-9]{1,30})/?", raw_path)
            if match:
                return SourceLink("weibo", "author", f"https://weibo.com/u/{match[1]}", match[1])
        if host == "m.weibo.cn":
            match = re.fullmatch(r"/(?:detail|status)/([A-Za-z0-9]{1,30})/?", raw_path)
            if match:
                return SourceLink("weibo", "work", f"https://m.weibo.cn/detail/{match[1]}")
        if host in {"xiaohongshu.com", "www.xiaohongshu.com"}:
            match = re.fullmatch(r"/(?:explore|discovery/item)/([0-9a-fA-F]{24})/?", raw_path)
            if match:
                tokens = [v for k, v in parse_qsl(parts.query) if k == "xsec_token"]
                if len(tokens) != 1 or len(tokens[0]) > 1000 or any(ord(c) < 32 for c in tokens[0]):
                    return None
                query = "?" + urlencode({"xsec_token": tokens[0]}) if tokens else ""
                return SourceLink("xiaohongshu", "work", f"https://www.xiaohongshu.com/explore/{match[1]}{query}")
        if host in {"xhslink.com", "www.xhslink.com"} and re.fullmatch(r"/(?:a/|o/)?[A-Za-z0-9_-]{1,100}/?", raw_path):
            return SourceLink("xiaohongshu", "short", "https://xhslink.com" + raw_path.rstrip("/"))
        if host in {"douyin.com", "www.douyin.com"}:
            match = re.fullmatch(r"/(video|note)/([0-9]{1,30})/?", raw_path)
            if match:
                return SourceLink("douyin", "work", f"https://www.douyin.com/{match[1]}/{match[2]}")
        if host == "www.iesdouyin.com":
            match = re.fullmatch(r"/share/(video|note)/([0-9]{1,30})/?", raw_path)
            if match:
                return SourceLink("douyin", "work", f"https://www.douyin.com/{match[1]}/{match[2]}")
        if host == "v.douyin.com" and re.fullmatch(r"/[A-Za-z0-9_-]{1,100}/?", raw_path):
            return SourceLink("douyin", "short", "https://v.douyin.com" + raw_path.rstrip("/") + "/")
        if host in {"pixiv.net", "www.pixiv.net"}:
            match = re.fullmatch(r"/(?:en/|ja/|zh/|zh-cn/|zh-tw/|ko/)?(artworks|users)/([1-9][0-9]{0,29})(?:/(artworks|illustrations|manga))?/?", path)
            if match and (match[1] == "users" or not match[3]):
                section = '/' + match[3] if match[3] in {'illustrations', 'manga'} else ''
                return SourceLink("pixiv", "author" if match[1] == "users" else "work",
                                  f"https://www.pixiv.net/{match[1]}/{match[2]}{section}", match[2] if match[1] == "users" else "")
        if host in {"huaban.com", "www.huaban.com"}:
            if re.fullmatch(r"/boards/[0-9]{1,30}/?", raw_path):
                return SourceLink("huaban", "board", f"https://huaban.com/boards/{segments[1]}")
        if host in {"behance.net", "www.behance.net"}:
            if re.fullmatch(r"/gallery/[0-9]+(?:/[^/]+)?/?", path):
                return SourceLink("behance", "work", "https://www.behance.net" + quote(path.rstrip("/"), safe="/-._~"))
            if len(segments) == 1 and valid_owner:
                return SourceLink("behance", "author", f"https://www.behance.net/{owner}", owner)
        if host in {"artstation.com", "www.artstation.com"}:
            if len(segments) == 2 and segments[0] in {"artwork", "projects"} and re.fullmatch(r"[A-Za-z0-9]+", segments[1]):
                return SourceLink("artstation", "work", f"https://www.artstation.com/artwork/{segments[1]}")
            if valid_owner and (len(segments) == 1 or segments[1:] == ["albums", "all"]):
                return SourceLink("artstation", "author", f"https://www.artstation.com/{owner}", owner)
        if host.endswith(".artstation.com") and host.count(".") == 2:
            owner = host.split(".")[0]
            if owner not in {"www", "cdn", "api", "magazine", "assets", "support"} and _NAME.fullmatch(owner) and path in {"", "/", "/projects", "/projects/"}:
                return SourceLink("artstation", "author", f"https://www.artstation.com/{owner}", owner)
        if host in {"pinterest.com", "www.pinterest.com"}:
            if len(segments) == 2 and owner == "pin" and re.fullmatch(r"[0-9]{1,30}", segments[1]):
                return SourceLink("pinterest", "work", f"https://www.pinterest.com/pin/{segments[1]}/")
            if len(segments) == 2 and valid_owner and _BOARD.fullmatch(segments[1]) and not segments[1].startswith("_") and segments[1] not in {"pins", "followers", "following"}:
                return SourceLink("pinterest", "board", f"https://www.pinterest.com/{owner}/{quote(segments[1])}/", owner)
        if host in {"x.com", "www.x.com", "twitter.com", "www.twitter.com"}:
            if "%" in raw_path:
                return None
            if len(segments) == 3 and segments[1].lower() == "status" and re.fullmatch(r"[A-Za-z0-9_]{1,15}", owner) and re.fullmatch(r"[0-9]{1,30}", segments[2]):
                return SourceLink("x", "work", f"https://x.com/{owner}/status/{segments[2]}", owner)
            if len(segments) == 4 and [x.lower() for x in segments[:3]] == ["i", "web", "status"] and re.fullmatch(r"[0-9]{1,30}", segments[3]):
                return SourceLink("x", "work", f"https://x.com/i/web/status/{segments[3]}")
    except (ValueError, TypeError):
        pass
    return None


def source_capabilities() -> dict:
    return {
        "weibo": {"label": "微博", "seed_kinds": ["work", "author"], "following": False,
                  "supports_keywords": False, "supports_source_urls": True,
                  "note": "支持微博公开帖子链接或画师日更浏览器采集导入；不支持匿名全站关键词搜图"},
        "xiaohongshu": {"label": "小红书", "seed_kinds": ["work", "short"], "following": False,
                       "note": "通过本机 xiaohongshu-mcp 搜索图文及读取指定笔记图片；需启动并登录；指定笔记保留 xsec_token，支持分享短链；无跨批游标，候选用完即停止"},
        "douyin": {"label": "抖音", "seed_kinds": ["work", "short"], "following": False,
                  "note": "通过本机 TikTokDownloader API 搜索图集和视频封面，支持作品及分享短链；不下载视频；无已验证跨批游标，候选用完即停止"},
        "pixiv": {"label": "Pixiv", "seed_kinds": ["work", "author"], "following": False,
                  "note": "关键词、作品及作者静态图片；自动批次接续搜索页、作者作品和多图原图；受限时可提供 Pixiv cookies 文件，不支持动图与关注扩展"},
        "behance": {"label": "Behance", "seed_kinds": ["work", "author"], "following": False,
                    "note": "关键词使用游标续搜；指定作品与作者沿用一次有界读取/抽样，已取得候选用完即停止；关注列表尚未接入"},
        "artstation": {"label": "ArtStation", "seed_kinds": ["work", "author"], "following": True,
                       "max_depth": 1, "max_following_authors": 10, "default_following_authors": 3,
                       "author_sample_limit": 6, "note": "关键词按页续搜；指定作品、作者与关注沿用一次有界读取/限量抽样；访问受限时停止并提示"},
        "pinterest": {"label": "Pinterest", "seed_kinds": ["work", "board"], "following": False,
                      "note": "关键词使用采集库原生书签续搜；指定 Pin 与画板沿用一次有界读取，候选用完即停止；画板收藏者不会标为原作者，关注列表尚未接入"},
        "x": {"label": "X", "seed_kinds": ["work"], "following": False,
              "note": "关键词与公开帖子链接；没有已验证续搜游标，本次候选用完即停止；作者时间线与关注列表尚未接入"},
        "huaban": {"label": "花瓣", "seed_kinds": ["board"], "following": False,
                   "note": "关键词按页、指定画板按 pin 游标接续；画板沿用专用浏览器登录态，作者与关注列表尚未接入"},
    }


def collect_seeds(source: str, seeds: list[SourceLink], limit: int, settings: dict) -> list[dict]:
    """Run an isolated worker with shared deadline and prompt cancellation."""
    warnings = settings.setdefault("warnings", [])
    following = bool(settings.get("discover_following", False))
    following_limit = max(1, min(10, int(settings.get("max_following_authors", 3))))
    if following and (source != "artstation" or not any(seed.kind == "author" for seed in seeds)):
        warnings.append(f"{_LABELS[source]}：当前种子不支持关注发现；仅采集指定内容，不会改为全站搜索。")
        following = False
    request = {"source": source, "seeds": [seed.url for seed in seeds], "limit": min(100, limit),
               "timeout": settings["timeout"], "budget_seconds": max(0, settings["deadline"] - time.monotonic() - 0.5),
               "discover_following": following, "max_following_authors": following_limit,
               "author_sample_limit": 6}
    event = settings.get("cancel_event")
    if event is not None and event.is_set():
        raise InterruptedError("采集已取消")
    if request["budget_seconds"] <= 0:
        raise DiscoveryError("指定来源的采集时间预算已用完。")
    process = None
    try:
        process = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--seed-worker"],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                   **quiet_subprocess())
        payload = json.dumps(request)
        while True:
            if event is not None and event.is_set():
                raise InterruptedError("采集已取消")
            remaining = settings["deadline"] - time.monotonic()
            if remaining <= 0:
                raise DiscoveryError(f"{_LABELS[source]} 指定来源读取超时并停止；没有回退全站搜索。")
            try:
                stdout, _ = process.communicate(input=payload, timeout=min(0.2, remaining))
                break
            except subprocess.TimeoutExpired:
                payload = None
        if process.returncode != 0 or len(stdout) > 2_000_000:
            raise DiscoveryError(f"{_LABELS[source]} 指定来源采集器未正常完成。")
        result = json.loads(stdout)
        for message in result.get("warnings", []):
            if isinstance(message, str):
                warnings.append(message[:300])
        if not result.get("items"):
            raise DiscoveryError(f"{_LABELS[source]} 指定来源未取得可用图片，可能不可公开访问或被平台限制；没有回退全站搜索。")
        return result["items"][:limit]
    except InterruptedError:
        raise
    except (OSError, ValueError, TypeError) as exc:
        raise DiscoveryError(f"{_LABELS[source]} 指定来源采集器不可用，请检查 gallery-dl 依赖。") from exc
    finally:
        if process is not None and process.poll() is None:
            process.kill()
            process.communicate()


class _BudgetStop(Exception):
    pass


class _AccessStop(Exception):
    pass


class _Budget:
    def __init__(self, seconds: float, timeout: float):
        self.deadline = time.monotonic() + min(90, max(0, seconds))
        self.timeout = max(1, min(20, timeout))
        self.requests = 0
        self.max_requests = 40

    def check(self):
        if time.monotonic() >= self.deadline or self.requests >= self.max_requests:
            raise _BudgetStop("已达到采集时间或 40 次请求上限")


def _make_extractor(link: SourceLink, budget: _Budget, following: bool = False):
    from gallery_dl.extractor.artstation import ArtstationFollowingExtractor, ArtstationImageExtractor, ArtstationUserExtractor
    from gallery_dl.extractor.behance import BehanceGalleryExtractor, BehanceUserExtractor
    from gallery_dl.extractor.pinterest import PinterestBoardExtractor, PinterestPinExtractor
    classes = {("behance", "work"): BehanceGalleryExtractor, ("behance", "author"): BehanceUserExtractor,
               ("artstation", "work"): ArtstationImageExtractor, ("artstation", "author"): ArtstationUserExtractor,
               ("pinterest", "work"): PinterestPinExtractor, ("pinterest", "board"): PinterestBoardExtractor}
    cls = ArtstationFollowingExtractor if following else classes[(link.source, link.kind)]
    extractor = cls.from_url(link.url + "/following" if following else link.url)
    extractor.initialize()
    original = extractor.session.request
    allowed_hosts = {"behance": {"www.behance.net", "behance.net"},
                     "artstation": {"www.artstation.com", "artstation.com"},
                     "pinterest": {"www.pinterest.com", "pinterest.com"}}[link.source]

    def guarded_request(method, url, **kwargs):
        budget.check()
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.hostname not in allowed_hosts or parts.port not in (None, 443) or parts.username is not None or parts.password is not None:
            raise _AccessStop("采集器请求超出指定平台范围")
        budget.requests += 1
        kwargs.update(allow_redirects=False, stream=True,
                      timeout=min(budget.timeout, max(0.1, budget.deadline - time.monotonic())))
        response = original(method, url, **kwargs)
        if response.status_code >= 300:
            response.close()
            raise _AccessStop(f"公开访问不可用（HTTP {response.status_code}）")
        chunks, size = [], 0
        try:
            for chunk in response.iter_content(chunk_size=64 * 1024):
                if time.monotonic() >= budget.deadline:
                    raise _BudgetStop("已达到采集时间上限")
                size += len(chunk)
                if size > 8_000_000:
                    raise _AccessStop("平台响应超过大小限制")
                chunks.append(chunk)
        finally:
            response.close()
        # gallery-dl expects a regular requests.Response. Keep its text/json
        # decoding while bounding actual streamed bytes before buffering them.
        response._content = b"".join(chunks)
        response._content_consumed = True
        return response

    extractor.session.request = guarded_request
    return extractor


def _safe_web_url(value: object) -> str:
    if not isinstance(value, str) or len(value) > 2000:
        return ""
    try:
        parts = urlsplit(value)
        return value if parts.scheme in {"http", "https"} and parts.hostname and parts.username is None and parts.password is None else ""
    except ValueError:
        return ""


def _candidate(source: str, image_url: str, meta: dict, context: SourceLink, seed: SourceLink, depth: int) -> dict | None:
    if str(meta.get("extension", "")).lower() not in {"jpg", "jpeg", "png", "webp", "gif", "avif"}:
        return None
    image_url = _safe_web_url(image_url)
    if not image_url:
        return None
    author, author_url, curator = "", "", ""
    width, height = 0, 0
    if source == "behance":
        work = parse_source_link(meta.get("url"))
        if not work and str(meta.get("gallery_id") or meta.get("id") or "").isdigit():
            work = parse_source_link(f"https://www.behance.net/gallery/{meta.get('gallery_id') or meta['id']}")
        author = meta.get("user") if isinstance(meta.get("user"), str) else ""
        creator = meta.get("creator") or {}
        creator_link = parse_source_link(creator.get("url")) if isinstance(creator, dict) else None
        author_url = creator_link.url if creator_link and creator_link.kind == "author" else ""
        module = meta.get("module") or {}
        sizes = (module.get("imageSizes") or {}).get("allAvailable", []) if isinstance(module, dict) else []
        for size in sizes:
            if isinstance(size, dict) and size.get("url") == image_url:
                width, height = size.get("width", 0), size.get("height", 0)
                break
    elif source == "artstation":
        work = parse_source_link(meta.get("permalink") or meta.get("url"))
        if not work and re.fullmatch(r"[A-Za-z0-9]+", str(meta.get("hash_id", ""))):
            work = parse_source_link(f"https://www.artstation.com/artwork/{meta['hash_id']}")
        user = meta.get("user") or {}
        if isinstance(user, dict):
            author = str(user.get("full_name") or user.get("username") or "")
            author_link = parse_source_link(f"https://www.artstation.com/{user.get('username', '')}")
            author_url = author_link.url if author_link and author_link.kind == "author" else ""
        asset = meta.get("asset") or {}
        if isinstance(asset, dict):
            if asset.get("has_embedded_player"):
                return None
            # Preserve the original signed asset; gallery-dl's randomized cache
            # key / synthesized 8k URL is unnecessary for metadata collection.
            image_url = _safe_web_url(asset.get("image_url")) or image_url
            width, height = asset.get("width", 0), asset.get("height", 0)
    else:
        pin_id = str(meta.get("id", ""))
        work = parse_source_link(f"https://www.pinterest.com/pin/{pin_id}/")
        # pinner/board.owner describe the collector, not the original designer.
        board = meta.get("board") or {}
        owner = board.get("owner") or {} if isinstance(board, dict) else {}
        curator = str(owner.get("username") or seed.owner or "") if isinstance(owner, dict) else seed.owner
        width, height = meta.get("width", 0), meta.get("height", 0)
    if not work and context.kind == "work":
        work = context
    if not work or work.source != source or work.kind != "work":
        return None
    def dimension(value):
        return max(0, min(100_000, value)) if type(value) is int else 0
    return {"source": source, "title": str(meta.get("title") or meta.get("name") or meta.get("description") or "指定来源参考")[:1000],
            "image_url": image_url, "source_url": work.url, "author": author[:300],
            "width": dimension(width), "height": dimension(height), "seed_url": seed.url,
            "author_url": author_url, "curator": curator[:300], "discovery_depth": depth}


def _collect_one(link: SourceLink, seed: SourceLink, limit: int, budget: _Budget, depth: int) -> list[dict]:
    results = []
    extractor = _make_extractor(link, budget)
    try:
        queued = 0
        messages = 0
        for record in extractor:
            budget.check()
            messages += 1
            if messages > 600:
                raise _BudgetStop("已达到候选记录上限")
            if len(record) < 3 or not isinstance(record[2], dict):
                continue
            kind, url, meta = record[:3]
            if kind == 6:  # gallery-dl Message.Queue, only explicit project children.
                child = parse_source_link(url)
                if link.kind == "author" and child and child.source == link.source and child.kind == "work" and queued < 6:
                    queued += 1
                    results.extend(_collect_one(child, seed, limit - len(results), budget, depth))
                if queued >= 6:
                    break
            elif kind == 3:
                item = _candidate(link.source, url, meta, link, seed, depth)
                if item:
                    results.append(item)
            if len(results) >= limit:
                break
    except Exception as exc:
        # A later blocked page must not discard earlier valid image records.
        exc.partial_items = results + getattr(exc, "partial_items", [])
        raise
    finally:
        extractor.session.close()
    return results[:limit]


def _followed_authors(seed: SourceLink, limit: int, budget: _Budget) -> list[SourceLink]:
    result, seen = [], {seed.url.lower()}
    extractor = _make_extractor(seed, budget, following=True)
    try:
        for index, record in enumerate(extractor):
            budget.check()
            if index >= 100:
                break
            if len(record) >= 2 and record[0] == 6:
                link = parse_source_link(record[1])
                if link and link.source == "artstation" and link.kind == "author" and link.url.lower() not in seen:
                    seen.add(link.url.lower())
                    result.append(link)
                    if len(result) >= limit:
                        break
    finally:
        extractor.session.close()
    return result


def _worker_collect(request: dict) -> dict:
    from gallery_dl import config
    config.clear()  # Never load or inherit a user's gallery-dl configuration.
    for key, value in {"retries": 0, "timeout": request["timeout"], "cookies": None,
                       "cookies-update": False, "max-posts": 6, "videos": False,
                       "mviews": False, "external": False, "previews": False,
                       "modules": ["image"], "sections": False, "sleep-request": 0}.items():
        config.set(("extractor",), key, value)
    config.set(("cache",), "file", ":memory:")
    budget = _Budget(request["budget_seconds"], request["timeout"])
    limit = min(100, max(1, int(request["limit"])))
    sample_limit = min(6, limit)
    results, warnings = [], []
    followed = 0
    seeds = [parse_source_link(url) for url in request["seeds"][:10]]
    seen_authors = {seed.url.lower() for seed in seeds if seed and seed.kind == "author"}
    for seed in seeds:
        if seed is None or seed.source != request["source"]:
            continue
        try:
            budget.check()
            amount = min(sample_limit if seed.kind == "author" else limit, limit - len(results))
            results.extend(_collect_one(seed, seed, amount, budget, 0))
            if seed.kind == "author":
                warnings.append(f"{_LABELS[seed.source]}：作者 {seed.owner} 本次最多抽样 6 张图片；未穷尽全部作品。")
            if request.get("discover_following") and seed.source == "artstation" and seed.kind == "author" and len(results) < limit:
                remaining = min(10, request.get("max_following_authors", 3)) - followed
                if remaining > 0:
                    authors = _followed_authors(seed, remaining, budget)
                    if not authors:
                        warnings.append("ArtStation：公开关注列表未返回可用作者；未扩展搜索范围。")
                    for author in authors:
                        if author.url.lower() in seen_authors or len(results) >= limit:
                            continue
                        seen_authors.add(author.url.lower())
                        followed += 1
                        # One layer only: followed authors never call _followed_authors.
                        try:
                            results.extend(_collect_one(author, seed, min(sample_limit, limit - len(results)), budget, 1))
                        except _AccessStop as exc:
                            warnings.append(f"ArtStation：关注作者 {author.owner} 无法读取，{exc}；已停止该平台的后续请求。")
                            raise
                    warnings.append(f"ArtStation：一层关注发现已抽样 {followed} 位作者，每位最多 6 张；关注关系不代表风格或质量已通过筛选。")
        except _BudgetStop as exc:
            results.extend(getattr(exc, "partial_items", []))
            warnings.append(f"{_LABELS[seed.source]}：{exc}；保留已取得的候选。")
            break
        except _AccessStop as exc:
            results.extend(getattr(exc, "partial_items", []))
            warnings.append(f"{_LABELS[seed.source]}：指定来源{exc}；保留已有结果并停止，不会改为全站搜索。")
            break
        except Exception as exc:
            results.extend(getattr(exc, "partial_items", []))
            warnings.append(f"{_LABELS[seed.source]}：指定来源暂不可读取或解析；保留已有结果并停止，不会改为全站搜索。")
            break
        if len(results) >= limit:
            break
    return {"items": results[:limit], "warnings": list(dict.fromkeys(warnings))}


def _worker_main():
    import contextlib
    try:
        request = json.load(sys.stdin)
        with contextlib.redirect_stdout(sys.stderr):
            result = _worker_collect(request)
        print(json.dumps(result, ensure_ascii=False))
    except Exception:
        print(json.dumps({"items": [], "warnings": ["指定来源采集器未完成；未回退全站搜索。"]}, ensure_ascii=False))


if __name__ == "__main__" and sys.argv[1:] == ["--seed-worker"]:
    _worker_main()
