"""Bounded, metadata-only collectors for public visual reference sources.

Each collector retains the source page; downloading and visual analysis belong
to the application. Account login and cookie export are deliberately manual.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from http.cookiejar import MozillaCookieJar
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any, Iterable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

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


class SourceError(RuntimeError):
    """A source failed; other source results may still be usable."""


SOURCE_NAMES = {"pinterest": "Pinterest", "huaban": "花瓣", "artstation": "ArtStation", "behance": "Behance"}
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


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


def _image_key(url: str) -> str:
    parts = urlsplit(normalize_url(url))
    path = parts.path
    if parts.hostname == "i.pinimg.com":
        path = re.sub(r"^/(?:originals|\d+x(?:\d+)?(?:_RS)?)/", "/", path)
    if parts.hostname and parts.hostname.endswith("huaban.com"):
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


def _search_huaban(queries: list[str], limit: int, settings: dict) -> list[Candidate]:
    results: list[Candidate] = []
    with httpx.Client(timeout=settings["timeout"], follow_redirects=True, headers={"User-Agent": USER_AGENT, "Referer": "https://huaban.com/"}) as client:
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
    with httpx.Client(timeout=settings["timeout"], follow_redirects=True, headers={"User-Agent": USER_AGENT, "Accept": "application/json", "Referer": "https://www.artstation.com/search"}) as client:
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
    path = Path(path_value).expanduser()
    if not path.is_file() or path.stat().st_size > 2_000_000:
        raise SourceError("Pinterest Cookies 文件不存在或过大。请提供你自己的 Netscape TXT 或 JSON Cookies 文件路径。")
    try:
        if path.read_text(encoding="utf-8").lstrip().startswith("["):
            records = json.loads(path.read_text(encoding="utf-8"))
        else:
            jar = MozillaCookieJar(str(path))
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
    return list(dict.fromkeys(normalize_url(v) for v in values if normalize_url(v)))[:6]


def _behance_dimensions(module: dict, image_url: str) -> tuple[int, int]:
    """Module width is a layout measurement; read matching asset dimensions."""
    sizes = module.get("imageSizes") or {}
    available = sizes.get("allAvailable") or [] if isinstance(sizes, dict) else []
    for size in available:
        if isinstance(size, dict) and normalize_url(size.get("url")) == normalize_url(image_url):
            return _int(size.get("width")), _int(size.get("height"))
    return 0, 0


def _search_behance(queries: list[str], limit: int, settings: dict) -> list[Candidate]:
    urls = [u for u in _source_urls(settings, "behance") if urlsplit(u).hostname in ("behance.net", "www.behance.net") and re.match(r"^/gallery/\d+", urlsplit(u).path)]
    if not urls:
        raise SourceError("Behance 当前支持导入作品链接。请在来源链接栏粘贴 behance.net/gallery/… 作品页，或先取消勾选 Behance。")
    results: list[Candidate] = []
    for url in urls:
        if time.monotonic() >= settings["deadline"]:
            break
        try:
            response = subprocess.run(
                [sys.executable, "-m", "gallery_dl", "--config-ignore", "--no-input", "--no-download", "--no-postprocessors", "--dump-json", "--range", f"1-{limit}", "--retries", "0", "--http-timeout", str(settings["timeout"]), "-o", "cache.file=:memory:", url],
                text=True, capture_output=True, check=False, timeout=max(1, settings["deadline"] - time.monotonic()),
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


def search_source(source: str, queries: list[str], limit: int, settings: dict | None = None) -> list[Candidate]:
    source = source.strip().lower()
    if source not in SOURCE_NAMES:
        raise SourceError(f"暂未接入来源：{source}。首版支持 Pinterest、花瓣、ArtStation 和 Behance 作品链接。")
    limit = min(100, _int(limit))
    if not limit:
        return []
    queries = list(dict.fromkeys(q.strip()[:200] for q in queries if isinstance(q, str) and q.strip()))
    if source == "artstation":
        # Rank before truncating: planners may emit several Chinese terms first.
        queries.sort(key=lambda q: (not bool(re.search(r"[A-Za-z]", q)), bool(re.search(r"[\u3400-\u9fff]", q))))
    elif source == "huaban":
        queries.sort(key=lambda q: not bool(re.search(r"[\u3400-\u9fff]", q)))
    queries = queries[:6]
    config = dict(settings or {})
    config["timeout"] = max(3, min(20, float(config.get("timeout", 12))))
    config["deadline"] = time.monotonic() + max(10, min(90, float(config.get("source_timeout", 60))))
    if not queries and source != "behance":
        raise SourceError("请先填写设计需求或搜索词。")
    collectors = {"pinterest": _search_pinterest, "huaban": _search_huaban, "artstation": _search_artstation, "behance": _search_behance}
    results = dedupe_candidates(collectors[source](queries, limit, config), limit)
    if not results:
        raise SourceError(f"{SOURCE_NAMES[source]} 没有找到可用图片。请换更简短的关键词，或稍后重试。")
    return results


if __name__ == "__main__" and sys.argv[1:] == ["--pinterest-worker"]:
    _pinterest_worker()
