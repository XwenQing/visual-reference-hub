"""Bounded Pixiv web metadata collection; media uses the existing downloader."""
from __future__ import annotations

from http.cookiejar import LoadError, MozillaCookieJar
import json
import os
from pathlib import Path
import re
import stat
import time
from urllib.parse import quote, urlsplit

import httpx

from collectors import SeedCandidate, SourceError, USER_AGENT, _int, _seed_links, normalize_url

ORIGIN = 'https://www.pixiv.net'
MAX_REQUESTS = 40
MAX_BYTES = 2 * 1024 * 1024


class _Stopped(SourceError):
    """A source-wide failure: preserve prior candidates and stop network I/O."""


class _BudgetExceeded(_Stopped):
    """This bounded call ended; a batch adapter may resume its unread work."""


class _Unavailable(SourceError):
    """A single missing/private/unsupported work or author may be skipped."""


def _id(value) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return ''
    value = str(value)
    return value if re.fullmatch(r'[1-9][0-9]{0,29}', value) else ''


def _cookies(settings: dict) -> MozillaCookieJar:
    jar = MozillaCookieJar()
    if not settings.get('pixiv_cookies'):
        from types import SimpleNamespace
        from art_collector.platform_auth import data_directory, session_disabled
        config = SimpleNamespace(data_dir=Path(settings.get('art_collector_data_dir') or data_directory()))
        if session_disabled(config, 'pixiv'):
            return jar
    filename = settings.get('pixiv_cookies') or os.getenv('PIXIV_COOKIES', '')
    if filename:
        try:
            from art_collector.platform_auth import validate_regular_cookie_file
            resolved = validate_regular_cookie_file(filename, max_bytes=MAX_BYTES)
            supplied = MozillaCookieJar(str(resolved))
            supplied.load(ignore_discard=True, ignore_expires=True)
            for cookie in supplied:
                # Browser exports commonly encode a session cookie with 0.
                # CookieJar otherwise interprets that as an expiry in 1970.
                if cookie.expires == 0:
                    cookie.expires, cookie.discard = None, True
                if not cookie.is_expired() and cookie.domain.lstrip('.').lower() in {'pixiv.net', 'www.pixiv.net'}:
                    jar.set_cookie(cookie)
        except (OSError, LoadError, ValueError):
            raise SourceError('Pixiv 登录态文件无法读取，请选择有效的 Netscape cookies 文件。') from None
    return jar


class _Session:
    def __init__(self, client: httpx.Client, settings: dict):
        self.client, self.settings, self.requests = client, settings, 0

    def check(self):
        event = self.settings.get('cancel_event')
        if event is not None and event.is_set():
            raise InterruptedError('采集已取消')
        if time.monotonic() >= self.settings['deadline']:
            raise _BudgetExceeded('Pixiv 采集达到时间上限，请减少数量后重试。')

    def get(self, path: str, **params):
        self.check()
        if self.requests >= MAX_REQUESTS:
            raise _BudgetExceeded('Pixiv 采集达到请求数量上限，已保留取得的图片。')
        self.requests += 1
        try:
            remaining = self.settings['deadline'] - time.monotonic()
            with self.client.stream('GET', ORIGIN + path, params={'lang': 'zh', **params},
                                    timeout=min(self.settings['timeout'], max(0.01, remaining))) as response:
                status = response.status_code
                if response.is_redirect or status == 401:
                    raise _Stopped('Pixiv 需要登录，请提供有效的 Pixiv cookies 文件后重试。')
                if status == 403:
                    raise _Stopped('Pixiv 拒绝访问（HTTP 403），请检查网络或提供有效的 Pixiv cookies 文件。')
                if status == 429:
                    raise _Stopped('Pixiv 限制了请求频率，请稍后再试或减少数量。')
                if status == 404:
                    raise _Unavailable('Pixiv 指定作品或作者不存在、已删除或不可公开访问（HTTP 404）。')
                response.raise_for_status()
                if _int(response.headers.get('content-length')) > MAX_BYTES:
                    raise _Stopped('Pixiv 返回内容过大，本次读取已停止。')
                content = bytearray()
                for chunk in response.iter_bytes(chunk_size=65536):
                    self.check()
                    if len(content) + len(chunk) > MAX_BYTES:
                        raise _Stopped('Pixiv 返回内容过大，本次读取已停止。')
                    content.extend(chunk)
            payload = json.loads(content)
            if not isinstance(payload, dict) or not isinstance(payload.get('error'), bool) or 'body' not in payload:
                raise _Stopped('Pixiv 返回了非预期内容，可能需要登录或网页接口已变化。')
            if payload['error']:
                if path.startswith(('/ajax/illust/', '/ajax/user/')):
                    raise _Unavailable('Pixiv 指定内容无法读取，请确认作品或作者可访问；受限内容可能需要登录。')
                raise _Stopped('Pixiv 搜索无法读取，请检查登录状态或稍后再试。')
            return payload['body']
        except httpx.HTTPStatusError as exc:
            raise _Stopped(f'Pixiv 请求失败（HTTP {exc.response.status_code}），请稍后再试。') from None
        except httpx.TimeoutException:
            raise _Stopped('Pixiv 请求超时，请检查网络或代理后重试。') from None
        except httpx.RequestError:
            raise _Stopped('无法连接 Pixiv，请检查网络或代理。') from None
        except (ValueError, TypeError):
            raise _Stopped('Pixiv 返回了无法读取的内容，请检查登录状态或稍后再试。') from None


def _asset(value, work_id: str, page: int, original: bool) -> str:
    url = normalize_url(value)
    parsed = urlsplit(url)
    if (parsed.scheme != 'https' or parsed.hostname not in {'i.pximg.net', 'i-cf.pximg.net'}
            or parsed.port not in (None, 443)):
        return ''
    directory = '/img-original/img/' if original else r'(?:/c/[A-Za-z0-9_-]+)?/img-master/img/'
    suffix = '' if original else r'(?:_master[0-9]+)?'
    if not re.fullmatch(directory + r'[0-9]{4}/(?:[0-9]{2}/){5}' + re.escape(work_id)
                        + rf'_p{page}' + suffix + r'\.(?:jpg|jpeg|png|webp)', parsed.path, re.I):
        return ''
    return url


def check_pixiv_media_url(url: str, source_url: str, original_url: str) -> None:
    """Keep every media redirect on the original official work and image page."""
    from source_discovery import parse_source_link
    work = parse_source_link(source_url)
    filename = urlsplit(normalize_url(original_url)).path.rsplit('/', 1)[-1]
    page = re.fullmatch(r'([1-9][0-9]{0,29})_p([0-9]+)(?:_master[0-9]+)?\.(?:jpg|jpeg|png|webp)', filename, re.I)
    original = '/img-original/' in urlsplit(normalize_url(original_url)).path
    if (not work or work.source != 'pixiv' or work.kind != 'work' or not page
            or work.url.rsplit('/', 1)[-1] != page[1]
            or not _asset(original_url, page[1], int(page[2]), original)
            or not _asset(url, page[1], int(page[2]), original)):
        raise ValueError('Pixiv 图片地址超出原作品范围，已停止读取该图片。')


def _work(session: _Session, work_id: str, remaining: int | None, seed_url: str, owner: str = '') -> list[SeedCandidate]:
    detail = session.get(f'/ajax/illust/{work_id}')
    if not isinstance(detail, dict) or _id(detail.get('id') or detail.get('illustId')) != work_id:
        raise _Unavailable('Pixiv 作品详情与请求不匹配，已跳过。')
    author_id = _id(detail.get('userId'))
    if owner and author_id != owner:
        raise _Unavailable('Pixiv 作品不属于指定作者，已跳过。')
    if str(detail.get('illustType')) not in {'0', '1'} or detail.get('isMasked'):
        raise _Unavailable('Pixiv 作品为动图或受限内容，当前仅采集可访问的静态图片。')
    page_count = _int(detail.get('pageCount'))
    if page_count < 1:
        raise _Unavailable('Pixiv 作品未提供有效图片页，已跳过。')
    pages = session.get(f'/ajax/illust/{work_id}/pages') if page_count > 1 else [detail]
    if not isinstance(pages, list):
        raise _Stopped('Pixiv 多图响应格式已变化，本次读取已停止。')
    results = []
    for index, page in enumerate(pages[:page_count]):
        if remaining is not None and len(results) >= remaining:
            break
        session.check()
        if not isinstance(page, dict) or not isinstance(page.get('urls'), dict):
            continue
        image = _asset(page['urls'].get('original'), work_id, index, True)
        preview = not image
        if not image:
            image = _asset(page['urls'].get('regular'), work_id, index, False)
        if not image:
            continue
        title = str(detail.get('title') or detail.get('illustTitle') or f'Pixiv {work_id}')[:500]
        if preview:
            title += '（预览图）'
        results.append(SeedCandidate(
            'pixiv', title, image, f'{ORIGIN}/artworks/{work_id}', str(detail.get('userName') or '')[:300],
            _int(page.get('width')), _int(page.get('height')), seed_url,
            f'{ORIGIN}/users/{author_id}' if author_id else '', '', 0))
    if not results:
        raise _Unavailable('Pixiv 作品未提供可用的官方图片地址，已跳过。')
    return results


def search_pixiv(queries: list[str], limit: int, settings: dict) -> list[SeedCandidate]:
    """Read explicit works/authors or at most three keyword pages per term."""
    seeds = _seed_links('pixiv', settings)
    if not seeds and not queries:
        raise SourceError('请先填写设计需求、搜索词或 Pixiv 作品/作者链接。')
    warnings = settings.setdefault('warnings', [])
    results, seen = [], set()

    def warn(message):
        if message not in warnings:
            warnings.append(message)

    def add_work(session, work_id, seed_url='', owner=''):
        if work_id in seen or len(results) >= limit:
            return
        seen.add(work_id)
        try:
            results.extend(_work(session, work_id, limit - len(results), seed_url, owner))
        except _Unavailable as exc:
            warn(str(exc))

    try:
        with httpx.Client(headers={'User-Agent': USER_AGENT, 'Referer': ORIGIN + '/', 'Accept': 'application/json'},
                          cookies=_cookies(settings), follow_redirects=False) as client:
            session = _Session(client, settings)
            session.check()
            if seeds:
                for seed in seeds:
                    if len(results) >= limit:
                        break
                    if seed.kind == 'work':
                        add_work(session, seed.url.rsplit('/', 1)[-1], seed.url)
                        continue
                    try:
                        profile = session.get(f'/ajax/user/{seed.owner}/profile/all')
                    except _Unavailable as exc:
                        warn(str(exc))
                        continue
                    if not isinstance(profile, dict) or not any(key in profile for key in ('illusts', 'manga')):
                        raise _Stopped('Pixiv 作者作品列表格式已变化，本次读取已停止。')
                    ids = set()
                    section = seed.url.rsplit('/', 1)[-1]
                    kinds = ('illusts',) if section == 'illustrations' else ('manga',) if section == 'manga' else ('illusts', 'manga')
                    for kind in kinds:
                        works = profile.get(kind) or {}
                        if not isinstance(works, dict):
                            raise _Stopped('Pixiv 作者作品列表格式已变化，本次读取已停止。')
                        ids.update(work_id for key in works if (work_id := _id(key)))
                    for work_id in sorted(ids, key=int, reverse=True):
                        if len(results) >= limit:
                            break
                        add_work(session, work_id, seed.url, seed.owner)
            else:
                for query in queries[:3]:
                    for page in range(1, 4):
                        if len(results) >= limit:
                            break
                        body = session.get('/ajax/search/artworks/' + quote(query, safe=''), word=query,
                                           p=page, mode='safe', s_mode='s_tag', type='all', order='date_d')
                        listing = body.get('illustManga') if isinstance(body, dict) else None
                        if not isinstance(listing, dict) or not isinstance(listing.get('data'), list):
                            raise _Stopped('Pixiv 搜索响应格式已变化，本次读取已停止。')
                        records = listing['data']
                        for record in records[:60]:
                            if not isinstance(record, dict) or record.get('isAdContainer') or record.get('isMasked') or str(record.get('illustType')) == '2':
                                continue
                            work_id = _id(record.get('id') or record.get('illustId'))
                            if work_id:
                                add_work(session, work_id)
                            if len(results) >= limit:
                                break
                        if not records or ('total' in listing and page * 60 >= _int(listing['total'])):
                            break
                    if len(results) >= limit:
                        break
    except (_Stopped, _Unavailable) as exc:
        if not results:
            raise SourceError(str(exc)) from None
        warn(str(exc))
    if not results and warnings:
        raise SourceError(warnings[-1])
    return results
