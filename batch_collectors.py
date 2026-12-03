"""Private, bounded cross-batch continuation for the existing source adapters.

State is owned by one job, never part of a public response. Page sizes stay fixed
for that state so changing the requested batch remainder cannot skip a page.
Legacy calls without a continuation dictionary keep their original collectors.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import subprocess
from process_utils import quiet_subprocess
import sys
import time
from urllib.parse import urlencode
import uuid

import httpx

import collectors as c

MAX_REQUESTS = 40
MAX_JSON_BYTES = 2 * 1024 * 1024


class _BudgetStop(c.SourceError):
    pass


class _Call:
    def __init__(self, source, settings, state):
        self.source, self.settings, self.state = source, settings, state
        self.requests = 0

    def check(self):
        event = self.settings.get('cancel_event')
        if event is not None and event.is_set():
            raise InterruptedError('采集已取消')
        if time.monotonic() >= self.settings['deadline']:
            raise _BudgetStop(f'{c.SOURCE_NAMES[self.source]} 续搜达到时间上限，已停止该来源并保留取得的候选。')

    def before(self):
        self.check()
        if self.requests >= MAX_REQUESTS:
            raise _BudgetStop(f'{c.SOURCE_NAMES[self.source]} 续搜达到 40 次请求上限，已停止该来源并保留取得的候选。')
        self.requests += 1

    def warn(self, message):
        warnings = self.settings.setdefault('warnings', [])
        if message not in warnings:
            warnings.append(message)

    def add(self, items):
        pending = self.state.setdefault('_pending', [])
        seen = self.state.setdefault('_seen_images', set())
        for item in c.dedupe_candidates(items, sys.maxsize):
            key = c._image_key(item.image_url)
            if key not in seen:
                seen.add(key)
                pending.append(item)

    def get(self, client, url, **kwargs):
        """Same official endpoints, no redirects/retries, bounded response/time."""
        self.before()
        remaining = self.settings['deadline'] - time.monotonic()
        try:
            with client.stream('GET', url, timeout=min(self.settings['timeout'], max(.01, remaining)), **kwargs) as response:
                status = response.status_code
                if status >= 300:
                    if status in (401, 403):
                        raise c.SourceError(f'{c.SOURCE_NAMES[self.source]} 拒绝了公开访问（HTTP {status}），已停止该来源。')
                    if status == 429:
                        raise c.SourceError(f'{c.SOURCE_NAMES[self.source]} 限制了请求频率，已停止该来源。')
                    raise c.SourceError(f'{c.SOURCE_NAMES[self.source]} 请求失败（HTTP {status}），已停止该来源。')
                content = bytearray()
                for chunk in response.iter_bytes(chunk_size=65536):
                    self.check()
                    if len(content) + len(chunk) > MAX_JSON_BYTES:
                        raise c.SourceError(f'{c.SOURCE_NAMES[self.source]} 返回内容过大，已停止该来源。')
                    content.extend(chunk)
            return json.loads(content)
        except httpx.TimeoutException:
            raise c.SourceError(f'{c.SOURCE_NAMES[self.source]} 请求超时，已停止该来源。') from None
        except httpx.RequestError:
            raise c.SourceError(f'无法连接 {c.SOURCE_NAMES[self.source]}，已停止该来源。') from None
        except (ValueError, TypeError):
            raise c.SourceError(f'{c.SOURCE_NAMES[self.source]} 返回了非预期内容，已停止该来源。') from None


def _terms(state, queries, maximum=6):
    return state.setdefault('_terms', [{'query': term, 'page': 1, 'done': False} for term in queries[:maximum]])


def _active(state, terms):
    for term in terms:
        if not term['done'] or term.get('records'):
            return term
    state['_done'] = True
    return None


def _accept_records(call, term, records, key):
    seen = term.setdefault('seen_records', set())
    fresh = []
    for record in records:
        identity = key(record)
        if identity and identity not in seen:
            seen.add(identity)
            fresh.append(record)
    if records and not fresh:
        term['done'] = True
        call.warn(f'{c.SOURCE_NAMES[call.source]} 返回重复页，已结束此关键词的续搜。')
    return fresh


def _artstation(call, queries, client):
    terms = _terms(call.state, queries)
    term = _active(call.state, terms)
    if term is None:
        return
    records = term.setdefault('records', [])
    if not records:
        data = call.get(client, 'https://www.artstation.com/api/v2/search/projects.json',
                        params={'query': term['query'], 'page': term['page'], 'per_page': 30, 'sorting': 'relevance'})
        if not isinstance(data, dict) or not isinstance(data.get('data'), list):
            raise c.SourceError('ArtStation 搜索响应格式已变化，已停止该来源。')
        projects = data['data'][:30]
        fresh = _accept_records(call, term, projects, lambda p: str(p.get('hash_id') or '') if isinstance(p, dict) else '')
        records.extend(p for p in fresh if not p.get('is_adult_content') and not p.get('hide_as_adult')
                       and re.fullmatch(r'[A-Za-z0-9]+', str(p.get('hash_id', ''))))
        term['read'] = term.get('read', 0) + len(projects)
        term['page'] += 1
        if not projects or ('total_count' in data and term['read'] >= c._int(data['total_count'])):
            term['done'] = True
    if records:
        project = records.pop(0)
        try:
            detail = call.get(client, 'https://www.artstation.com/projects/' + project['hash_id'] + '.json')
            call.add(c.parse_artstation_project(project, detail if isinstance(detail, dict) else None))
        except _BudgetStop:
            records.insert(0, project)
            raise
        except c.SourceError as exc:
            call.state['blocked'] = True
            call.warn(str(exc) + ' 已取得作品仅保留搜索封面。')
            call.add(c.parse_artstation_project(project))
            for pending in records:
                call.add(c.parse_artstation_project(pending))
            records.clear()
    if all(term['done'] and not term.get('records') for term in terms):
        call.state['_done'] = True


def _behance_request(call, client, **kwargs):
    call.before()
    return c._behance_request_json(client, call.settings, 'https://www.behance.net/v3/graphql', method='POST', **kwargs)


def _behance_cover(call, project):
    covers = project.get('covers')
    cover = covers.get('size_404') if isinstance(covers, dict) else None
    url = c.normalize_url(cover.get('url')) if isinstance(cover, dict) else ''
    if url:
        call.add([c.Candidate('behance', str(project.get('name') or 'Behance 作品') + '（作品封面）',
                              url, project['url'], c._behance_author(project))])


def _behance(call, queries, client):
    terms = _terms(call.state, queries, 3)
    term = _active(call.state, terms)
    if term is None:
        return
    records = term.setdefault('records', [])
    if not records:
        cursor = term.get('cursor')
        payload = _behance_request(call, client,
            headers={'Referer': 'https://www.behance.net/search/projects?' + urlencode({'search': term['query']})},
            json={'query': c._BEHANCE_SEARCH_QUERY, 'variables': {'term': term['query'], 'first': 30, 'after': cursor}})
        projects = c._behance_projects(payload)
        records.extend(_accept_records(call, term, projects, lambda p: str(p['id'])))
        info = payload['data']['search'].get('pageInfo')
        if not isinstance(info, dict) or not isinstance(info.get('hasNextPage'), bool):
            raise c.SourceError('Behance 分页信息已变化，已停止该来源。')
        next_cursor = info.get('endCursor')
        cursors = term.setdefault('cursors', set())
        if not info['hasNextPage'] or not projects:
            term['done'] = True
        elif not isinstance(next_cursor, str) or not next_cursor or len(next_cursor) > 4096 or next_cursor == cursor or next_cursor in cursors:
            term['done'] = True
            call.warn('Behance 没有提供可前进的游标，已结束此关键词的续搜。')
        else:
            term['cursor'] = next_cursor
            cursors.add(next_cursor)
    if records:
        project = records.pop(0)
        key = str(project['id'])
        seen = call.state.setdefault('_seen_projects', set())
        if key not in seen:
            seen.add(key)
            detail_query = 'query ReferenceProject { project(id: ' + key + ') { id name url matureAccess owners { displayName username } allModules { __typename ... on ImageModule { id imageSizes { size_original { url width height } size_max_3840 { url width height } size_fs { url width height } } } } } }'
            try:
                detail = _behance_request(call, client, headers={'Referer': project['url']}, json={'query': detail_query})
                data = detail.get('data')
                full = data.get('project') if isinstance(data, dict) else None
                if not isinstance(full, dict) or str(full.get('id')) != key:
                    raise c.SourceError('Behance 作品详情暂不可用，已停止该来源。')
                full = {**project, **full, 'url': project['url']}
                if full.get('matureAccess') in (None, 'allowed'):
                    images = c._behance_project_images(full, 200)
                    if images:
                        call.add(images)
                    else:
                        _behance_cover(call, project)
            except _BudgetStop:
                seen.remove(key)
                records.insert(0, project)
                raise
            except c.SourceError as exc:
                call.state['blocked'] = True
                call.warn(str(exc) + ' 已取得作品仅保留搜索封面。')
                _behance_cover(call, project)
                for pending in records:
                    _behance_cover(call, pending)
                records.clear()
    if all(term['done'] and not term.get('records') for term in terms):
        call.state['_done'] = True


def _huaban(call, queries, client):
    terms = _terms(call.state, queries)
    term = _active(call.state, terms)
    if term is None:
        return
    port = call.settings.get('huaban_browser_port') or os.getenv('HUABAN_BROWSER_CDP_PORT', '')
    if port:
        from huaban_browser import HuabanBrowserBridge, user_error
        call.before()
        try:
            bridge = HuabanBrowserBridge(port=int(port), config_dir=call.settings.get('huaban_browser_config_dir') or os.getenv('HUABAN_BROWSER_CONFIG_DIR', ''))
            event = call.settings.get('cancel_event')
            pairs = bridge.search_with_queries([term['query']], limit=50, page=term['page'],
                deadline=min(call.settings['deadline'], time.monotonic() + 20), cancel=event.is_set if event is not None else None)
            body = next((body for query, body in pairs if query == term['query']), None)
            if not isinstance(body, dict):
                raise c.SourceError('花瓣搜索返回了非预期内容，已停止该来源。')
        except InterruptedError:
            raise
        except Exception as exc:
            raise c.SourceError(user_error(exc, '搜索')) from exc
    else:
        body = call.get(client, 'https://huaban.com/v3/search/file', params={
            'text': term['query'], 'sort': 'all', 'limit': 50, 'page': term['page'], 'position': 'search_pins',
            'fields': 'pins:PIN|total,facets,split_words,relations,rec_topic_material,topics'})
    data = body.get('data') if isinstance(body, dict) and isinstance(body.get('data'), dict) else body
    if not isinstance(data, dict) or not isinstance(data.get('pins'), list):
        raise c.SourceError('花瓣搜索响应格式已变化，已停止该来源。')
    raw = list(c._walk_pin_dicts(body))
    fresh = _accept_records(call, term, raw, lambda p: str(p.get('pin_id') or ''))
    call.add(c.parse_huaban({'pins': fresh}, term['query']))
    term['page'] += 1
    term['read'] = term.get('read', 0) + len(raw)
    data = body.get('data') if isinstance(body, dict) and isinstance(body.get('data'), dict) else body
    if not raw or (isinstance(data, dict) and 'total' in data and term['read'] >= c._int(data['total'])):
        term['done'] = True
    if all(term['done'] for term in terms):
        call.state['_done'] = True


def _huaban_boards(call, seeds):
    from huaban_browser import HuabanBrowserBridge, HuabanBrowserError, user_error
    states = call.state.setdefault('_boards', [{'seed': seed, 'cursor_state': {}} for seed in seeds])
    active = next((board for board in states if not board['cursor_state'].get('exhausted')), None)
    if active is None:
        call.state['_done'] = True
        return
    port = call.settings.get('huaban_browser_port') or os.getenv('HUABAN_BROWSER_CDP_PORT', '')
    if not port:
        raise c.SourceError('花瓣画板采集需要专用浏览器；请启动专用 Chrome 并登录花瓣。')
    call.before()
    try:
        bridge = HuabanBrowserBridge(port=int(port), config_dir=call.settings.get('huaban_browser_config_dir') or os.getenv('HUABAN_BROWSER_CONFIG_DIR', ''))
        event = call.settings.get('cancel_event')
        pages = bridge.iter_board_pages(active['seed'].url.rsplit('/', 1)[-1], limit=40,
            deadline=call.settings['deadline'], cancel=event.is_set if event is not None else None,
            continuation=active['cursor_state'])
        with closing(pages):
            body = next(pages, None)
        if body is None:
            active['cursor_state']['exhausted'] = True
        else:
            board = body.get('board') or {}
            curator = str((board.get('user') or {}).get('username') or '')
            call.add([c.SeedCandidate(item.source, item.title, item.image_url, item.source_url, '', item.width, item.height,
                active['seed'].url, '', curator or item.author, 0)
                for item in c.parse_huaban(body, str(board.get('title') or '花瓣画板参考'))])
    except InterruptedError:
        raise
    except HuabanBrowserError as exc:
        if exc.http_status == 404:
            active['cursor_state']['exhausted'] = True
            call.warn(f'花瓣画板 {active["seed"].url} 不存在或不可访问（HTTP404）；继续读取其他指定画板。')
        else:
            raise c.SourceError(user_error(exc, '画板采集') + ' 已停止画板读取，没有改为关键词搜索。') from exc
    if all(board['cursor_state'].get('exhausted') for board in states):
        call.state['_done'] = True


def _pixiv(call, queries, seeds, session):
    import pixiv_collector as p
    records = call.state.setdefault('_works', [])
    if not records:
        if seeds:
            position = call.state.get('_seed_position', 0)
            if position >= len(seeds):
                call.state['_done'] = True
                return
            seed = seeds[position]
            call.state['_seed_position'] = position + 1
            if seed.kind == 'work':
                records.append((seed.url.rsplit('/', 1)[-1], seed.url, ''))
            else:
                try:
                    profile = session.get(f'/ajax/user/{seed.owner}/profile/all')
                except p._BudgetExceeded as exc:
                    call.state['_seed_position'] = position
                    raise _BudgetStop(str(exc)) from None
                except p._Unavailable as exc:
                    call.warn(str(exc))
                    return
                if not isinstance(profile, dict) or not any(key in profile for key in ('illusts', 'manga')):
                    raise c.SourceError('Pixiv 作者作品列表格式已变化，本次读取已停止。')
                section = seed.url.rsplit('/', 1)[-1]
                kinds = ('illusts',) if section == 'illustrations' else ('manga',) if section == 'manga' else ('illusts', 'manga')
                ids = set()
                for kind in kinds:
                    works = profile.get(kind) or {}
                    if not isinstance(works, dict):
                        raise c.SourceError('Pixiv 作者作品列表格式已变化，本次读取已停止。')
                    ids.update(work_id for key in works if (work_id := p._id(key)))
                records.extend((key, seed.url, seed.owner) for key in sorted(ids, key=int, reverse=True))
        else:
            term = _active(call.state, _terms(call.state, queries, 3))
            if term is None:
                return
            from urllib.parse import quote
            body = session.get('/ajax/search/artworks/' + quote(term['query'], safe=''), word=term['query'],
                p=term['page'], mode='safe', s_mode='s_tag', type='all', order='date_d')
            listing = body.get('illustManga') if isinstance(body, dict) else None
            if not isinstance(listing, dict) or not isinstance(listing.get('data'), list):
                raise c.SourceError('Pixiv 搜索响应格式已变化，本次读取已停止。')
            raw = listing['data'][:60]
            fresh = _accept_records(call, term, raw, lambda item: p._id(item.get('id') or item.get('illustId')) if isinstance(item, dict) else '')
            records.extend((p._id(item.get('id') or item.get('illustId')), '', '') for item in fresh
                if not item.get('isAdContainer') and not item.get('isMasked') and str(item.get('illustType')) != '2')
            if not raw or ('total' in listing and term['page'] * 60 >= c._int(listing['total'])):
                term['done'] = True
            term['page'] += 1
    if records:
        key, seed_url, owner = records[0]
        seen = call.state.setdefault('_seen_works', set())
        if key and key not in seen:
            # Do not consume the work until there is budget for its request.
            session.check()
            if session.requests >= p.MAX_REQUESTS:
                raise _BudgetStop('Pixiv 续搜达到 40 次请求上限，已保留取得的候选。')
            try:
                call.add(p._work(session, key, None, seed_url, owner))
            except p._BudgetExceeded as exc:
                raise _BudgetStop(str(exc)) from None
            except p._Unavailable as exc:
                call.warn(str(exc))
            seen.add(key)
        records.pop(0)
    if not records and ((seeds and call.state.get('_seed_position', 0) >= len(seeds)) or
                        (not seeds and all(term['done'] for term in call.state.get('_terms', [])))):
        call.state['_done'] = True


def _run_pinterest_page(call, term):
    call.before()
    cookie_path = call.settings.get('pinterest_cookies') or ''
    if cookie_path:
        c._read_pinterest_cookies(cookie_path)
    payload = json.dumps({'query': term['query'], 'bookmarks': term.get('bookmarks', []),
        'timeout': call.settings['timeout'], 'cookies': str(cookie_path),
        'budget_seconds': max(0, call.settings['deadline'] - time.monotonic()), 'request_budget': MAX_REQUESTS - call.requests + 1})
    process = None
    try:
        process = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), '--pinterest-page-worker'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
            **quiet_subprocess())
        while True:
            call.check()
            try:
                output, _ = process.communicate(input=payload, timeout=min(.2, max(.01, call.settings['deadline'] - time.monotonic())))
                break
            except subprocess.TimeoutExpired:
                payload = None
        if process.returncode != 0 or len(output) > 2_000_000:
            raise c.SourceError('Pinterest 续搜采集器未正常完成，已停止该来源。')
        result = json.loads(output)
        if isinstance(result, dict) and result.get('budget_stop'):
            raise _BudgetStop('Pinterest 本批读取达到时间或请求预算。')
        if not isinstance(result, dict) or result.get('error'):
            raise c.SourceError('Pinterest 搜索暂不可用，可能被限流或需要登录，已停止该来源。')
        call.requests += max(0, c._int(result.get('requests')) - 1)
        return result
    except InterruptedError:
        raise
    except (OSError, ValueError, TypeError):
        raise c.SourceError('Pinterest 续搜采集器不可用，请检查 pinterest-dl 依赖。') from None
    finally:
        if process is not None and process.poll() is None:
            process.kill()
            process.communicate()


def _pinterest(call, queries):
    terms = _terms(call.state, queries)
    term = _active(call.state, terms)
    if term is None:
        return
    result = _run_pinterest_page(call, term)
    if not isinstance(result.get('items'), list) or not isinstance(result.get('bookmarks'), list):
        raise c.SourceError('Pinterest 续搜响应格式已变化，已停止该来源。')
    items = [c.Candidate(**item) for item in result['items'][:50]]
    count = len(call.state.get('_seen_images', set()))
    call.add(items)
    bookmarks = result['bookmarks']
    previous = term.get('bookmarks') or []
    seen = term.setdefault('seen_cursors', set())
    token = tuple(bookmarks)
    if not items or '-end-' in bookmarks:
        term['done'] = True
    elif (not bookmarks or bookmarks == previous or token in seen or len(call.state.get('_seen_images', set())) == count):
        term['done'] = True
        call.warn('Pinterest 返回重复页或未提供可前进的书签，已结束此关键词的续搜。')
    else:
        term['bookmarks'] = bookmarks
        seen.add(token)
    if all(term['done'] for term in terms):
        call.state['_done'] = True


def _bounded_scope(call, queries, seeds):
    """Consume one existing bounded read; never restart a non-resumable scope."""
    call.check()
    if call.source in {'xiaohongshu', 'douyin'}:
        from social_collectors import search_social
        items = search_social(call.source, queries, 100, call.settings, seeds)
        reason = '当前本机采集接口没有已验证的跨批游标；消费本次候选后停止，不重复第一页。'
    elif seeds and (call.source not in {'x', 'behance'} or (call.source == 'behance' and any(seed.kind != 'work' for seed in seeds))):
        from source_discovery import DiscoveryError, collect_seeds
        try:
            items = [c.SeedCandidate(**item) for item in collect_seeds(call.source, seeds, 100, call.settings)]
        except DiscoveryError as exc:
            raise c.SourceError(str(exc)) from exc
        reason = '指定来源沿用既有有界采集/作者抽样；采集器未暴露可靠的恢复状态，消费已取得候选后停止，不扩大指定范围。'
    else:
        items = c._search_x(queries, 100, call.settings) if call.source == 'x' else c._search_behance(queries, 100, call.settings)
        reason = '当前接口没有已验证的跨批游标；消费本次取得的候选后停止。' if call.source == 'x' else '指定作品已完成一次有界读取，消费已取得候选后停止。'
        if seeds:
            from source_discovery import parse_source_link
            seed_urls = {seed.url for seed in seeds}
            for item in items:
                link = parse_source_link(item.source_url)
                item.seed_url = link.url if link and link.url in seed_urls else ''
                item.author_url = f'https://x.com/{link.owner}' if link and link.source == 'x' and link.owner else ''
                item.curator, item.discovery_depth = '', 0
    call.add(items)
    call.warn(c.SOURCE_NAMES[call.source] + '：' + reason)
    call.state['_done'] = True


def _take_pending(state, limit):
    pending = state.setdefault('_pending', [])
    result = pending[:limit]
    del pending[:limit]
    state['has_pending'] = bool(pending)
    state['exhausted'] = bool((state.get('_done') or state.get('blocked')) and not pending)
    return result


def search_batch(source, queries, limit, settings, seeds):
    state = settings['continuation']
    if state.get('download_blocked'):
        # A CDN refusal also disables downloads of already acquired metadata.
        state['_pending'] = []
        state['has_pending'], state['exhausted'] = False, True
        return []
    if state.get('exhausted'):
        state['has_pending'] = False
        return []
    if state.get('blocked') and not state.get('_pending'):
        state['has_pending'], state['exhausted'] = False, True
        return []
    call = _Call(source, settings, state)
    call.check()
    if not seeds and not queries:
        raise c.SourceError('请先填写设计需求、搜索词或支持的来源链接。')
    scope = (source, tuple(queries), tuple(seed.url for seed in seeds), bool(settings.get('discover_following')))
    if state.setdefault('_scope', scope) != scope:
        raise c.SourceError('续搜状态与本轮来源范围不一致，已停止读取；请开始新的搜索。')
    if settings.get('discover_following') and not (source == 'artstation' and any(seed.kind == 'author' for seed in seeds)):
        call.warn(f'{c.SOURCE_NAMES[source]}：当前范围不支持关注发现；仅使用原先指定范围，不会扩展关注网络。')
    state.setdefault('_pending', [])
    if state.get('blocked') or state.get('_done') or len(state['_pending']) >= limit:
        # A metadata block forbids network I/O, while valid page covers/images
        # that were acquired before the refusal remain usable by later batches.
        return _take_pending(state, limit)
    error = None
    try:
        with httpx.Client(timeout=settings['timeout'], follow_redirects=False,
                          headers={'User-Agent': c.USER_AGENT, 'Accept': 'application/json'}) as client:
            session = None
            if source == 'behance':
                session_id = state.setdefault('_bcp', str(uuid.uuid4()))
                client.headers.update({'Origin': 'https://www.behance.net', 'X-Requested-With': 'XMLHttpRequest', 'X-BCP': session_id})
                client.cookies.set('bcp', session_id, domain='www.behance.net')
            elif source == 'pixiv':
                import pixiv_collector as p
                client.headers['Referer'] = p.ORIGIN + '/'
                client.cookies.update(p._cookies(settings))
                session = p._Session(client, settings)
            elif source == 'huaban':
                client.headers['Referer'] = 'https://huaban.com/'
            elif source == 'artstation':
                client.headers['Referer'] = 'https://www.artstation.com/search'
            while len(state['_pending']) < limit and not state.get('_done') and not state.get('blocked'):
                call.check()
                if seeds and source == 'huaban':
                    _huaban_boards(call, seeds)
                elif source == 'pixiv':
                    _pixiv(call, queries, seeds, session)
                elif seeds or source in {'x', 'xiaohongshu', 'douyin'}:
                    _bounded_scope(call, queries, seeds)
                elif source == 'artstation':
                    _artstation(call, queries, client)
                elif source == 'behance':
                    _behance(call, queries, client)
                elif source == 'huaban':
                    _huaban(call, queries, client)
                elif source == 'pinterest':
                    _pinterest(call, queries)
    except InterruptedError:
        raise
    except c.SourceError as exc:
        event = settings.get('cancel_event')
        if event is not None and event.is_set():
            raise InterruptedError('采集已取消') from None
        error = exc
        if isinstance(exc, _BudgetStop) or (source == 'pixiv' and isinstance(exc, p._BudgetExceeded)):
            if not state['_pending']:
                state['_done'] = True
                call.warn(str(exc))
            else:
                call.warn(f'{c.SOURCE_NAMES[source]} 本批达到时间或请求预算，已保留本批候选；后批从未消费的位置接续。')
        else:
            state['blocked'] = True
            call.warn(str(exc))
    result = _take_pending(state, limit)
    if error is not None and not result:
        raise error
    return result


def pinterest_page_worker(request):
    """Use pinterest-dl 1.3's native ApiScraper/BookmarkManager page interface.

    Runs in a cancellable subprocess. Its requests are restricted before even
    the library's anonymous cookie bootstrap, with no redirects or retries.
    """
    import requests
    from pinterest_dl import PinterestDL
    from pinterest_dl.api.bookmark_manager import BookmarkManager
    from pinterest_dl.parsers.response import ResponseParser
    from source_discovery import _Budget, _BudgetStop as _NativeBudgetStop

    budget = _Budget(request.get('budget_seconds', 30), request['timeout'])
    budget.max_requests = max(1, min(40, int(request.get('request_budget', 40))))
    original = requests.sessions.Session.request
    def guarded(session, method, url, **kwargs):
        from urllib.parse import urlsplit
        budget.check()
        parsed = urlsplit(url)
        if parsed.scheme != 'https' or parsed.hostname not in {'www.pinterest.com', 'pinterest.com'} or parsed.port not in (None, 443) or parsed.username is not None or parsed.password is not None:
            raise c.SourceError('Pinterest 请求超出指定平台范围。')
        budget.requests += 1
        kwargs.update(allow_redirects=False, stream=True, timeout=min(budget.timeout, max(.01, budget.deadline - time.monotonic())))
        response = original(session, method, url, **kwargs)
        content = bytearray()
        try:
            if response.status_code >= 300:
                raise c.SourceError('Pinterest 公开访问不可用，已停止该来源。')
            for chunk in response.iter_content(chunk_size=65536):
                if time.monotonic() >= budget.deadline:
                    raise _NativeBudgetStop('Pinterest 本批读取达到时间预算。')
                if len(content) + len(chunk) > 8_000_000:
                    raise c.SourceError('Pinterest 响应达到大小上限。')
                content.extend(chunk)
        finally:
            response.close()
        response._content, response._content_consumed = bytes(content), True
        return response
    requests.sessions.Session.request = guarded
    try:
        scraper = PinterestDL.with_api(timeout=request['timeout'], verbose=False, max_retries=0)
        if request.get('cookies'):
            scraper.with_cookies(c._read_pinterest_cookies(request['cookies']))
        query = request['query']
        from urllib.parse import quote
        query_encoded = quote(query, safe='')
        api = scraper._create_api(f'https://www.pinterest.com/search/pins/?q={query_encoded}&rs=typed')
        bookmarks = BookmarkManager(1)
        bookmarks.add_all(request.get('bookmarks') or [])
        try:
            response = api.get_search(50, bookmarks.get())
            data = response.resource_response.get('data')
            if not isinstance(data, dict) or not isinstance(data.get('results'), list):
                raise c.SourceError('Pinterest 搜索响应格式已变化。')
            media = ResponseParser.from_responses(data['results'], (0, 0), caption_from_title=True) if data['results'] else []
            bookmarks.add_all(response.get_bookmarks())
        finally:
            if hasattr(api, '_session'):
                api._session.close()
        items = [c.Candidate('pinterest', item.alt or query, item.src, item.origin or f'https://www.pinterest.com/pin/{item.id}/', '',
                            c._int((item.resolution or (0, 0))[0]), c._int((item.resolution or (0, 0))[1])) for item in media[:50]]
        return {'items': [asdict(item) for item in items], 'bookmarks': bookmarks.get(), 'requests': budget.requests}
    finally:
        requests.sessions.Session.request = original


if __name__ == '__main__' and sys.argv[1:] == ['--pinterest-page-worker']:
    import contextlib
    try:
        request = json.load(sys.stdin)
        with contextlib.redirect_stdout(sys.stderr):
            result = pinterest_page_worker(request)
        print(json.dumps(result, ensure_ascii=False))
    except Exception as exc:
        from source_discovery import _BudgetStop as _NativeBudgetStop
        print(json.dumps({'error': type(exc).__name__, 'budget_stop': isinstance(exc, (_BudgetStop, _NativeBudgetStop))}))
