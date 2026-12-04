"""Autonomous multi-platform candidate discovery using configured seeds and public/local adapters."""
from __future__ import annotations

import hashlib
from html.parser import HTMLParser
import json
import os
import re
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

import httpx

from .collectors.base import ComplianceError, PlatformCircuitBreaker
from .collectors.browser_bridge import load_capture
from .config import now
from .evolution_engine import EvolutionEngine
from .storage import atomic_json
from .platform_auth import cookie_file, load_cookie_jar, data_directory, validate_xhs_origin
from types import SimpleNamespace

_MAX_XHS_SEARCH_BYTES = 4 * 1024 * 1024
_XHS_NOTE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
SUPPORTED_PLATFORMS = ("artstation", "pinterest", "x_twitter", "pixiv", "weibo", "xiaohongshu")
PLATFORM_LABELS_ZH = {
    "artstation": "ArtStation",
    "pinterest": "Pinterest",
    "x_twitter": "X / Twitter",
    "pixiv": "Pixiv",
    "xiaohongshu": "小红书",
    "weibo": "微博",
    "manual": "人工采集",
}


def _platform_status(
    platform: str,
    *,
    status: str = "ok",
    found: int = 0,
    note: str = "",
    auth_required: bool = False,
    service_offline: bool = False,
    error_code: str = "",
    action_hint: str = "",
) -> dict[str, Any]:
    return {
        "platform": platform,
        "label": PLATFORM_LABELS_ZH.get(platform, platform),
        "status": status,
        "found": found,
        "note": note,
        "auth_required": auth_required,
        "service_offline": service_offline,
        "error_code": error_code,
        "action_hint": action_hint,
    }


def _split_seed_terms(term: str) -> list[str]:
    cleaned = re.sub(r"[()]", " ", term or "")
    parts = [re.sub(r"\s+", " ", p).strip() for p in re.split(r"\s+OR\s+", cleaned, flags=re.I)]
    return [p for p in parts if p]


def _load_cursor(data_dir: Path) -> dict[str, int]:
    path = data_dir / "seed_cursor.json"
    if path.is_file():
        try:
            import json
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): int(v) for k, v in data.items() if isinstance(v, int)}
        except (OSError, ValueError, TypeError):
            pass
    return {}


def _save_cursor(data_dir: Path, cursor: dict[str, int]) -> None:
    atomic_json(data_dir / "seed_cursor.json", cursor)


def _select_seeds(config, platform: str, cursor: dict[str, int], overrides: dict[str, Any]) -> list[dict[str, Any]]:
    p_cfg = config.sources["platforms"].get(platform, {})
    if not p_cfg.get("enabled", True):
        return []
    active = []
    for seed in p_cfg.get("seeds", []):
        status = overrides.get(f"seed.{seed['id']}.status", seed.get("status", "active"))
        if status != "active":
            continue
        weight = float(overrides.get(f"seed.{seed['id']}.weight", seed.get("weight", 1.0)))
        active.append((weight, seed))
    if not active:
        return []
    active.sort(key=lambda pair: (-pair[0], pair[1]["id"]))
    seeds = [pair[1] for pair in active]
    offset = cursor.get(platform, 0) % len(seeds)
    rotated = seeds[offset:] + seeds[:offset]
    cursor[platform] = (offset + 1) % len(seeds)
    return rotated


def _candidate_fingerprint(platform: str, source_url: str, image_url: str) -> str:
    raw = "|".join((platform, source_url, image_url, "", ""))
    return "cand_" + platform + "_" + hashlib.sha256(raw.encode()).hexdigest()[:16]


def _make_entry(
    platform: str,
    source_url: str,
    image_url: str,
    title: str,
    author: dict[str, Any],
    discovery_mode: str = "search",
    query_id: str | None = None,
    query_text: str | None = None,
    account_handle: str | None = None,
) -> dict[str, Any]:
    return {
        "platform": platform,
        "source_url": source_url,
        "image_url": image_url,
        "is_original_res": True,
        "title": title,
        "author": author,
        "discovery_mode": discovery_mode,
        "query_id": query_id,
        "query_text": query_text,
        "account_handle": account_handle,
    }


def _discover_artstation(
    queries: list[tuple[dict[str, Any] | None, str]],
    needed: int,
    known_ids: set[str],
    known_urls: set[tuple[str, str]],
    breaker: PlatformCircuitBreaker,
    client: httpx.Client | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, dict[str, Any]]]:
    entries: list[dict[str, Any]] = []
    meta_by_id: dict[str, dict[str, Any]] = {}
    status_info: dict[str, Any] = {"platform": "artstation", "label": "ArtStation", "status": "ok", "found": 0, "note": ""}
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
        "Referer": "https://www.artstation.com/search",
    }
    own_client = client is None
    http = client or httpx.Client(timeout=15.0, trust_env=False, follow_redirects=False, headers=headers)
    try:
        detail_blocked = False
        consecutive_detail_403 = 0
        seen_hashes: set[str] = set()
        for seed, term in queries:
            if len(entries) >= needed:
                break
            for subterm in _split_seed_terms(term)[:2]:
                if len(entries) >= needed:
                    break
                for page in range(1, 6):
                    if len(entries) >= needed:
                        break
                    breaker.assert_active("artstation")
                    resp = http.get(
                        "https://www.artstation.com/api/v2/search/projects.json",
                        params={
                            "query": subterm,
                            "page": page,
                            "per_page": max(6, min(50, needed * 3)),
                            "sorting": "relevance",
                        },
                        headers=headers,
                    )
                    breaker.observe("artstation", resp.status_code, resp.text[:512] if resp.status_code >= 400 else "")
                    if resp.status_code >= 400:
                        status_info.update(status="warning", note=f"ArtStation 搜索返回 HTTP {resp.status_code}")
                        continue
                    payload = resp.json()
                    projects = payload.get("data", []) if isinstance(payload, dict) else []
                    if not projects:
                        break
                    for project in projects:
                        if len(entries) >= needed:
                            break
                        if not isinstance(project, dict):
                            continue
                        if project.get("is_adult_content") or project.get("hide_as_adult"):
                            continue
                        hash_id = str(project.get("hash_id") or "").strip()
                        if not hash_id or hash_id in seen_hashes:
                            continue
                        seen_hashes.add(hash_id)
                        source_url = str(project.get("url") or f"https://www.artstation.com/artwork/{hash_id}")
                        title = str(project.get("title") or "ArtStation 作品").strip()
                        detail = None
                        if not detail_blocked:
                            try:
                                dresp = http.get(
                                    f"https://www.artstation.com/projects/{hash_id}.json",
                                    headers=headers,
                                )
                                if dresp.status_code in (401, 403, 429):
                                    consecutive_detail_403 += 1
                                    if consecutive_detail_403 >= 5:
                                        detail_blocked = True
                                    continue
                                if dresp.status_code == 200:
                                    consecutive_detail_403 = 0
                                    parsed = dresp.json()
                                    if isinstance(parsed, dict):
                                        detail = parsed
                            except (httpx.HTTPError, ValueError):
                                detail_blocked = True

                        user = (detail or {}).get("user") or project.get("user") or {}
                        username = str(user.get("username") or "").strip()
                        full_name = str(user.get("full_name") or username or "").strip()
                        profile_url = str(user.get("permalink") or (f"https://www.artstation.com/{username}" if username else "")).strip()
                        author = {
                            "name": full_name,
                            "handle": username,
                            "profile_url": profile_url if profile_url.startswith(("http://", "https://")) else "",
                            "verified_from_source": bool(full_name or username),
                        }
                        project_tags = [str(t) for t in ((detail or {}).get("tags") or []) if isinstance(t, str)]
                        categories = [
                            str(c.get("name"))
                            for c in ((detail or {}).get("categories") or [])
                            if isinstance(c, dict) and c.get("name")
                        ]
                        description = str((detail or {}).get("description") or "")
                        likes_count = int((detail or {}).get("likes_count") or project.get("likes_count") or 0)

                        picked_url = ""
                        assets = (detail or {}).get("assets", []) if isinstance(detail, dict) else []
                        for asset in assets:
                            if not isinstance(asset, dict) or not asset.get("has_image") or asset.get("has_embedded_player"):
                                continue
                            w = int(asset.get("width") or 0)
                            h = int(asset.get("height") or 0)
                            if w and h and min(w, h) < 600:
                                continue
                            candidate_url = str(asset.get("image_url") or "").strip()
                            if candidate_url.startswith(("http://", "https://")):
                                picked_url = candidate_url
                                break
                        if not picked_url:
                            cover = str(project.get("cover_url") or "").strip()
                            if cover.startswith(("http://", "https://")):
                                picked_url = cover
                        if not picked_url:
                            continue
                        cid = _candidate_fingerprint("artstation", source_url, picked_url)
                        if cid in known_ids or (source_url, picked_url) in known_urls:
                            continue
                        known_ids.add(cid)
                        known_urls.add((source_url, picked_url))
                        entry = _make_entry(
                            "artstation",
                            source_url,
                            picked_url,
                            title,
                            author,
                            discovery_mode="search",
                            query_id=seed["id"] if seed else None,
                            query_text=subterm,
                        )
                        entries.append(entry)
                        meta_by_id[cid] = {
                            "tags": project_tags + categories,
                            "description": description,
                            "likes_count": likes_count,
                            "seed_target_folders": list(seed.get("target_folders", [])) if seed else [],
                            "seed_id": seed["id"] if seed else None,
                        }
        if len(entries) < needed:
            rss_entries, rss_meta = _discover_artstation_rss(
                http,
                headers,
                [term for _, term in queries],
                needed - len(entries),
                known_ids,
                known_urls,
            )
            entries.extend(rss_entries)
            meta_by_id.update(rss_meta)
        status_info["found"] = len(entries)
        if not entries and status_info["status"] == "ok":
            status_info["note"] = "本次搜索的 ArtStation 候选图均已收录或无新匹配"
    except ComplianceError as exc:
        status_info.update(status="halted", note=f"ArtStation 触发风控或验证（{exc}），已立即暂停")
    except (httpx.HTTPError, ValueError) as exc:
        status_info.update(status="skipped", note=f"ArtStation 网络读取失败（{type(exc).__name__}），已跳过")
    finally:
        if own_client:
            http.close()
    return entries, status_info, meta_by_id


def _discover_artstation_rss(
    http: httpx.Client,
    headers: dict[str, str],
    terms: list[str],
    needed: int,
    known_ids: set[str],
    known_urls: set[tuple[str, str]],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    entries: list[dict[str, Any]] = []
    meta_by_id: dict[str, dict[str, Any]] = {}
    if needed <= 0:
        return entries, meta_by_id
    try:
        resp = http.get("https://www.artstation.com/artwork.rss", headers=headers)
        if resp.status_code != 200:
            return entries, meta_by_id
        root = ET.fromstring(resp.text)
    except (httpx.HTTPError, ET.ParseError, ValueError):
        return entries, meta_by_id

    query_tokens = {
        tok.casefold()
        for t in terms
        for sub in _split_seed_terms(t)
        for tok in re.findall(r"[A-Za-z0-9]{2,}|[\u4e00-\u9fff]{2,}", sub)
    }
    parsed_items: list[tuple[int, dict[str, Any], dict[str, Any], str]] = []
    for item in root.findall("./channel/item"):
        raw_title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        desc = (item.findtext("description") or "").strip()
        content = ""
        for child in item:
            if child.tag.endswith("encoded"):
                content = child.text or ""
                break
        if not link.startswith(("http://", "https://")):
            continue
        imgs = re.findall(r'https://cdn[ab]\.artstation\.com/p/assets/images/images/[^"<\s]+/large/[^"<\s]+', content)
        if not imgs:
            continue
        img_url = imgs[0]
        if " by " in raw_title:
            title_part, author_name = [p.strip() for p in raw_title.rsplit(" by ", 1)]
        else:
            title_part, author_name = raw_title or "ArtStation 作品", ""
        profiles = re.findall(r'href="(https://www\.artstation\.com/(?!artwork/)[^"/]+)"', content)
        profile_url = profiles[0] if profiles else ""
        handle = profile_url.rsplit("/", 1)[-1] if profile_url else ""
        cid = _candidate_fingerprint("artstation", link, img_url)
        if cid in known_ids or (link, img_url) in known_urls:
            continue
        haystack = f"{title_part} {author_name} {desc}".casefold()
        match_score = sum(1 for tok in query_tokens if tok in haystack)
        entry = _make_entry(
            "artstation",
            link,
            img_url,
            title_part,
            {
                "name": author_name,
                "handle": handle,
                "profile_url": profile_url,
                "verified_from_source": bool(author_name or handle),
            },
            discovery_mode="search",
            query_text=terms[0] if terms else "trending",
        )
        meta = {"tags": [], "description": desc[:400], "likes_count": 50, "seed_target_folders": [], "seed_id": None}
        parsed_items.append((match_score, entry, meta, cid))

    parsed_items.sort(key=lambda row: -row[0])
    for _, entry, meta, cid in parsed_items[:needed]:
        known_ids.add(cid)
        known_urls.add((entry["source_url"], entry["image_url"]))
        entries.append(entry)
        meta_by_id[cid] = meta
    return entries, meta_by_id


def _discover_x_twitter(
    queries: list[tuple[dict[str, Any] | None, str]],
    needed: int,
    known_ids: set[str],
    known_urls: set[tuple[str, str]],
    breaker: PlatformCircuitBreaker,
    client: httpx.Client | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, dict[str, Any]]]:
    entries: list[dict[str, Any]] = []
    meta_by_id: dict[str, dict[str, Any]] = {}
    status_info: dict[str, Any] = {"platform": "x_twitter", "label": "X / Twitter", "status": "ok", "found": 0, "note": ""}
    headers = {"User-Agent": "VisualReferenceHub/1.0", "Accept": "application/json"}
    own_client = client is None
    http = client or httpx.Client(timeout=12.0, trust_env=False, follow_redirects=False, headers=headers)
    try:
        for seed, term in queries:
            if len(entries) >= needed:
                break
            q = term.strip()
            if q.startswith("@"):
                q = f"from:{q[1:]} filter:images"
            elif "filter:images" not in q.lower():
                q = q + " filter:images"
            endpoint = "https://api.fxtwitter.com/2/search?" + urlencode({"q": q, "feed": "media", "count": min(40, max(10, needed * 3))})
            resp = http.get(endpoint, headers=headers)
            if resp.status_code in (401, 403, 429):
                breaker.observe("x_twitter", resp.status_code, resp.text[:256])
            if resp.status_code >= 500 or resp.status_code != 200:
                status_info.update(status="skipped", note=f"X 公开搜索接口暂不可用（HTTP {resp.status_code}），已跳过并继续其他平台")
                break
            payload = resp.json()
            posts = payload.get("results", []) if isinstance(payload, dict) else []
            for post in posts:
                if len(entries) >= needed:
                    break
                if not isinstance(post, dict):
                    continue
                tweet_url = str(post.get("url") or "").strip()
                author_obj = post.get("author") if isinstance(post.get("author"), dict) else {}
                screen_name = str(author_obj.get("screen_name") or "").strip()
                author_name = str(author_obj.get("name") or screen_name or "").strip()
                media = post.get("media") if isinstance(post.get("media"), dict) else {}
                photos = media.get("photos") if isinstance(media.get("photos"), list) else []
                for photo in photos[:2]:
                    if not isinstance(photo, dict):
                        continue
                    raw_img = str(photo.get("url") or "").strip()
                    if not raw_img.startswith(("http://", "https://")):
                        continue
                    parsed = urlsplit(raw_img)
                    if parsed.hostname == "pbs.twimg.com":
                        base = raw_img.split("?", 1)[0]
                        image_url = base + "?format=jpg&name=orig" if "." not in base.rsplit("/", 1)[-1] else base + "?name=orig"
                    else:
                        image_url = raw_img
                    cid = _candidate_fingerprint("x_twitter", tweet_url, image_url)
                    if cid in known_ids or (tweet_url, image_url) in known_urls:
                        continue
                    known_ids.add(cid)
                    known_urls.add((tweet_url, image_url))
                    author = {
                        "name": author_name,
                        "handle": screen_name,
                        "profile_url": f"https://x.com/{screen_name}" if screen_name else "",
                        "verified_from_source": bool(author_name or screen_name),
                    }
                    title = str(post.get("text") or "X 插画参考").strip()[:120]
                    entries.append(
                        _make_entry(
                            "x_twitter",
                            tweet_url,
                            image_url,
                            title,
                            author,
                            discovery_mode="artist_watchlist" if seed and seed.get("type") in ("artist_watchlist", "official_account") else "search",
                            query_id=seed["id"] if seed else None,
                            query_text=term,
                            account_handle=screen_name or None,
                        )
                    )
                    meta_by_id[cid] = {
                        "tags": [],
                        "description": str(post.get("text") or ""),
                        "likes_count": int(post.get("likes") or 0),
                        "seed_target_folders": list(seed.get("target_folders", [])) if seed else [],
                        "seed_id": seed["id"] if seed else None,
                    }
                    if len(entries) >= needed:
                        break
        status_info["found"] = len(entries)
    except ComplianceError as exc:
        status_info.update(status="halted", note=f"X 触发限流或验证（{exc}），已暂停")
    except (httpx.HTTPError, ValueError) as exc:
        status_info.update(status="skipped", note=f"X 公开接口暂不可达（{type(exc).__name__}），已跳过")
    finally:
        if own_client:
            http.close()
    return entries, status_info, meta_by_id


def _discover_pixiv(
    queries: list[tuple[dict[str, Any] | None, str]],
    needed: int,
    known_ids: set[str],
    known_urls: set[tuple[str, str]],
    breaker: PlatformCircuitBreaker,
    client: httpx.Client | None = None,
    config=None,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, dict[str, Any]]]:
    entries: list[dict[str, Any]] = []
    meta_by_id: dict[str, dict[str, Any]] = {}
    config = config or SimpleNamespace(data_dir=data_directory())
    cookies_path = cookie_file(config, "pixiv")
    if cookies_path is None:
        return entries, _platform_status(
            "pixiv",
            status="skipped",
            found=0,
            auth_required=True,
            error_code="auth_required",
            action_hint="请在登录面板登录 Pixiv 或导入 Cookies 文件",
            note="Pixiv 需要登录，请在登录面板登录或导入有效的 Cookies 文件",
        ), meta_by_id
    jar = load_cookie_jar(cookies_path, "pixiv")
    headers = {"User-Agent": USER_AGENT, "Referer": "https://www.pixiv.net/", "Accept": "application/json"}
    own_client = client is None
    http = client or httpx.Client(timeout=15.0, trust_env=False, follow_redirects=False, cookies=jar, headers=headers)
    if client is not None:
        http.cookies.update(jar)
    try:
        for seed, term in queries:
            if len(entries) >= needed:
                break
            for page in range(1, 6):
                if len(entries) >= needed:
                    break
                breaker.assert_active("pixiv")
                resp = http.get(
                    f"https://www.pixiv.net/ajax/search/artworks/{quote(term, safe='')}",
                    params={"word": term, "order": "popular_d", "mode": "safe", "p": page, "s_mode": "s_tag", "type": "all", "lang": "zh"},
                    headers=headers,
                )
                if resp.is_redirect or resp.status_code in (401, 403):
                    return entries, _platform_status(
                        "pixiv",
                        status="warning" if entries else "skipped",
                        found=len(entries),
                        auth_required=True,
                        error_code="session_expired",
                        action_hint="Pixiv 登录态已失效，请在登录面板重新登录",
                        note=f"Pixiv 登录态已失效或受限（HTTP {resp.status_code}），已跳过",
                    ), meta_by_id
                if resp.status_code == 429:
                    return entries, _platform_status(
                        "pixiv",
                        status="warning" if entries else "skipped",
                        found=len(entries),
                        error_code="rate_limited",
                        action_hint="Pixiv 请求频繁，请稍后重试",
                        note="Pixiv 触发限流（HTTP 429），已保留已获取图片",
                    ), meta_by_id
                if resp.status_code >= 400:
                    return entries, _platform_status(
                        "pixiv",
                        status="warning" if entries else "skipped",
                        found=len(entries),
                        error_code="network_error",
                        action_hint="Pixiv 返回异常，请稍后重试",
                        note=f"Pixiv 请求返回 HTTP {resp.status_code}，已跳过",
                    ), meta_by_id
                payload = resp.json()
                illusts = (((payload.get("body") or {}).get("illustManga") or {}).get("data")) or []
                if payload.get("error"):
                    return entries, _platform_status(
                        "pixiv",
                        status="warning" if entries else "skipped",
                        found=len(entries),
                        auth_required=True,
                        error_code="session_expired",
                        action_hint="Pixiv 登录态已失效，请在登录面板重新登录",
                        note="Pixiv 登录态已失效，请重新登录",
                    ), meta_by_id
                if not illusts:
                    break
                for item in illusts:
                    if len(entries) >= needed:
                        break
                    if not isinstance(item, dict) or item.get("aiType") == 2 or item.get("xRestrict", 0) != 0:
                        continue
                    illust_id = str(item.get("id") or "").strip()
                    if not illust_id.isdigit():
                        continue
                    try:
                        pages_resp = http.get(f"https://www.pixiv.net/ajax/illust/{illust_id}/pages", params={"lang": "zh"}, headers=headers)
                        if pages_resp.status_code != 200:
                            continue
                        pages = pages_resp.json().get("body") or []
                    except (httpx.HTTPError, ValueError):
                        continue
                    if not pages or not isinstance(pages[0], dict):
                        continue
                    orig_url = str((pages[0].get("urls") or {}).get("original") or "").strip()
                    orig_parsed = urlsplit(orig_url)
                    orig_host = (orig_parsed.hostname or "").lower()
                    if (orig_parsed.scheme != "https" or orig_parsed.username or orig_parsed.password
                            or not (orig_host in {"i.pximg.net", "i-cf.pximg.net"} or orig_host.endswith(".pximg.net"))):
                        continue
                    source_url = f"https://www.pixiv.net/artworks/{illust_id}"
                    cid = _candidate_fingerprint("pixiv", source_url, orig_url)
                    if cid in known_ids or (source_url, orig_url) in known_urls:
                        continue
                    known_ids.add(cid)
                    known_urls.add((source_url, orig_url))
                    uid = str(item.get("userId") or "")
                    uname = str(item.get("userName") or "")
                    author = {
                        "name": uname,
                        "handle": uid,
                        "profile_url": f"https://www.pixiv.net/users/{uid}" if uid else "",
                        "verified_from_source": bool(uname or uid),
                    }
                    entries.append(
                        _make_entry(
                            "pixiv",
                            source_url,
                            orig_url,
                            str(item.get("title") or f"Pixiv {illust_id}"),
                            author,
                            discovery_mode="search",
                            query_id=seed["id"] if seed else None,
                            query_text=term,
                        )
                    )
                    meta_by_id[cid] = {
                        "tags": [str(t) for t in (item.get("tags") or []) if isinstance(t, str)],
                        "description": str(item.get("description") or ""),
                        "likes_count": int(item.get("bookmarkCount") or 0),
                        "seed_target_folders": list(seed.get("target_folders", [])) if seed else [],
                        "seed_id": seed["id"] if seed else None,
                    }
        return entries, _platform_status("pixiv", status="ok", found=len(entries)), meta_by_id
    except ComplianceError:
        return entries, _platform_status(
            "pixiv",
            status="halted",
            found=len(entries),
            error_code="rate_limited",
            action_hint="Pixiv 触发限流或安全验证，请稍后重试",
            note="Pixiv 触发限流或验证，已暂停",
        ), meta_by_id
    except (httpx.HTTPError, ValueError) as exc:
        return entries, _platform_status(
            "pixiv",
            status="warning" if entries else "skipped",
            found=len(entries),
            error_code="network_error",
            action_hint="Pixiv 网络请求失败，请检查网络后重试",
            note=f"Pixiv 请求失败（{type(exc).__name__}），已跳过",
        ), meta_by_id
    finally:
        if own_client:
            http.close()


def _discover_pinterest(queries, needed, known_ids, known_urls, client=None, config=None):
    """Use the installed Pinterest adapter, with an injectable search client for offline tests."""
    entries, metadata = [], {}
    info = _platform_status("pinterest")
    needed = max(1, min(100, needed))
    try:
        if client is None:
            from pinterest_dl import PinterestDL
            client = PinterestDL.with_api(timeout=12, verbose=False, max_retries=0)
        config = config or SimpleNamespace(data_dir=data_directory())
        path = cookie_file(config, 'pinterest')
        if path:
            jar = load_cookie_jar(path, 'pinterest')
            client.with_cookies([{'name': c.name, 'value': c.value, 'domain': c.domain, 'path': c.path,
                                  'secure': c.secure, 'expires': c.expires or -1} for c in jar])
        for seed, term in queries:
            if len(entries) >= needed:
                break
            # Overfetch within a bounded sample so duplicates do not consume the requested count.
            pins = client.search(term, num=min(200, needed + len(known_ids)), min_resolution=(600, 600),
                                 bookmarksCount=5, caption_from_title=True)
            for pin in pins:
                if len(entries) >= needed:
                    break
                item = pin if isinstance(pin, dict) else vars(pin)
                if item.get('video_stream') or item.get('media_stream'):
                    continue
                images = item.get('images') or {}
                image = str((images.get('orig') or {}).get('url') or item.get('src') or item.get('image_url') or '')
                img_parsed = urlsplit(image)
                host = (img_parsed.hostname or '').lower()
                if (img_parsed.scheme != 'https' or img_parsed.username is not None or img_parsed.password is not None
                        or img_parsed.port not in {None, 443}
                        or not (host == 'pinimg.com' or host.endswith('.pinimg.com'))):
                    continue
                source = str(item.get('origin') or item.get('pin_url') or '')
                if not source and str(item.get('id', '')).isdigit():
                    source = f"https://www.pinterest.com/pin/{item['id']}/"
                src_parsed = urlsplit(source)
                if (src_parsed.scheme != 'https' or src_parsed.username is not None or src_parsed.password is not None
                        or src_parsed.port not in {None, 443}
                        or (src_parsed.hostname or '').lower() not in {'pinterest.com', 'www.pinterest.com'}
                        or not re.fullmatch(r'/pin/\d+/?', src_parsed.path)):
                    continue
                cid = _candidate_fingerprint('pinterest', source, image)
                if cid in known_ids or (source, image) in known_urls:
                    continue
                known_ids.add(cid)
                known_urls.add((source, image))
                # Pinterest pinners/re-pinners are not necessarily the original creator.
                creator = item.get('creator') or {}
                verified = isinstance(creator, dict) and creator.get('verified_from_source') is True
                author = {k: str(creator.get(k) or '') if verified else '' for k in ('name', 'handle', 'profile_url')}
                author['verified_from_source'] = verified
                entries.append(_make_entry('pinterest', source, image, str(item.get('title') or item.get('alt') or 'Pinterest 灵感'),
                                           author, query_id=seed['id'] if seed else None, query_text=term))
                metadata[cid] = {'tags': [], 'description': str(item.get('alt') or ''),
                                 'seed_target_folders': list(seed.get('target_folders', [])) if seed else []}
    except ImportError:
        info.update(
            status='skipped',
            service_offline=True,
            error_code='service_offline',
            action_hint='Pinterest 采集组件未安装或不可用，请检查运行环境',
            note='Pinterest 采集组件不可用，已跳过',
        )
    except Exception:
        # Third-party client errors may contain credential headers; never return their text.
        info.update(
            status='warning' if entries else 'skipped',
            error_code='network_error',
            action_hint='Pinterest 暂时无法读取，可尝试检查网络或提供 Cookies 后重试',
            note='Pinterest 暂时无法读取，已保留取得的图片并继续其他平台',
        )
    info['found'] = len(entries)
    return entries, info, metadata


def _weibo_web_cards(markup):
    """Read public search cards for sessions scoped to weibo.com rather than weibo.cn."""
    class Card(HTMLParser):
        def __init__(self):
            super().__init__()
            self.images, self.text, self.user = [], [], {}
            self.in_text = self.in_name = False

        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            classes = attrs.get('class', '').split()
            if tag == 'p' and 'txt' in classes:
                self.in_text = True
            if tag == 'a' and 'name' in classes:
                self.in_name = True
                self.user['screen_name'] = attrs.get('nick-name') or ''
                profile = urlsplit('https:' + attrs.get('href', '') if attrs.get('href', '').startswith('//') else attrs.get('href', ''))
                uid = re.fullmatch(r'/(?:u/)?(\d+)/?', profile.path)
                if profile.hostname in {'weibo.com', 'www.weibo.com'} and uid:
                    self.user['id'] = uid[1]
            if tag == 'img':
                image = attrs.get('src', '')
                image = 'https:' + image if image.startswith('//') else image
                parsed = urlsplit(image)
                host = parsed.hostname or ''
                if (host == 'sinaimg.cn' or host.endswith('.sinaimg.cn')) and re.match(r'^/(?:large|orj360|mw690|bmiddle|thumb150)/', parsed.path):
                    image = re.sub(r'/(?:orj360|mw690|bmiddle|thumb150)/', '/large/', image, count=1)
                    self.images.append({'large': {'url': image}})

        def handle_endtag(self, tag):
            if tag == 'p':
                self.in_text = False
            if tag == 'a':
                self.in_name = False

        def handle_data(self, text):
            if self.in_text:
                self.text.append(text)
            if self.in_name and not self.user.get('screen_name'):
                self.user['screen_name'] = text.strip()

    matches = list(re.finditer(r'''<div\b(?=[^>]*\bclass=["'][^"']*\bcard-wrap\b)[^>]*>''', markup, re.I))
    result = []
    for index, match in enumerate(matches):
        mid = re.search(r'''\bmid=["'](\d+)["']''', match[0])
        if not mid:
            continue
        card = Card()
        card.feed(markup[match.end():matches[index + 1].start() if index + 1 < len(matches) else len(markup)])
        result.append({'mblog': {'id': mid[1], 'text': ''.join(card.text), 'user': card.user, 'pics': card.images}})
    return result


def _discover_weibo(queries, needed, known_ids, known_urls, breaker, client=None, config=None, cancel_event=None, deadline=None):
    """Search the official mobile web API with an explicitly saved, scoped session."""
    entries, metadata = [], {}
    info = _platform_status('weibo')
    config = config or SimpleNamespace(data_dir=data_directory())
    path = cookie_file(config, 'weibo')
    if path is None:
        return entries, _platform_status(
            'weibo',
            status='skipped',
            found=0,
            auth_required=True,
            error_code='auth_required',
            action_hint='请在登录面板用手机微博扫码登录',
            note='微博关键词和作者搜图需要登录，请在登录面板用手机微博扫码或导入有效的 Cookies 文件',
        ), metadata
    jar = load_cookie_jar(path, 'weibo')
    mobile_session = any(c.name == 'SUB' and c.domain.lstrip('.').endswith('weibo.cn') for c in jar)
    headers = {'User-Agent': USER_AGENT, 'Referer': 'https://weibo.com/', 'Accept': 'application/json'}
    owned = client is None
    http = client or httpx.Client(timeout=15, trust_env=False, follow_redirects=False, cookies=jar)
    if client is not None:
        http.cookies.update(jar)
    deadline = deadline if deadline is not None else time.monotonic() + 60
    try:
        for seed, term in queries:
            if len(entries) >= needed:
                break
            parsed = urlsplit(term)
            author = re.fullmatch(r'/(?:u/)?(\d+)/?', parsed.path) if parsed.hostname in {'weibo.com', 'www.weibo.com', 'm.weibo.cn'} else None
            for page in range(1, 11):
                if len(entries) >= needed or time.monotonic() >= deadline:
                    break
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError('采集已取消')
                breaker.assert_active('weibo')
                if mobile_session:
                    endpoint = 'https://m.weibo.cn/api/container/getIndex'
                    params = {'containerid': '107603' + author[1], 'page': page} if author else {
                        'containerid': '100103type=1&q=' + term, 'page_type': 'searchall', 'page': page}
                else:
                    endpoint = 'https://weibo.com/ajax/statuses/mymblog' if author else 'https://s.weibo.com/weibo'
                    params = {'uid': author[1], 'page': page, 'feature': '0'} if author else {'q': term, 'page': page}
                response = http.get(endpoint, params=params, headers=headers,
                                    timeout=max(.01, min(15, deadline - time.monotonic())))
                if response.is_redirect or response.status_code in (401, 403):
                    return entries, _platform_status(
                        'weibo',
                        status='warning' if entries else 'skipped',
                        found=len(entries),
                        auth_required=True,
                        error_code='session_expired',
                        action_hint='微博登录态已失效，请在登录面板重新扫码',
                        note='微博登录态已失效或访问受限，请重新登录',
                    ), metadata
                breaker.observe('weibo', response.status_code, response.text[:4096] if not mobile_session and not author else '')
                response.raise_for_status()
                payload = response.json() if mobile_session or author else {'ok': 1, 'data': {'cards': _weibo_web_cards(response.text)}}
                if payload.get('ok') != 1:
                    if '登录' in str(payload.get('msg') or '') or 'login' in str(payload.get('msg') or '').lower():
                        info.update(
                            status='warning' if entries else 'skipped',
                            auth_required=True,
                            error_code='session_expired',
                            action_hint='微博登录态已失效，请在登录面板重新扫码',
                            note='微博登录态已失效，请重新登录',
                        )
                    break
                if not mobile_session and author:
                    cards = [{'mblog': post} for post in (payload.get('data') or {}).get('list') or []]
                else:
                    cards = (payload.get('data') or {}).get('cards') or []
                if not cards:
                    break
                def posts(cards):
                    for card in cards:
                        if isinstance(card, dict):
                            if isinstance(card.get('mblog'), dict):
                                yield card['mblog']
                            yield from posts(card.get('card_group') or [])
                for post in posts(cards):
                    user = post.get('user') or {}
                    uid = str(user.get('id') or '')
                    pid = str(post.get('bid') or post.get('id') or '')
                    if not re.fullmatch(r'[A-Za-z0-9]+', pid):
                        continue
                    source = f'https://weibo.com/{uid}/{pid}' if uid.isdigit() else f'https://m.weibo.cn/detail/{pid}'
                    title = re.sub(r'<[^>]*>', '', str(post.get('text') or '微博插画'))[:300]
                    pics = post.get('pics') or [{'large': pic.get('largest') or pic.get('large') or {}}
                                               for pic in (post.get('pic_infos') or {}).values() if isinstance(pic, dict)]
                    for pic in pics:
                        image = str((pic.get('large') or {}).get('url') or '') if isinstance(pic, dict) else ''
                        host = urlsplit(image).hostname or ''
                        if urlsplit(image).scheme != 'https' or not (host == 'sinaimg.cn' or host.endswith('.sinaimg.cn')):
                            continue
                        cid = _candidate_fingerprint('weibo', source, image)
                        if cid in known_ids or (source, image) in known_urls:
                            continue
                        known_ids.add(cid)
                        known_urls.add((source, image))
                        entries.append(_make_entry('weibo', source, image, title,
                            {'name': str(user.get('screen_name') or ''), 'handle': uid,
                             'profile_url': f'https://weibo.com/u/{uid}' if uid.isdigit() else '',
                             'verified_from_source': bool(user.get('screen_name'))},
                            query_id=seed['id'] if seed else None, query_text=term))
                        metadata[cid] = {'tags': [], 'description': title, 'likes_count': post.get('attitudes_count') or 0,
                                         'seed_target_folders': list(seed.get('target_folders', [])) if seed else []}
                        if len(entries) >= needed:
                            break
                    if len(entries) >= needed:
                        break
    except ComplianceError:
        info.update(
            status='halted',
            error_code='rate_limited',
            action_hint='微博触发限流或安全验证，请稍后重试',
            note='微博触发限流或验证，已暂停',
        )
    except (httpx.HTTPError, ValueError, TypeError):
        info.update(
            status='warning' if entries else 'skipped',
            error_code='network_error',
            action_hint='微博请求异常，请检查网络或登录状态后重试',
            note='微博读取失败，已保留取得的图片并继续其他平台',
        )
    except InterruptedError:
        info.update(
            status='warning' if entries else 'skipped',
            error_code='network_error',
            action_hint='微博采集已取消',
            note='微博采集已取消，已保留取得的图片',
        )
    finally:
        if owned:
            http.close()
    info['found'] = len(entries)
    return entries, info, metadata


def _discover_xiaohongshu(
    queries: list[tuple[dict[str, Any] | None, str]],
    needed: int,
    known_ids: set[str],
    known_urls: set[tuple[str, str]],
    client: httpx.Client | None = None,
    cancel_event=None,
    deadline=None,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, dict[str, Any]]]:
    entries: list[dict[str, Any]] = []
    meta_by_id: dict[str, dict[str, Any]] = {}
    try:
        origin = validate_xhs_origin()
    except ValueError:
        return entries, _platform_status(
            "xiaohongshu",
            status="skipped",
            found=0,
            service_offline=True,
            error_code="service_offline",
            action_hint="请将小红书采集服务地址配置为本机 18060 地址",
            note="小红书本地采集服务地址无效，已跳过",
        ), meta_by_id

    token = os.environ.get("REFERENCE_HUB_XHS_TOKEN", "").strip()
    headers = {"Authorization": "Bearer " + token} if token else {}
    own_client = client is None
    http = client or httpx.Client(timeout=4.0, trust_env=False, follow_redirects=False)
    try:
        for seed, term in queries:
            if (cancel_event is not None and cancel_event.is_set()) or (deadline is not None and time.monotonic() >= deadline):
                break
            if len(entries) >= needed:
                break
            with http.stream("POST", f"{origin}/api/v1/feeds/search", json={"keyword": term}, headers=headers) as resp:
                if resp.status_code in (401, 403):
                    return entries, _platform_status(
                        "xiaohongshu",
                        status="warning" if entries else "skipped",
                        found=len(entries),
                        auth_required=True,
                        error_code="auth_required",
                        action_hint="请在小红书采集服务(18060)检查登录状态或服务令牌",
                        note=f"小红书本地服务拒绝访问（HTTP {resp.status_code}），已跳过",
                    ), meta_by_id
                if resp.status_code >= 400:
                    return entries, _platform_status(
                        "xiaohongshu",
                        status="warning" if entries else "skipped",
                        found=len(entries),
                        service_offline=resp.status_code >= 500,
                        error_code="service_offline" if resp.status_code >= 500 else "network_error",
                        action_hint="请检查小红书采集服务 (18060) 是否正常运行",
                        note=f"小红书本地服务返回 HTTP {resp.status_code}，已跳过",
                    ), meta_by_id
                raw = bytearray()
                for chunk in resp.iter_bytes(65536):
                    if len(raw) + len(chunk) > _MAX_XHS_SEARCH_BYTES:
                        raise ValueError("response too large")
                    raw.extend(chunk)
            payload = json.loads(raw)
            if not isinstance(payload, dict) or payload.get("success") is not True:
                return entries, _platform_status(
                    "xiaohongshu",
                    status="warning" if entries else "skipped",
                    found=len(entries),
                    auth_required=True,
                    error_code="auth_required",
                    action_hint="请在小红书采集服务 (18060) 窗口扫码登录",
                    note="小红书本地服务未登录，已跳过",
                ), meta_by_id
            feeds = ((payload.get("data") or {}).get("feeds")) or []
            for feed in feeds:
                if (cancel_event is not None and cancel_event.is_set()) or (deadline is not None and time.monotonic() >= deadline):
                    break
                if len(entries) >= needed:
                    break
                if not isinstance(feed, dict):
                    continue
                note_id = str(feed.get("id") or "")
                xsec = str(feed.get("xsecToken") or "")
                card = feed.get("noteCard") if isinstance(feed.get("noteCard"), dict) else {}
                if card.get("type") == "video":
                    continue
                cover = (card.get("cover") or {}).get("urlDefault") or (card.get("cover") or {}).get("url") or ""
                cover_parsed = urlsplit(cover)
                cover_host = (cover_parsed.hostname or "").lower()
                if (not _XHS_NOTE_ID_RE.fullmatch(note_id) or cover_parsed.scheme not in ("http", "https")
                        or cover_parsed.username or cover_parsed.password
                        or cover_parsed.port not in {None, 80, 443}
                        or not (cover_host == "xhscdn.com" or cover_host.endswith(".xhscdn.com")
                                or cover_host == "xiaohongshu.com" or cover_host.endswith(".xiaohongshu.com"))):
                    continue
                source_url = f"https://www.xiaohongshu.com/explore/{note_id}" + (f"?xsec_token={quote(xsec, safe='')}" if xsec else "")
                cid = _candidate_fingerprint("xiaohongshu", source_url, cover)
                if cid in known_ids or (source_url, cover) in known_urls:
                    continue
                known_ids.add(cid)
                known_urls.add((source_url, cover))
                user = card.get("user") if isinstance(card.get("user"), dict) else {}
                uname = str(user.get("nickname") or "")
                uid = str(user.get("userId") or "")
                entries.append(
                    _make_entry(
                        "xiaohongshu",
                        source_url,
                        cover,
                        str(card.get("displayTitle") or "小红书灵感"),
                        {"name": uname, "handle": uid, "profile_url": f"https://www.xiaohongshu.com/user/profile/{uid}" if uid else "", "verified_from_source": bool(uname or uid)},
                        discovery_mode="search",
                        query_id=seed["id"] if seed else None,
                        query_text=term,
                    )
                )
                meta_by_id[cid] = {
                    "tags": [],
                    "description": str(card.get("displayTitle") or ""),
                    "likes_count": 0,
                    "seed_target_folders": list(seed.get("target_folders", [])) if seed else [],
                    "seed_id": seed["id"] if seed else None,
                }
        return entries, _platform_status("xiaohongshu", status="ok", found=len(entries)), meta_by_id
    except (httpx.HTTPError, ValueError, TypeError, OSError):
        return entries, _platform_status(
            "xiaohongshu",
            status="warning" if entries else "skipped",
            found=len(entries),
            service_offline=True,
            error_code="service_offline",
            action_hint="请先启动小红书采集服务 (18060)",
            note="小红书本地采集服务(18060)未启动，已跳过（不影响 ArtStation 自动收图）",
        ), meta_by_id
    finally:
        if own_client:
            http.close()


def discover_from_sources(
    config,
    *,
    platforms: list[str] | None = None,
    query: str = "",
    limit: int = 10,
    candidate_budget: int | None = None,
    strategy: str = "balanced",
    known_candidate_ids: set[str] | None = None,
    known_url_pairs: set[tuple[str, str]] | None = None,
    clients: dict[str, httpx.Client] | None = None,
    cancel_event=None,
    deadline=None,
    progress_callback=None,
) -> dict[str, Any]:
    """Discover candidates fairly, while keeping the candidate budget explicit."""
    class _CountKnown(set):
        def __init__(self, values):
            super().__init__(values)
            self.hits = 0
        def __contains__(self, value):
            found = super().__contains__(value)
            self.hits += int(found)
            return found
    known_ids = _CountKnown(known_candidate_ids or ())
    known_urls = _CountKnown(known_url_pairs or ())
    selected = list(dict.fromkeys(p for p in (platforms or list(SUPPORTED_PLATFORMS)) if p in SUPPORTED_PLATFORMS))
    if not selected:
        selected = ["artstation"]

    breaker = PlatformCircuitBreaker()
    overrides = EvolutionEngine(config).status().get("overrides", {})
    cursor = _load_cursor(config.data_dir)
    clients = clients or {}

    all_entries: list[dict[str, Any]] = []
    inbox_entries: list[dict[str, Any]] = []
    meta_by_id: dict[str, dict[str, Any]] = {}
    platform_statuses: list[dict[str, Any]] = [{
        "platform": p, "label": PLATFORM_LABELS_ZH.get(p, p), "attempted": False,
        "status": "not_reached", "found": 0, "downloaded": 0, "imported": 0,
        "reason_code": "not_reached", "note": "尚未尝试该来源", "attempt_state": "not_reached", "quota": 0,
    } for p in selected]

    # 1. Also consume optional manual browser export inbox/session.json if present.
    inbox_path = config.data_dir / "inbox" / "session.json"
    inbox_consumed = False
    if inbox_path.is_file():
        try:
            export = load_capture(inbox_path)
            inbox_items = export.get("items", [])
            added_inbox = 0
            for item in inbox_items:
                p = item.get("platform", "manual")
                cid = _candidate_fingerprint(p, item.get("source_url", ""), item.get("image_url", ""))
                if cid in known_ids:
                    continue
                known_ids.add(cid)
                all_entries.append(item)
                inbox_entries.append(item)
                added_inbox += 1
            inbox_consumed = True
            if added_inbox:
                platform_statuses.append({"platform": "inbox", "label": "浏览器采集收件箱", "status": "ok", "found": added_inbox, "note": "已读取 inbox/session.json"})
        except (OSError, ValueError, ComplianceError) as exc:
            platform_statuses.append({"platform": "inbox", "label": "浏览器采集收件箱", "status": "warning", "found": 0, "note": f"inbox/session.json 读取失败（{type(exc).__name__}）"})

    custom_query = (query or "").strip()
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("Candidate limit must be 1..100")
    budget = limit if candidate_budget is None else candidate_budget
    if isinstance(budget, bool) or not isinstance(budget, int) or not limit <= budget <= 100:
        raise ValueError("Candidate budget must be between limit and 100")
    if strategy not in {"balanced", "priority_fill"}:
        raise ValueError("Unknown discovery strategy")
    available = max(0, budget - len(inbox_entries))
    max_per_author = 3
    per_term_cap = max(1, int(budget * 0.20)) if not custom_query else budget
    query_plan = {}
    query_pos = {}
    author_counts = {p: {} for p in selected}
    term_counts = {p: {} for p in selected}
    diversity_stats = {"per_term_cap": per_term_cap, "max_per_author": max_per_author,
                       "term_capped": 0, "author_capped": 0, "by_platform": {p: {"term_capped": 0, "author_capped": 0} for p in selected}}
    for platform in selected:
        if custom_query:
            query_plan[platform] = [(None, custom_query)]
        else:
            seeds = _select_seeds(config, platform, cursor, overrides)
            query_plan[platform] = [(s, s["term"]) for s in seeds]
        query_pos[platform] = 0

    def _discover_raw(platform, queries, needed):
        if platform == "artstation":
            return _discover_artstation(queries, needed, known_ids, known_urls, breaker, client=clients.get("artstation"))
        if platform == "x_twitter":
            return _discover_x_twitter(queries, needed, known_ids, known_urls, breaker, client=clients.get("x_twitter"))
        if platform == "pixiv":
            return _discover_pixiv(queries, needed, known_ids, known_urls, breaker, client=clients.get("pixiv"), config=config)
        if platform == "xiaohongshu":
            return _discover_xiaohongshu(queries, needed, known_ids, known_urls, client=clients.get("xiaohongshu"), cancel_event=cancel_event, deadline=deadline)
        if platform == "weibo":
            return _discover_weibo(queries, needed, known_ids, known_urls, breaker, client=clients.get("weibo"), config=config, cancel_event=cancel_event, deadline=deadline)
        return _discover_pinterest(queries, needed, known_ids, known_urls, client=clients.get("pinterest"), config=config)

    def discover(platform, needed):
        if custom_query:
            return _discover_raw(platform, query_plan[platform], needed)
        pool = query_plan[platform]
        if not pool or needed <= 0:
            return [], _platform_status(platform, status="empty", found=0, note=f"{PLATFORM_LABELS_ZH.get(platform, platform)} 无可用种子词"), {}
        collected, collected_meta = [], {}
        last_info = None
        any_ok = False
        cap_for_term = per_term_cap if len(pool) > 1 else budget
        while len(collected) < needed and query_pos[platform] < len(pool):
            if cancel_event is not None and cancel_event.is_set():
                break
            if deadline is not None and time.monotonic() >= deadline:
                break
            seed, term = pool[query_pos[platform]]
            query_pos[platform] += 1
            used_term = term_counts[platform].get(term, 0)
            term_room = cap_for_term - used_term
            if term_room <= 0:
                continue
            want = min(needed - len(collected), term_room)
            fetch_limit = min(budget, max(want * 3, want + max_per_author))
            found, info, meta = _discover_raw(platform, [(seed, term)], fetch_limit)
            last_info = info
            if info.get("status") in {"ok", "empty"}:
                any_ok = True
            if info.get("status") in {"skipped", "halted"} and not found:
                if not collected:
                    return [], info, {}
                break
            for entry in found:
                if len(collected) >= needed:
                    break
                if term_counts[platform].get(term, 0) >= cap_for_term:
                    diversity_stats["term_capped"] += 1
                    diversity_stats["by_platform"][platform]["term_capped"] += 1
                    continue
                author_key = str(entry.get("author") or "").strip().lower()
                if author_key and author_key not in {"unknown", "未知", "anonymous"}:
                    if author_counts[platform].get(author_key, 0) >= max_per_author:
                        diversity_stats["author_capped"] += 1
                        diversity_stats["by_platform"][platform]["author_capped"] += 1
                        continue
                    author_counts[platform][author_key] = author_counts[platform].get(author_key, 0) + 1
                term_counts[platform][term] = term_counts[platform].get(term, 0) + 1
                collected.append(entry)
                cid = entry.get("candidate_id") or _candidate_fingerprint(entry.get("platform", platform), entry.get("source_url", ""), entry.get("image_url", ""))
                if cid in meta:
                    collected_meta[cid] = meta[cid]
        if collected:
            final_info = dict(last_info or _platform_status(platform, status="ok"))
            final_info["status"] = "ok"
            final_info["found"] = len(collected)
            return collected, final_info, collected_meta
        if last_info is not None:
            if any_ok and last_info.get("status") not in {"skipped", "halted"}:
                last_info = dict(last_info, status="empty", found=0)
            return [], last_info, {}
        return [], _platform_status(platform, status="empty", found=0, note=f"{PLATFORM_LABELS_ZH.get(platform, platform)} 种子词已轮询完毕"), {}

    entries_by_platform = {p: [] for p in selected}
    infos_by_platform = {}
    quotas = {}
    if strategy == "balanced" and selected and available:
        base, extra = divmod(available, len(selected))
        rotation = cursor.get("platform_rotation", 0) % len(selected)
        rotated = selected[rotation:] + selected[:rotation]
        rotated_quotas = {p: base + (index < extra) for index, p in enumerate(rotated)}
        quotas = {p: rotated_quotas[p] for p in selected}
        cursor["platform_rotation"] = (rotation + 1) % len(selected)
    elif strategy == "priority_fill" and selected and available:
        quotas = {p: available if index == 0 else 0 for index, p in enumerate(selected)}

    for platform in selected:
        if cancel_event is not None and cancel_event.is_set():
            break
        if deadline is not None and time.monotonic() >= deadline:
            break
        quota = (max(0, available - (len(all_entries) - len(inbox_entries)))
                 if strategy == "priority_fill" else quotas.get(platform, 0))
        if strategy == 'priority_fill':
            quotas[platform] = quota
        if quota <= 0:
            continue
        index = selected.index(platform)
        if progress_callback:
            progress_callback(platform)
        try:
            found, info, meta = discover(platform, quota)
        except Exception as exc:
            found, meta = [], {}
            info = _platform_status(platform, status="skipped", error_code="network_error",
                                    note=f"{PLATFORM_LABELS_ZH.get(platform, platform)} 来源读取失败（{type(exc).__name__}）")
        entries_by_platform[platform].extend(found)
        infos_by_platform[platform] = info
        meta_by_id.update(meta)
        all_entries.extend(found)
        row = _platform_ledger(platform, info, attempted=True, found=len(found))
        platform_statuses[index] = row

    if cancel_event is not None and cancel_event.is_set():
        for platform in selected:
            row = platform_statuses[selected.index(platform)]
            if not row.get('attempted'):
                row.update(status='skipped', reason_code='cancelled', note='自动采集已取消', attempt_state='cancelled')
    elif deadline is not None and time.monotonic() >= deadline:
        for platform in selected:
            row = platform_statuses[selected.index(platform)]
            if not row.get('attempted'):
                row.update(status='not_reached', reason_code='deferred_budget', note='运行时限内未到达该平台', attempt_state='deferred_budget')

    # If a source supplied fewer candidates than its fair share, use that unused
    # capacity in one bounded fair backfill round across productive sources.
    used = len(all_entries) - len(inbox_entries)
    spare = max(0, available - used)
    productive = [p for p in selected if platform_statuses[selected.index(p)]["attempted"]
                  and platform_statuses[selected.index(p)]["status"] == "ok" and entries_by_platform[p]]
    for offset, platform in enumerate(productive):
        if spare <= 0:
            break
        if cancel_event is not None and cancel_event.is_set():
            break
        if deadline is not None and time.monotonic() >= deadline:
            break
        share = max(1, (spare + len(productive) - offset - 1) // max(1, len(productive) - offset))
        try:
            more, info, meta = discover(platform, share)
        except Exception:
            continue
        existing_ids = {entry.get("candidate_id") or _candidate_fingerprint(entry.get("platform", platform), entry.get("source_url", ""), entry.get("image_url", "")) for entry in all_entries}
        new_entries = [entry for entry in more if (entry.get("candidate_id") or _candidate_fingerprint(entry.get("platform", platform), entry.get("source_url", ""), entry.get("image_url", ""))) not in existing_ids]
        if new_entries:
            entries_by_platform[platform].extend(new_entries)
            all_entries.extend(new_entries)
            meta_by_id.update(meta)
            spare -= len(new_entries)
        infos_by_platform[platform] = info
        platform_statuses[selected.index(platform)] = _platform_ledger(platform, info, attempted=True, found=len(entries_by_platform[platform]))

    # Keep candidate order interleaved so later pipeline work also sees a fair mix.
    if strategy == "balanced":
        platform_entries = []
        rows = [entries_by_platform[p] for p in selected]
        for round_index in range(max((len(row) for row in rows), default=0)):
            platform_entries.extend(row[round_index] for row in rows if round_index < len(row))
        all_entries = inbox_entries + platform_entries
    all_entries = [entry for entry in all_entries if entry is not None][:budget]
    kept_by_platform = {platform: sum(entry.get('platform') == platform for entry in all_entries) for platform in selected}
    for row in platform_statuses[:len(selected)]:
        p = row['platform']
        row['quota'] = quotas.get(p, 0)
        row['found'] = kept_by_platform.get(p, 0)
        p_caps = diversity_stats["by_platform"].get(p, {})
        if not custom_query and (p_caps.get("term_capped") or p_caps.get("author_capped")) and len(all_entries) < available:
            cap_note = f"（已按单词≤20%与同作者≤{max_per_author}张过滤，缺额保留）"
            if cap_note not in str(row.get('note') or ''):
                row['note'] = (str(row.get('note') or '') + cap_note).strip()
        if row['attempted']:
            row['attempt_state'] = ('skipped_unavailable' if row['status'] == 'skipped' else
                                    'attempted_ok' if row['status'] == 'ok' and row['found'] else
                                    'attempted_empty' if row['status'] in {'ok', 'empty'} else 'attempted_failed')
        elif row['quota'] == 0:
            row['attempt_state'] = 'deferred_budget'

    _save_cursor(config.data_dir, cursor)
    return {
        "entries": all_entries,
        "meta_by_id": meta_by_id,
        "platform_statuses": platform_statuses,
        "inbox_consumed": inbox_consumed,
        "inbox_path": str(inbox_path),
        "candidate_budget": budget,
        "strategy": strategy,
        "allocation": quotas,
        "diversity_caps": diversity_stats,
        "deduped_known": known_ids.hits + known_urls.hits,
    }


def _platform_ledger(platform, info, *, attempted, found, downloaded=0, imported=0):
    info = info or {}
    error_code = str(info.get("error_code") or "")
    if not attempted:
        status = "not_reached"
        reason = "not_reached"
        note = str(info.get("note") or "尚未尝试该来源")
    elif info.get("auth_required") or error_code in {"auth_required", "session_expired"}:
        status, reason = "skipped", error_code or "auth_required"
        note = str(info.get("note") or info.get("action_hint") or "需要先完成平台登录")
    elif error_code == "rate_limited" or info.get("status") == "halted":
        status, reason = "rate_limited", error_code or "rate_limited"
        note = str(info.get("note") or info.get("action_hint") or "来源暂时受限")
    elif error_code in {"network_error", "service_offline"} or info.get("service_offline"):
        status, reason = "network_error", error_code or "service_offline"
        note = str(info.get("note") or info.get("action_hint") or "来源暂时无法访问")
    elif info.get("status") in {"skipped", "warning"} and not found:
        status, reason = "error", error_code or "source_error"
        note = str(info.get("note") or "来源未能返回候选")
    elif found:
        status, reason = "ok", "partial_source_error" if error_code else "found_candidates"
        note = str(info.get("note") or "已尝试并发现候选")
    else:
        status, reason = "empty", "no_matches"
        note = str(info.get("note") or "来源已尝试，本次没有新的候选")
    attempt_state = ("attempted_ok" if attempted and status == "ok" and found else
                     "attempted_empty" if attempted and status in {"ok", "empty"} else
                     "skipped_unavailable" if status == "skipped" else
                     "attempted_failed" if attempted else "not_reached")
    return {"platform": platform, "label": info.get("label") or PLATFORM_LABELS_ZH.get(platform, platform),
            "attempted": bool(attempted), "status": status, "found": int(found),
            "attempt_state": attempt_state, "quota": 0,
            "auth_required": bool(info.get("auth_required")),
            "downloaded": int(downloaded), "imported": int(imported),
            "reason_code": reason, "note": note[:300]}
