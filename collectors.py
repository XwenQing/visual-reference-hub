"""Bounded, metadata-only collectors for public visual reference sources.

Each collector retains the source page; downloading and visual analysis belong
to the application. Account login and cookie export are deliberately manual.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from contextlib import closing
from http.cookiejar import MozillaCookieJar
import json
import os
from pathlib import Path
import re
import stat
import subprocess
from process_utils import quiet_subprocess
import sys
import time
import uuid
from typing import Any, Iterable
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import httpx


@dataclass
class Candidate:
    source: str
    title: str
    image_url: str
    source_url: str
    author: str = ""
    width: int = 0
    height: int = 0


@dataclass
class SeedCandidate(Candidate):
    seed_url: str = ""
    author_url: str = ""
    curator: str = ""
    discovery_depth: int = 0


class SourceError(RuntimeError):
    """A source failed; other source results may still be usable."""


SOURCE_NAMES = {"pinterest": "Pinterest", "huaban": "花瓣", "artstation": "ArtStation", "behance": "Behance", "x": "X", "pixiv": "Pixiv", "xiaohongshu": "小红书", "douyin": "抖音", "weibo": "微博"}
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
X_API_USER_AGENT = "ReferenceHub/0.2"
_X_HOSTS = {"x.com", "www.x.com", "twitter.com", "www.twitter.com"}
_X_SCREEN_NAME = re.compile(r"^[A-Za-z0-9_]{1,15}$")
_X_STATUS_ID = re.compile(r"^[0-9]{1,30}$")


def normalize_url(value: Any) -> str:
    """Normalize safely without removing image CDN signatures."""
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if value.startswith("//"):
        value = "https:" + value
    try:
        parts = urlsplit(value)
        if parts.scheme.lower() not in ("http", "https") or not parts.hostname or parts.username or parts.password:
            return ""
        port = parts.port
    except ValueError:
        return ""
    host = parts.hostname.lower()
    if ":" in host:
        host = "[" + host + "]"
    if port and (parts.scheme.lower(), port) not in (("http", 80), ("https", 443)):
        host += ":" + str(port)
    return urlunsplit((parts.scheme.lower(), host, parts.path or "/", parts.query, ""))


def _x_link(value: Any) -> tuple[str, str, str] | None:
    """Return canonical X source, API username/path token, and status ID."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    try:
        parts = urlsplit(value)
        if parts.scheme.lower() not in {"http", "https"} or parts.hostname is None:
            return None
        if parts.username is not None or parts.password is not None:
            return None
        # An explicit default port is harmless; every other port is rejected.
        if parts.port is not None and parts.port != (443 if parts.scheme.lower() == "https" else 80):
            return None
        host = parts.hostname.lower()
        if host not in _X_HOSTS:
            return None
        path = parts.path
        if not path or "%" in path or "//" in path:
            return None
        segments = [segment for segment in path.split("/") if segment]
        if len(segments) == 3 and segments[1].lower() == "status" and _X_SCREEN_NAME.fullmatch(segments[0]) and _X_STATUS_ID.fullmatch(segments[2]):
            username, status_id = segments[0], segments[2]
            api_path = f"{username}/status/{status_id}"
            canonical = f"https://x.com/{username}/status/{status_id}"
            return canonical, api_path, status_id
        if len(segments) == 4 and segments[0].lower() == "i" and segments[1].lower() == "web" and segments[2].lower() == "status" and _X_STATUS_ID.fullmatch(segments[3]):
            status_id = segments[3]
            return f"https://x.com/i/web/status/{status_id}", f"i/web/status/{status_id}", status_id
    except ValueError:
        return None
    return None


def source_url_type(value: Any) -> str:
    """Classify source links used by the request validator without network I/O."""
    from source_discovery import parse_source_link
    link = parse_source_link(value)
    return link.source if link else ""


def source_capabilities() -> dict:
    from source_discovery import source_capabilities as capabilities
    return capabilities()


def _seed_links(source: str, settings: dict) -> list:
    """Keep explicit scope; malformed seeds never turn into keyword search."""
    from source_discovery import parse_source_link
    values = settings.get("source_urls") or []
    scoped = isinstance(values, dict)
    if scoped:
        values = values.get(source) or []
    if isinstance(values, str):
        values = re.split(r"[\s,]+", values)
    links, seen = [], set()
    for value in values:
        link = parse_source_link(value)
        if link is None:
            raise SourceError("来源链接不可用；请提供支持的平台作者、画板、作品链接或 X 公开帖子链接，不会回退全站搜索。")
        if scoped and link.source != source:
            raise SourceError("来源链接与所选平台不匹配，不会回退全站搜索。")
        if link.source == source and link.url not in seen:
            seen.add(link.url)
            links.append(link)
    return links


def _image_key(url: str) -> str:
    parts = urlsplit(normalize_url(url))
    path = parts.path
    if parts.hostname == "i.pinimg.com":
        path = re.sub(r"^/(?:originals|\d+x(?:\d+)?(?:_RS)?)/", "/", path)
    if parts.hostname and any(parts.hostname == domain or parts.hostname.endswith('.' + domain) for domain in ("huaban.com", "huabanimg.com")):
        path = re.sub(r"_fw\d+.*$", "", path)
        return parts.hostname + path  # Public CDN signatures expire, image identity does not.
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not k.lower().startswith("utm_")]
    return urlunsplit((parts.scheme, parts.netloc, path, urlencode(query), ""))


def dedupe_candidates(items: Iterable[Candidate], limit: int) -> list[Candidate]:
    if limit <= 0:
        return []
    result: list[Candidate] = []
    seen: set[str] = set()
    for item in items:
        item.image_url = normalize_url(item.image_url)
        item.source_url = normalize_url(item.source_url)
        if not item.image_url or not item.source_url:
            continue
        key = _image_key(item.image_url)
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
        if len(result) >= limit:
            break
    return result


def _int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (ValueError, TypeError):
        return 0


def _request_json(client: httpx.Client, url: str, source: str, **kwargs: Any) -> Any:
    """One bounded request; no retry for login blocks or rate limits."""
    try:
        response = client.get(url, **kwargs)
        response.raise_for_status()
        return response.json()
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status in (401, 403):
            raise SourceError(f"{SOURCE_NAMES[source]} 拒绝了公开访问（HTTP {status}）。先跳过该来源，或在浏览器打开来源网页后手动导入图片。") from None
        if status == 429:
            raise SourceError(f"{SOURCE_NAMES[source]} 限制了请求频率。请稍后再试或减少图片数量。") from None
        raise SourceError(f"{SOURCE_NAMES[source]} 请求失败（HTTP {status}），请稍后再试。") from None
    except httpx.TimeoutException:
        raise SourceError(f"{SOURCE_NAMES[source]} 请求超时，请检查网络后重试，或先关闭该来源。") from None
    except httpx.RequestError:
        raise SourceError(f"无法连接 {SOURCE_NAMES[source]}，请检查网络或代理。") from None
    except (ValueError, TypeError):
        raise SourceError(f"{SOURCE_NAMES[source]} 返回了非预期内容，可能需要登录。请先跳过该来源。") from None


def _walk_pin_dicts(data: Any, depth: int = 0) -> Iterable[dict]:
    if depth > 12:
        return
    if isinstance(data, dict):
        if data.get("pin_id") and isinstance(data.get("file"), dict):
            yield data
            return  # Do not collect a user's avatar as a reference image.
        for value in data.values():
            yield from _walk_pin_dicts(value, depth + 1)
    elif isinstance(data, list):
        for value in data:
            yield from _walk_pin_dicts(value, depth + 1)


def parse_huaban(data: Any, fallback_title: str = "花瓣参考") -> list[Candidate]:
    results = []
    for pin in _walk_pin_dicts(data):
        file = pin["file"]
        if file.get("type") and not str(file["type"]).startswith("image/"):
            continue
        url = normalize_url(file.get("url"))
        if not url:
            # An unsigned reconstructed URL is not a reliable current asset.
            continue
        user = pin.get("user") or {}
        board = pin.get("board") or {}
        results.append(Candidate(
            "huaban", str(pin.get("raw_text") or board.get("title") or fallback_title), url,
            f"https://huaban.com/pins/{pin['pin_id']}/", str(user.get("username") or ""),
            _int(file.get("width")), _int(file.get("height")),
        ))
    return results


def _collect_huaban_boards(seeds: list, limit: int, settings: dict) -> list[Candidate]:
    from huaban_browser import HuabanBrowserBridge, HuabanBrowserError, user_error
    browser_port = settings.get("huaban_browser_port") or os.getenv("HUABAN_BROWSER_CDP_PORT", "")
    if not browser_port:
        raise SourceError("花瓣画板采集需要专用浏览器；请启动专用 Chrome 并登录花瓣。")
    results, warnings = [], settings.setdefault("warnings", [])
    event = settings.get("cancel_event")
    try:
        bridge = HuabanBrowserBridge(port=int(browser_port),
            config_dir=settings.get("huaban_browser_config_dir") or os.getenv("HUABAN_BROWSER_CONFIG_DIR", ""))
        for seed in seeds:
            if len(results) >= limit:
                break
            try:
                pages = bridge.iter_board_pages(seed.url.rsplit("/", 1)[-1], limit=limit - len(results),
                    deadline=settings["deadline"], cancel=event.is_set if event is not None else None)
                with closing(pages):
                    for body in pages:
                        board = body.get("board") or {}
                        curator = str((board.get("user") or {}).get("username") or "")
                        for pin in body["pins"]:
                            for item in parse_huaban({"pins": [pin]}, str(board.get("title") or "花瓣画板参考")):
                                # The board owner/re-pinner is a curator, not verified original author.
                                results.append(SeedCandidate(item.source, item.title, item.image_url, item.source_url,
                                    "", item.width, item.height, seed.url, "", curator or item.author, 0))
                        results = dedupe_candidates(results, limit)
                        if len(results) >= limit:
                            break
            except HuabanBrowserError as exc:
                if exc.http_status == 404:
                    warnings.append(f"花瓣画板 {seed.url} 不存在或不可访问（HTTP404）；继续读取其他指定画板。")
                    continue
                raise
    except Exception as exc:
        message = user_error(exc, "画板采集") + " 已停止画板读取，没有改为关键词搜索。"
        warnings.append(message)
        if not results:
            raise SourceError(message) from exc
    if not results:
        raise SourceError("花瓣画板没有可用图片，可能为空、私密或访问受限；没有改为关键词搜索。")
    return results


def _search_huaban(queries: list[str], limit: int, settings: dict) -> list[Candidate]:
    browser_port = settings.get("huaban_browser_port") or os.getenv("HUABAN_BROWSER_CDP_PORT", "")
    if browser_port:
        from huaban_browser import HuabanBrowserBridge, user_error

        try:
            bridge = HuabanBrowserBridge(
                port=int(browser_port),
                config_dir=settings.get("huaban_browser_config_dir") or os.getenv("HUABAN_BROWSER_CONFIG_DIR", ""),
            )
        except Exception as exc:
            raise SourceError(user_error(exc, "搜索")) from exc

        settings["huaban_transport"] = "browser"
        results: list[Candidate] = []
        warnings = settings.get("warnings")
        deadline = settings["deadline"]
        retry_used = False
        for position, query in enumerate(queries, 1):
            if len(results) >= limit:
                break
            if time.monotonic() >= deadline:
                message = "花瓣搜索达到时间上限，剩余关键词未搜索。"
                if isinstance(warnings, list):
                    warnings.append(message)
                if results:
                    return results
                raise SourceError(message)
            for attempt in range(2):
                # A single slow term must not consume the whole source budget.
                # Each call owns a new tab, including the one permitted retry.
                attempt_deadline = min(deadline, time.monotonic() + 20)
                try:
                    pairs = bridge.search_with_queries([query], limit=limit, deadline=attempt_deadline)
                    # Keep responses paired with their actual search term;
                    # missing or malformed earlier responses cannot shift it.
                    for result_query, body in pairs:
                        results.extend(parse_huaban(body, result_query))
                        results = dedupe_candidates(results, limit)
                    break
                except Exception as exc:
                    transient = getattr(exc, "code", None) in {"timeout", "network_error"}
                    # HTTP refusals never qualify as transient network errors.
                    transient = transient and getattr(exc, "http_status", None) is None
                    if attempt == 0 and transient and not retry_used and time.monotonic() < deadline:
                        retry_used = True
                        continue
                    message = f"花瓣第 {position} 个关键词：{user_error(exc, '搜索')}"
                    if retry_used:
                        message += " 本来源已使用 1 次重试，停止继续搜索。"
                    else:
                        message += " 剩余关键词未搜索。"
                    if isinstance(warnings, list):
                        warnings.append(message)
                    if results:
                        return results
                    raise SourceError(message) from exc
        return results
    results: list[Candidate] = []
    with httpx.Client(timeout=settings["timeout"], follow_redirects=False, headers={"User-Agent": USER_AGENT, "Referer": "https://huaban.com/"}) as client:
        for query in queries:
            if time.monotonic() >= settings["deadline"]:
                break
            data = _request_json(client, "https://huaban.com/v3/search/file", "huaban", params={
                "text": query, "sort": "all", "limit": min(50, limit), "page": 1, "position": "search_pins",
                "fields": "pins:PIN|total,facets,split_words,relations,rec_topic_material,topics",
            })
            results.extend(parse_huaban(data, query))
            results = dedupe_candidates(results, limit)
            if len(results) >= limit:
                break
    return results


def parse_artstation_project(project: dict, detail: dict | None = None) -> list[Candidate]:
    title = str((detail or {}).get("title") or project.get("title") or "ArtStation 作品")
    user = (detail or {}).get("user") or project.get("user") or {}
    author = str(user.get("full_name") or user.get("username") or "")
    source_url = normalize_url(project.get("url"))
    if not source_url and project.get("hash_id"):
        source_url = "https://www.artstation.com/artwork/" + str(project["hash_id"])
    results = []
    for asset in (detail or {}).get("assets", []):
        if not isinstance(asset, dict) or not asset.get("has_image") or asset.get("has_embedded_player"):
            continue
        url = normalize_url(asset.get("image_url"))
        if url:
            results.append(Candidate("artstation", title, url, source_url, author, _int(asset.get("width")), _int(asset.get("height"))))
    if not results:
        cover = normalize_url(project.get("cover_url") or project.get("smaller_square_cover_url"))
        if cover:
            results.append(Candidate("artstation", title + "（作品封面）", cover, source_url, author))
    return results


def _search_artstation(queries: list[str], limit: int, settings: dict) -> list[Candidate]:
    results: list[Candidate] = []
    with httpx.Client(timeout=settings["timeout"], follow_redirects=False, headers={"User-Agent": USER_AGENT, "Accept": "application/json", "Referer": "https://www.artstation.com/search"}) as client:
        detail_blocked = False
        for query in queries:
            if time.monotonic() >= settings["deadline"]:
                break
            data = _request_json(client, "https://www.artstation.com/api/v2/search/projects.json", "artstation", params={
                "query": query, "page": 1, "per_page": max(3, min(50, limit)), "sorting": "relevance",
            })
            projects = data.get("data", []) if isinstance(data, dict) else []
            for project in projects[:min(30, limit)]:
                if not isinstance(project, dict) or project.get("is_adult_content") or project.get("hide_as_adult"):
                    continue
                detail = None
                if not detail_blocked and project.get("hash_id") and time.monotonic() < settings["deadline"]:
                    try:
                        detail = _request_json(client, "https://www.artstation.com/projects/" + str(project["hash_id"]) + ".json", "artstation")
                        if not isinstance(detail, dict):
                            detail = None
                    except SourceError:
                        # One failure disables details for this run, avoiding repeated blocks.
                        detail_blocked = True
                results.extend(parse_artstation_project(project, detail))
                results = dedupe_candidates(results, limit)
                if len(results) >= limit:
                    return results
    return results


def _read_pinterest_cookies(path_value: str) -> list[dict]:
    if not isinstance(path_value, str) or "\x00" in path_value:
        raise SourceError("Pinterest Cookies 文件不存在或过大。请提供你自己的 Netscape TXT 或 JSON Cookies 文件路径。")
    path = Path(path_value).expanduser()
    try:
        st = path.lstat()
    except OSError:
        raise SourceError("Pinterest Cookies 文件不存在或过大。请提供你自己的 Netscape TXT 或 JSON Cookies 文件路径。") from None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode) or st.st_size > 2_000_000:
        raise SourceError("Pinterest Cookies 文件不存在或过大。请提供你自己的 Netscape TXT 或 JSON Cookies 文件路径。")
    try:
        resolved = path.resolve(strict=True)
        st_resolved = resolved.lstat()
        if stat.S_ISLNK(st_resolved.st_mode) or not stat.S_ISREG(st_resolved.st_mode) or st_resolved.st_size > 2_000_000:
            raise ValueError
        text = resolved.read_text(encoding="utf-8")
        if text.lstrip().startswith("["):
            records = json.loads(text)
        else:
            jar = MozillaCookieJar(str(resolved))
            jar.load(ignore_discard=True, ignore_expires=True)
            records = [{"name": c.name, "value": c.value, "domain": c.domain, "path": c.path, "secure": c.secure, "expiry": c.expires} for c in jar]
        records = [c for c in records if isinstance(c, dict) and (str(c.get("domain", "")).lstrip(".") == "pinterest.com" or str(c.get("domain", "")).endswith(".pinterest.com"))]
        if not records:
            raise ValueError
        return records
    except (OSError, ValueError):
        raise SourceError("Pinterest Cookies 格式不可用。请提供含 pinterest.com 条目的 Netscape TXT 或 JSON 文件。") from None


def _search_pinterest(queries: list[str], limit: int, settings: dict) -> list[Candidate]:
    """Isolate pinterest-dl so its cookie bootstrap cannot hang indefinitely."""
    cookie_path = settings.get("pinterest_cookies") or ""
    if cookie_path:
        _read_pinterest_cookies(cookie_path)  # Validate before starting any requests.
    request = {"queries": queries, "limit": limit, "timeout": settings["timeout"], "cookies": str(cookie_path)}
    try:
        result = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--pinterest-worker"],
            input=json.dumps(request), text=True, capture_output=True, check=False,
            timeout=max(1, settings["deadline"] - time.monotonic()),
            **quiet_subprocess(),
        )
        data = json.loads(result.stdout)
        if data.get("error"):
            raise SourceError("Pinterest 搜索暂不可用，可能被限流或需要登录。请稍后再试；也可在设置中填写你自己的 Cookies 文件路径。")
        return [Candidate(**item) for item in data.get("items", [])]
    except subprocess.TimeoutExpired:
        raise SourceError("Pinterest 搜索已超时并停止。请检查网络，减少搜索词，或在设置中填写你自己的 Cookies 文件路径。") from None
    except (OSError, ValueError, TypeError):
        raise SourceError("Pinterest 采集器启动失败，请运行项目的安装脚本恢复 pinterest-dl 依赖。") from None


def _pinterest_worker() -> None:
    import contextlib
    try:
        data = json.load(sys.stdin)
        with contextlib.redirect_stdout(sys.stderr):
            from pinterest_dl import PinterestDL
            scraper = PinterestDL.with_api(timeout=data["timeout"], verbose=False, max_retries=1, retry_delay=0.2)
            if data.get("cookies"):
                scraper.with_cookies(_read_pinterest_cookies(data["cookies"]))
            results: list[Candidate] = []
            for query in data["queries"]:
                media = scraper.search(query=query, num=data["limit"], min_resolution=(0, 0), caption_from_title=True)
                for item in media:
                    resolution = item.resolution or (0, 0)
                    results.append(Candidate("pinterest", item.alt or query, item.src, item.origin or f"https://www.pinterest.com/pin/{item.id}/", "", _int(resolution[0]), _int(resolution[1])))
                results = dedupe_candidates(results, data["limit"])
                if len(results) >= data["limit"]:
                    break
        print(json.dumps({"items": [asdict(item) for item in results]}, ensure_ascii=False))
    except Exception as exc:
        # Never print cookie values or arbitrary upstream response bodies.
        print(json.dumps({"error": type(exc).__name__}))


def _source_urls(settings: dict, source: str) -> list[str]:
    values = settings.get("source_urls") or []
    if isinstance(values, dict):
        values = values.get(source) or []
    if isinstance(values, str):
        values = re.split(r"[\s,]+", values)
    return list(dict.fromkeys(normalize_url(v) for v in values
                              if normalize_url(v) and source_url_type(v) == source))[:10]


def _behance_dimensions(module: dict, image_url: str) -> tuple[int, int]:
    """Module width is a layout measurement; read matching asset dimensions."""
    sizes = module.get("imageSizes") or {}
    available = sizes.get("allAvailable") or [] if isinstance(sizes, dict) else []
    for size in available:
        if isinstance(size, dict) and normalize_url(size.get("url")) == normalize_url(image_url):
            return _int(size.get("width")), _int(size.get("height"))
    return 0, 0


class _BehanceRequestStopped(SourceError):
    """End network requests for this source after an upstream failure or deadline."""


_BEHANCE_SEARCH_QUERY = """query ReferenceSearch($term: query, $first: Int!, $after: String) {
  search(type: PROJECT, first: $first, query: $term, after: $after) {
    nodes { __typename ... on Project {
      id name url owners { displayName username } covers { size_404 { url } }
    } }
    pageInfo { endCursor hasNextPage }
  }
}"""


def _behance_request_json(client: httpx.Client, settings: dict, url: str, **kwargs: Any) -> dict:
    remaining = settings["deadline"] - time.monotonic()
    if remaining <= 0:
        raise _BehanceRequestStopped("Behance 搜索达到时间上限，请减少搜索词后重试。")
    method = kwargs.pop("method", "GET")
    try:
        with client.stream(method, url, timeout=min(settings["timeout"], remaining), **kwargs) as response:
            if response.status_code in (401, 403):
                raise _BehanceRequestStopped(f"Behance 拒绝了公开访问（HTTP {response.status_code}），请稍后再试或使用指定作品链接。")
            if response.status_code == 429:
                raise _BehanceRequestStopped("Behance 限制了请求频率，请稍后再试。")
            response.raise_for_status()
            content = bytearray()
            for chunk in response.iter_bytes():
                if time.monotonic() >= settings["deadline"]:
                    raise _BehanceRequestStopped("Behance 搜索达到时间上限，请减少搜索词后重试。")
                content.extend(chunk)
                if len(content) > 2_000_000:
                    raise _BehanceRequestStopped("Behance 返回内容过大，本次读取已停止。")
        payload = json.loads(content)
        if not isinstance(payload, dict) or payload.get("errors"):
            raise _BehanceRequestStopped("Behance 公开接口返回了非预期内容，请稍后再试。")
        return payload
    except httpx.HTTPStatusError as exc:
        raise _BehanceRequestStopped(f"Behance 请求失败（HTTP {exc.response.status_code}），请稍后再试。") from None
    except httpx.TimeoutException:
        raise _BehanceRequestStopped("Behance 请求超时，请检查网络后重试。") from None
    except httpx.RequestError:
        raise _BehanceRequestStopped("无法连接 Behance，请检查网络或代理。") from None
    except (ValueError, TypeError):
        raise _BehanceRequestStopped("Behance 返回了无法读取的内容，请稍后再试。") from None


def _behance_projects(payload: dict) -> list[dict]:
    data = payload.get("data")
    search = data.get("search") if isinstance(data, dict) else None
    if not isinstance(search, dict) or not isinstance(search.get("nodes"), list):
        raise SourceError("Behance 搜索响应格式已改变，请稍后再试或使用作品链接。")
    projects = []
    for project in search["nodes"][:30]:
        if not isinstance(project, dict) or project.get("__typename") != "Project":
            continue
        source_url = normalize_url(project.get("url"))
        project_id = project.get("id")
        if isinstance(project_id, bool) or not isinstance(project_id, (str, int)) or not str(project_id).isdigit():
            continue
        if source_url_type(source_url) != "behance" or re.match(r"^/gallery/(\d+)", urlsplit(source_url).path).group(1) != str(project_id):
            continue
        projects.append({**project, "url": source_url})
    return projects


def _behance_author(project: dict) -> str:
    owners = project.get("owners")
    return ", ".join(str(owner.get("displayName") or owner.get("username") or "")
                     for owner in owners[:12] if isinstance(owner, dict)) if isinstance(owners, list) else ""


def _behance_project_images(project: dict, limit: int) -> list[Candidate]:
    if project.get("matureAccess") not in (None, "allowed"):
        return []
    modules = project.get("allModules")
    results = []
    for module in modules[:200] if isinstance(modules, list) else []:
        if not isinstance(module, dict) or module.get("__typename") != "ImageModule":
            continue
        sizes = module.get("imageSizes")
        sizes = sizes if isinstance(sizes, dict) else {}
        for name in ("size_original", "size_max_3840", "size_fs"):
            size = sizes.get(name)
            if not isinstance(size, dict):
                continue
            url = normalize_url(size.get("url"))
            if url and _int(size.get("width")) * _int(size.get("height")) <= 40_000_000:
                results.append(Candidate("behance", str(project.get("name") or "Behance 作品"), url,
                                         project["url"], _behance_author(project), _int(size.get("width")), _int(size.get("height"))))
                break
        if len(results) >= limit:
            break
    return results


def _search_behance_keywords(queries: list[str], limit: int, settings: dict) -> list[Candidate]:
    if not queries:
        raise SourceError("Behance 请填写搜索词，或粘贴 behance.net/gallery/… 作品链接。")
    # This is an anonymous, per-run site session, not an account/login cookie.
    session_id = str(uuid.uuid4())
    headers = {"User-Agent": "Mozilla/5.0", "Accept": "application/json", "Origin": "https://www.behance.net",
               "X-Requested-With": "XMLHttpRequest", "X-BCP": session_id}
    results: list[Candidate] = []
    seen_projects: set[str] = set()
    warnings = settings.get("warnings")
    details_available = True
    stop_requests = False
    per_project = max(1, min(6, (limit + 5) // 6))
    with httpx.Client(timeout=settings["timeout"], follow_redirects=False, headers=headers) as client:
        client.cookies.set("bcp", session_id, domain="www.behance.net")
        for query in queries[:3]:
            if len(results) >= limit:
                break
            try:
                payload = _behance_request_json(client, settings, "https://www.behance.net/v3/graphql", method="POST",
                    headers={"Referer": "https://www.behance.net/search/projects?" + urlencode({"search": query})},
                    json={"query": _BEHANCE_SEARCH_QUERY, "variables": {"term": query, "first": min(30, max(6, limit)), "after": None}})
                projects = _behance_projects(payload)
            except SourceError as exc:
                if not results:
                    raise
                if isinstance(warnings, list):
                    warnings.append(str(exc))
                break  # No repeated requests after a block, malformed response or throttling.
            for project in projects:
                project_id = str(project["id"])
                if project_id in seen_projects:
                    continue
                seen_projects.add(project_id)
                images = []
                if details_available:
                    detail_query = "query ReferenceProject { project(id: " + project_id + ") { id name url matureAccess owners { displayName username } allModules { __typename ... on ImageModule { id imageSizes { size_original { url width height } size_max_3840 { url width height } size_fs { url width height } } } } } }"
                    try:
                        detail = _behance_request_json(client, settings, "https://www.behance.net/v3/graphql", method="POST",
                                                     headers={"Referer": project["url"]}, json={"query": detail_query})
                        data = detail.get("data")
                        full_project = data.get("project") if isinstance(data, dict) else None
                        if not isinstance(full_project, dict) or str(full_project.get("id")) != project_id:
                            raise SourceError("Behance 作品详情暂不可用。")
                        # Keep the verified search source instead of trusting an unrelated detail URL.
                        full_project = {**project, **full_project, "url": project["url"]}
                        if full_project.get("matureAccess") not in (None, "allowed"):
                            continue
                        images = _behance_project_images(full_project, per_project)
                    except SourceError as exc:
                        details_available = False
                        stop_requests = isinstance(exc, _BehanceRequestStopped)
                        if isinstance(warnings, list):
                            warnings.append(str(exc) + " 本次其余作品仅使用已取得的搜索封面，并在标题标注。")
                if not images:
                    covers = project.get("covers")
                    size = covers.get("size_404") if isinstance(covers, dict) else None
                    url = normalize_url(size.get("url")) if isinstance(size, dict) else ""
                    if url:
                        images = [Candidate("behance", str(project.get("name") or "Behance 作品") + "（作品封面）",
                                            url, project["url"], _behance_author(project))]
                results.extend(images)
                results = dedupe_candidates(results, limit)
                if len(results) >= limit or time.monotonic() >= settings["deadline"]:
                    break
            if stop_requests:
                break
    if not results:
        raise SourceError("Behance 搜索没有找到可用图片，请换更简短的关键词或稍后重试。")
    return results


def _search_behance(queries: list[str], limit: int, settings: dict) -> list[Candidate]:
    urls = [u for u in _source_urls(settings, "behance") if urlsplit(u).hostname in ("behance.net", "www.behance.net") and re.match(r"^/gallery/\d+", urlsplit(u).path)]
    if not urls:
        if any(urlsplit(u).hostname in ("behance.net", "www.behance.net") for u in _source_urls(settings, "behance")):
            raise SourceError("Behance 来源链接请填写 behance.net/gallery/… 作品链接。")
        return _search_behance_keywords(queries, limit, settings)
    results: list[Candidate] = []
    for url in urls:
        if time.monotonic() >= settings["deadline"]:
            break
        try:
            response = subprocess.run(
                [sys.executable, "-m", "gallery_dl", "--config-ignore", "--no-input", "--no-download", "--no-postprocessors", "--dump-json", "--range", f"1-{limit}", "--retries", "0", "--http-timeout", str(settings["timeout"]), "-o", "cache.file=:memory:", url],
                text=True, capture_output=True, check=False, timeout=max(1, settings["deadline"] - time.monotonic()),
                **quiet_subprocess(),
            )
            records = json.loads(response.stdout)
            for record in records:
                if not isinstance(record, list) or len(record) < 3 or record[0] != 3 or not isinstance(record[2], dict):
                    continue
                meta = record[2]
                if str(meta.get("extension", "")).lower() not in ("jpg", "jpeg", "png", "webp", "gif", "avif"):
                    continue
                module = meta.get("module") or {}
                width, height = _behance_dimensions(module, record[1])
                results.append(Candidate("behance", str(meta.get("title") or meta.get("name") or "Behance 作品"), record[1], url, str(meta.get("user") or ""), width, height))
        except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
            continue
        results = dedupe_candidates(results, limit)
        if len(results) >= limit:
            break
    if not results:
        raise SourceError("Behance 作品链接当前无法读取，可能需要登录或被平台拦截。请先跳过该来源，或下载图片后手动导入。")
    return results


def _x_request_json(client: httpx.Client, endpoint: str, timeout: float, deadline: float | None = None, search: bool = False) -> dict[str, Any]:
    """Fetch one bounded public FxTwitter status/search envelope."""
    deadline = deadline if deadline is not None else time.monotonic() + timeout
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise SourceError("X 公开帖子读取达到时间上限，请稍后重试。")
    try:
        # Public X requests never reuse cookies set by an earlier response.
        client.cookies.clear()
        with client.stream("GET", endpoint, timeout=min(timeout, remaining)) as response:
            if time.monotonic() >= deadline:
                raise SourceError("X 公开帖子读取达到时间上限，请稍后重试。")
            if response.status_code in (401, 403):
                raise SourceError("X 公开接口拒绝访问（HTTP %d）；请稍后重试或跳过 X。" % response.status_code)
            if response.status_code == 404 and not search:
                raise SourceError("X 公开帖子不存在，或该帖子当前不可公开读取（HTTP 404）。")
            if response.status_code == 429:
                raise SourceError("X 公开接口限制了请求频率（HTTP 429）；请稍后重试。")
            if response.status_code in (301, 302, 303, 307, 308):
                raise SourceError("X 公开接口返回了跳转，已停止读取以保护来源链接。")
            if response.status_code != 200 and not (search and response.status_code == 404):
                raise SourceError("X 公开接口请求失败（HTTP %d），请稍后重试。" % response.status_code)
            body = bytearray()
            for chunk in response.iter_bytes():
                if time.monotonic() >= deadline:
                    raise SourceError("X 公开帖子读取达到时间上限，请稍后重试。")
                if len(body) + len(chunk) > 4 * 1024 * 1024:
                    raise SourceError("X 公开接口返回内容过大，已停止读取。")
                body.extend(chunk)
            if time.monotonic() >= deadline:
                raise SourceError("X 公开帖子读取达到时间上限，请稍后重试。")
            try:
                payload = json.loads(bytes(body))
            except (ValueError, UnicodeError, RecursionError):
                raise SourceError("X 公开接口返回了无法解析的内容，请稍后重试。") from None
            if not isinstance(payload, dict):
                raise SourceError("X 公开接口返回格式无效，请稍后重试。")
            # FxTwitter can return a 200 envelope with a business-level error.
            error = payload.get("error")
            code = _int(error.get("code")) if isinstance(error, dict) else 0
            code = code or _int(payload.get("code"))
            if search:
                # The documented search 404 is a JSON empty timeline, not a
                # missing endpoint. Unrelated/malformed 404 responses still stop.
                if response.status_code == 404:
                    if payload.get("code") == 404 and payload.get("results") == [] and not error:
                        return {"code": 404, "results": []}
                    raise SourceError("X 公开搜索返回了异常响应（HTTP 404），请稍后重试。")
                if code == 404:
                    return {"code": 404, "results": []}
                if code in (401, 403):
                    raise SourceError("X 公开搜索接口拒绝访问，请稍后重试或跳过 X。")
                if code == 429:
                    raise SourceError("X 公开搜索接口限制了请求频率，请稍后重试。")
                if code not in (0, 200):
                    raise SourceError("X 公开搜索接口当前暂不可用，请稍后重试。")
                if not isinstance(payload.get("results"), list):
                    raise SourceError("X 公开搜索接口没有返回有效搜索结果，请稍后重试。")
                return payload
            if not isinstance(payload.get("tweet"), dict):
                if code == 404:
                    raise SourceError("X 公开帖子不存在，或该帖子当前不可公开读取。")
                raise SourceError("X 公开接口没有返回可用帖子信息，请检查公开链接。")
            return payload
    except SourceError:
        raise
    except httpx.TimeoutException:
        raise SourceError("X 公开接口请求超时，请稍后重试或跳过 X。") from None
    except httpx.RequestError:
        raise SourceError("无法连接 X 公开接口，请检查网络后重试。") from None


def _x_tweet_candidates(payload: dict[str, Any], fallback_source: str, status_id: str, limit: int) -> list[Candidate]:
    tweet = payload.get("tweet")
    if not isinstance(tweet, dict):
        return []
    tweet_id = tweet.get("id")
    if tweet_id is not None and (isinstance(tweet_id, bool) or str(tweet_id) != status_id):
        return []
    author_info = tweet.get("author") if isinstance(tweet.get("author"), dict) else {}
    username = author_info.get("screen_name")
    if not isinstance(username, str) or not _X_SCREEN_NAME.fullmatch(username):
        username = ""
    api_source = _x_link(tweet.get("url"))
    if tweet.get("url") is not None and (api_source is None or api_source[2] != status_id):
        return []
    if api_source is not None:
        source_url = api_source[0]
    else:
        source_url = f"https://x.com/{username}/status/{status_id}" if username else fallback_source
    title = tweet.get("text") if isinstance(tweet.get("text"), str) else "X 公开帖子"
    title = title.strip()[:1000] or "X 公开帖子"
    author = author_info.get("name") if isinstance(author_info.get("name"), str) else username
    if any(tweet.get(key) for key in ("retweeted_tweet", "retweeted_status", "retweet", "reposted_by")) or tweet.get("is_retweet") is True:
        return []
    media = tweet.get("media") if isinstance(tweet.get("media"), dict) else {}
    photos = media.get("photos")
    if not isinstance(photos, list):
        return []
    results: list[Candidate] = []
    seen: set[str] = set()
    for photo in photos:
        if len(results) >= limit:
            break
        if not isinstance(photo, dict):
            continue
        kind = photo.get("type")
        if kind is not None and kind != "photo":
            continue
        image_url = normalize_url(photo.get("url"))
        if not image_url:
            continue
        key = _image_key(image_url)
        if key in seen:
            continue
        seen.add(key)
        results.append(Candidate("x", title, image_url, source_url, str(author or "")[:300], _int(photo.get("width")), _int(photo.get("height"))))
    return results


def _search_x_keywords(queries: list[str], limit: int, settings: dict) -> list[Candidate]:
    """Experimental public media search; stop on upstream failure or throttling."""
    if not queries:
        raise SourceError("X 请填写搜索词，或粘贴 x.com/用户名/status/… 公开帖子链接。")
    results: list[Candidate] = []
    errors: list[str] = []
    warnings = settings.get("warnings")
    deadline = settings["deadline"]
    empty_timelines = 0
    with httpx.Client(timeout=settings["timeout"], follow_redirects=False, headers={"User-Agent": X_API_USER_AGENT, "Accept": "application/json"}) as client:
        for position, query in enumerate(queries[:3], 1):
            if len(results) >= limit:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                message = "X 搜索达到时间上限，剩余关键词未搜索。"
                errors.append(message)
                if isinstance(warnings, list):
                    warnings.append(message)
                break
            if not re.search(r"\bfilter:images\b", query, re.IGNORECASE):
                query += " filter:images"
            endpoint = "https://api.fxtwitter.com/2/search?" + urlencode({"q": query, "feed": "media", "count": min(100, max(10, limit * 2))})
            try:
                payload = _x_request_json(client, endpoint, min(settings["timeout"], remaining), deadline=deadline, search=True)
            except SourceError as exc:
                message = f"X 第 {position} 次关键词搜索：{exc}"
                errors.append(message)
                if isinstance(warnings, list):
                    warnings.append(message)
                break
            if payload.get("code") == 404:
                empty_timelines += 1
            for post in payload["results"][:100]:
                if len(results) >= limit:
                    break
                if not isinstance(post, dict):
                    continue
                source = _x_link(post.get("url"))
                post_id = post.get("id")
                if source is None or isinstance(post_id, bool) or not isinstance(post_id, (str, int)) or str(post_id) != source[2]:
                    continue
                results.extend(_x_tweet_candidates({"tweet": post}, source[0], source[2], limit))
                results = dedupe_candidates(results, limit)
    if not results:
        if errors:
            raise SourceError(errors[0])
        raise SourceError("X 搜索没有匹配到可用图片，或上游搜索时间线暂不可用；请换关键词或稍后重试。")
    if empty_timelines and isinstance(warnings, list):
        warnings.append(f"X 有 {empty_timelines} 个关键词未返回结果（未匹配或上游搜索时间线暂不可用）。")
    return results


def _search_x(queries: list[str], limit: int, settings: dict) -> list[Candidate]:
    values = settings.get("source_urls") or []
    if isinstance(values, dict):
        values = values.get("x") or []
    if isinstance(values, str):
        values = re.split(r"[\s,]+", values)
    # Do not let normalize_url turn a protocol-relative or otherwise unsafe
    # caller value into an accepted X source link.
    urls = list(dict.fromkeys(value.strip() for value in values if isinstance(value, str) and _x_link(value)))
    if not urls:
        return _search_x_keywords(queries, limit, settings)
    results: list[Candidate] = []
    errors: list[str] = []
    warnings = settings.get("warnings")
    if len(urls) > 10:
        if isinstance(warnings, list):
            warnings.append("X 最多读取 10 个公开帖子链接，多出的链接未读取。")
        urls = urls[:10]
    deadline = settings["deadline"]
    with httpx.Client(timeout=settings["timeout"], follow_redirects=False, headers={"User-Agent": X_API_USER_AGENT, "Accept": "application/json"}) as client:
        for position, raw_url in enumerate(urls, 1):
            if len(results) >= limit:
                break
            if time.monotonic() >= deadline:
                message = "X 读取达到时间上限，剩余帖子未读取。"
                errors.append(message)
                if isinstance(warnings, list):
                    warnings.append(message)
                break
            parsed = _x_link(raw_url)
            if parsed is None:
                continue
            canonical, api_path, status_id = parsed
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                message = "X 读取达到时间上限，剩余帖子未读取。"
                errors.append(message)
                if isinstance(warnings, list):
                    warnings.append(message)
                break
            try:
                payload = _x_request_json(client, "https://api.fxtwitter.com/" + api_path, min(settings["timeout"], remaining), deadline=deadline)
            except SourceError as exc:
                message = str(exc)
                errors.append(message)
                if isinstance(warnings, list):
                    warnings.append(f"X 第 {position} 个公开帖子链接：{message}")
                continue
            # The next post can repeat photos from earlier links. Keep enough
            # valid photos before the combined result is deduplicated.
            candidates = _x_tweet_candidates(payload, canonical, status_id, limit)
            if not candidates and isinstance(warnings, list):
                warnings.append(f"X 第 {position} 个公开帖子没有可用的原始图片；视频、引用帖和头像不会作为参考图导入。")
            results.extend(candidates)
            results = dedupe_candidates(results, limit)
    if not results:
        if errors:
            raise SourceError(errors[0])
        raise SourceError("X 公开帖子没有可用的原始图片；视频、引用帖和头像不会作为参考图导入。")
    return results


def _search_pixiv(queries: list[str], limit: int, settings: dict) -> list[Candidate]:
    from pixiv_collector import search_pixiv
    return search_pixiv(queries, limit, settings)


def _search_weibo(seeds: list, limit: int, settings: dict) -> list[Candidate]:
    """Read public posts only; never expand a profile into an anonymous search."""
    from types import SimpleNamespace
    from art_collector.platform_auth import cookie_file, data_directory
    config = SimpleNamespace(data_dir=Path(settings.get('art_collector_data_dir') or data_directory()))
    if (not seeds or any(seed.kind != 'work' for seed in seeds)) and cookie_file(config, 'weibo'):
        from art_collector.auto_discovery import _discover_weibo
        from art_collector.collectors.base import PlatformCircuitBreaker
        terms = [seed.url for seed in seeds if seed.kind == 'author'] if seeds else settings.get('weibo_queries', [])
        entries, status, _ = _discover_weibo([(None, term) for term in terms], limit, set(), set(),
                                            PlatformCircuitBreaker(), config=config,
                                            cancel_event=settings.get('cancel_event'), deadline=settings.get('deadline'))
        results = [SeedCandidate('weibo', e['title'], e['image_url'], e['source_url'], e['author']['name'],
                                 seed_url=terms[0] if seeds and terms else '', author_url=e['author']['profile_url']) for e in entries]
        # Explicit work URLs retain their existing bounded public-post path.
        works = [seed for seed in seeds if seed.kind == 'work']
        if works and len(results) < limit:
            results.extend(_search_weibo(works, limit - len(results), settings))
        if not results:
            raise SourceError(status.get('note') or '微博没有找到新的匹配图片，请更换关键词或作者。')
        if status.get('note'):
            settings.setdefault('warnings', []).append(status['note'])
        return dedupe_candidates(results, limit)
    if not seeds:
        raise SourceError("微博不支持匿名全站关键词搜图，请粘贴微博公开帖子链接，或通过「画师日更」从已登录浏览器导出。")
    results, errors = [], []
    restricted = "微博公开帖子当前无法匿名读取，可能需要登录或访问受限；请通过「画师日更」从已登录浏览器导出。"
    with httpx.Client(timeout=settings["timeout"], follow_redirects=False,
                      headers={"User-Agent": USER_AGENT, "Referer": "https://weibo.com/"}) as client:
        for seed in seeds[:10]:
            event = settings.get("cancel_event")
            if event is not None and event.is_set():
                raise InterruptedError("采集已取消")
            if seed.kind != "work":
                errors.append("微博作者主页请通过「画师日更」从已登录浏览器导出，或粘贴具体公开帖子链接。")
                continue
            try:
                remaining = settings["deadline"] - time.monotonic()
                if remaining <= 0:
                    raise SourceError("微博公开帖子读取达到时间上限。")
                client.cookies.clear()
                identifier = urlsplit(seed.url).path.rsplit("/", 1)[-1]
                with client.stream("GET", "https://m.weibo.cn/statuses/show", params={"id": identifier},
                                   timeout=min(settings["timeout"], remaining)) as response:
                    if response.status_code != 200:
                        raise SourceError(restricted)
                    content = bytearray()
                    for chunk in response.iter_bytes():
                        if event is not None and event.is_set():
                            raise InterruptedError("采集已取消")
                        if time.monotonic() >= settings["deadline"] or len(content) + len(chunk) > 2 * 1024 * 1024:
                            raise SourceError("微博公开帖子读取超过时间或大小限制。")
                        content.extend(chunk)
                payload = json.loads(content)
                data = payload.get("data") if isinstance(payload, dict) and payload.get("ok") == 1 else None
                if not isinstance(data, dict):
                    raise SourceError(restricted)
                if identifier not in {str(data.get("id", "")), str(data.get("idstr", "")), str(data.get("bid", ""))}:
                    raise SourceError("微博返回的帖子与指定链接不匹配，已停止读取。")
                user = data.get("user") if isinstance(data.get("user"), dict) else {}
                title = re.sub(r"<[^>]*>", "", str(data.get("text") or "微博公开帖子"))[:300]
                pics = data.get("pics") if isinstance(data.get("pics"), list) else []
                for pic in pics[:100]:
                    original = pic.get("large") if isinstance(pic, dict) else None
                    if not isinstance(original, dict):
                        continue
                    url = normalize_url(original.get("url"))
                    host = urlsplit(url).hostname or ""
                    if url and (host == "sinaimg.cn" or host.endswith(".sinaimg.cn")):
                        results.append(SeedCandidate("weibo", title, url, seed.url, str(user.get("screen_name") or ""),
                                                     seed_url=seed.url,
                                                     author_url=f"https://weibo.com/u/{user['id']}" if str(user.get("id", "")).isdigit() else ""))
                results = dedupe_candidates(results, limit)
                if len(results) >= limit:
                    break
            except (httpx.HTTPError, ValueError, SourceError) as exc:
                errors.append(str(exc) if isinstance(exc, SourceError) else restricted)
                break  # No retries or further requests after an access refusal.
    if not results:
        raise SourceError(errors[0] if errors else "微博公开帖子没有可用图片；请提供含图片的公开帖子链接。")
    settings.setdefault("warnings", []).extend(dict.fromkeys(errors))
    return results


def search_source(source: str, queries: list[str], limit: int, settings: dict | None = None) -> list[Candidate]:
    source = source.strip().lower()
    if source not in SOURCE_NAMES:
        raise SourceError(f"暂未接入来源：{source}。当前支持 Pinterest、花瓣、ArtStation、Behance、X、Pixiv、小红书、抖音和微博。")
    limit = min(100, _int(limit))
    if not limit:
        return []
    queries = list(dict.fromkeys(q.strip()[:200] for q in queries if isinstance(q, str) and q.strip()))
    if source in {"artstation", "behance"}:
        # Rank before truncating: planners may emit several Chinese terms first.
        queries.sort(key=lambda q: (not bool(re.search(r"[A-Za-z]", q)), bool(re.search(r"[\u3400-\u9fff]", q))))
    elif source == "huaban":
        queries.sort(key=lambda q: not bool(re.search(r"[\u3400-\u9fff]", q)))
    queries = queries[:6]
    config = dict(settings or {})
    config["timeout"] = max(3, min(20, float(config.get("timeout", 12))))
    config["deadline"] = time.monotonic() + max(10, min(90, float(config.get("source_timeout", 60))))
    seeds = _seed_links(source, config)
    if source == "weibo":
        config['weibo_queries'] = queries
        state = config.get("continuation")
        if not isinstance(state, dict):
            return _search_weibo(seeds, limit, config)
        # Public posts have no search cursor: read once, drain retained images.
        if not state.get("_done"):
            state["_pending"] = _search_weibo(seeds, 100, config)
            state["_done"] = True
        pending = state.get("_pending", [])
        result, state["_pending"] = pending[:limit], pending[limit:]
        state["has_pending"] = bool(state["_pending"])
        state["exhausted"] = not state["has_pending"]
        return result
    if isinstance(config.get("continuation"), dict):
        from batch_collectors import search_batch
        return search_batch(source, queries, limit, config, seeds)
    if seeds and source == "huaban":
        if config.get("discover_following"):
            config.setdefault("warnings", []).append("花瓣画板不支持关注扩展；仅采集指定画板。")
        return _collect_huaban_boards(seeds, limit, config)
    if source in {"xiaohongshu", "douyin"}:
        from social_collectors import search_social
        if config.get("discover_following"):
            config.setdefault("warnings", []).append(f"{SOURCE_NAMES[source]}暂不支持作者关注扩展，仅采集指定范围。")
        if not seeds and not queries:
            raise SourceError("请填写搜索词或作品链接。")
        results = search_social(source, queries, limit, config, seeds)
        if not results:
            raise SourceError(f"{SOURCE_NAMES[source]}没有返回可用图片；请检查搜索词、平台登录和验证状态。")
        return results
    if seeds and source != "pixiv" and (source in {"artstation", "pinterest"} or any(seed.kind != "work" for seed in seeds)):
        from source_discovery import DiscoveryError, collect_seeds
        try:
            return dedupe_candidates([SeedCandidate(**item) for item in collect_seeds(source, seeds, limit, config)], limit)
        except DiscoveryError as exc:
            raise SourceError(str(exc)) from exc
    if config.get("discover_following"):
        config.setdefault("warnings", []).append(f"{SOURCE_NAMES[source]}：当前种子不支持关注发现；仅使用原先指定范围，不会扩展关注网络。")
    if not queries and source not in {"behance", "x", "pixiv"}:
        raise SourceError("请先填写设计需求或搜索词。")
    collectors = {"pinterest": _search_pinterest, "huaban": _search_huaban, "artstation": _search_artstation, "behance": _search_behance, "x": _search_x, "pixiv": _search_pixiv}
    results = dedupe_candidates(collectors[source](queries, limit, config), limit)
    if not results:
        raise SourceError(f"{SOURCE_NAMES[source]} 没有找到可用图片。请换更简短的关键词，或稍后重试。")
    if seeds and source != "pixiv":
        from source_discovery import parse_source_link
        seed_urls = {seed.url: seed for seed in seeds}
        for item in results:
            link = parse_source_link(item.source_url)
            seed = seed_urls.get(link.url) if link else None
            author_url = f"https://x.com/{link.owner}" if link and link.source == "x" and link.owner else ""
            # Preserve the legacy Candidate representation/equality while
            # exposing optional provenance to the application via getattr.
            item.seed_url = seed.url if seed else ""
            item.author_url = author_url
            item.curator = ""
            item.discovery_depth = 0
    return results


if __name__ == "__main__" and sys.argv[1:] == ["--pinterest-worker"]:
    _pinterest_worker()
