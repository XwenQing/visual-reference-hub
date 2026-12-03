"""Cross-call source continuation, with fake transports and real parsers."""
import contextlib
import json
import re
import shutil
import threading
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

import collectors
import huaban_browser as hb


def install_http(monkeypatch, handler):
    original = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs))


def cfg(**updates):
    return {'continuation': {}, 'warnings': [], **updates}


def browser_fetch_url(expression):
    node = shutil.which('node')
    if not node:
        pytest.skip('Node.js is needed to evaluate the generated browser fetch')
    script = 'let urls=[];global.fetch=async(u)=>{urls.push(u);return {ok:true,text:async()=>\'{"pins":[]}\'}};\n'
    script += expression + '.then(()=>process.stdout.write(JSON.stringify(urls)));'
    result = collectors.subprocess.run([node, '-e', script], capture_output=True, text=True, check=True, timeout=3)
    urls = json.loads(result.stdout)
    assert len(urls) == 1
    return urlsplit(urls[0])


def art_project(key):
    return {'hash_id': key, 'title': key, 'url': 'https://www.artstation.com/artwork/' + key,
            'cover_url': f'https://cdna.artstation.com/{key}-cover.jpg'}


def art_detail(key, count=1):
    return {'title': key, 'assets': [{'has_image': True, 'image_url': f'https://cdna.artstation.com/{key}-{i}.jpg'} for i in range(count)]}


def test_artstation_resumes_page_and_preserves_every_image_and_unread_project(monkeypatch):
    pages, details = [], []
    def reply(request):
        if '/search/' in request.url.path:
            page = int(request.url.params['page']); pages.append(page)
            return httpx.Response(200, json={'data': [art_project(k) for k in (['aa', 'bb'] if page == 1 else ['cc'])], 'total_count': 3})
        key = request.url.path.rsplit('/', 1)[-1].split('.')[0]; details.append(key)
        return httpx.Response(200, json=art_detail(key, 2 if key == 'aa' else 1))
    install_http(monkeypatch, reply)
    settings = cfg()
    got = [collectors.search_source('artstation', ['packaging'], 1, settings) for _ in range(4)]
    assert [[c.image_url for c in batch] for batch in got] == [
        ['https://cdna.artstation.com/aa-0.jpg'], ['https://cdna.artstation.com/aa-1.jpg'],
        ['https://cdna.artstation.com/bb-0.jpg'], ['https://cdna.artstation.com/cc-0.jpg']]
    assert pages == [1, 2] and details == ['aa', 'bb', 'cc']
    assert settings['continuation']['exhausted']
    assert collectors.search_source('artstation', ['packaging'], 1, settings) == []


def test_repeated_artstation_page_stops_instead_of_repeating_first_page(monkeypatch):
    pages = []
    def reply(request):
        if '/search/' in request.url.path:
            pages.append(int(request.url.params['page']))
            return httpx.Response(200, json={'data': [art_project('aa')]})
        return httpx.Response(200, json=art_detail('aa'))
    install_http(monkeypatch, reply)
    settings = cfg()
    assert collectors.search_source('artstation', ['package'], 1, settings)
    assert collectors.search_source('artstation', ['package'], 1, settings) == []
    assert collectors.search_source('artstation', ['package'], 1, settings) == []
    assert pages == [1, 2] and settings['continuation']['exhausted']
    assert any('重复' in message for message in settings['warnings'])


def behance_project(key):
    return {'__typename': 'Project', 'id': key, 'name': 'Brand', 'url': f'https://www.behance.net/gallery/{key}/Brand',
            'owners': [{'displayName': 'Designer'}], 'covers': {'size_404': {'url': f'https://mir-s3-cdn-cf.behance.net/{key}-cover.jpg'}}}


def test_behance_resumes_end_cursor_after_draining_full_project(monkeypatch):
    cursors, details = [], []
    def reply(request):
        body = json.loads(request.content)
        if 'ReferenceSearch' in body['query']:
            cursor = body['variables']['after']; cursors.append(cursor)
            key = 10 if cursor is None else 20
            return httpx.Response(200, json={'data': {'search': {'nodes': [behance_project(key)],
                'pageInfo': {'endCursor': 'page-two' if cursor is None else 'end', 'hasNextPage': cursor is None}}}})
        key = int(re.search(r'project\(id: (\d+)\)', body['query'])[1]); details.append(key)
        modules = [{'__typename': 'ImageModule', 'imageSizes': {'size_original': {
            'url': f'https://mir-s3-cdn-cf.behance.net/{key}-{i}.jpg', 'width': 1000, 'height': 1000}}} for i in range(3 if key == 10 else 1)]
        return httpx.Response(200, json={'data': {'project': {**behance_project(key), 'allModules': modules}}})
    install_http(monkeypatch, reply)
    settings = cfg()
    got = [collectors.search_source('behance', ['brand'], 1, settings)[0].image_url for _ in range(4)]
    assert got == [f'https://mir-s3-cdn-cf.behance.net/{key}.jpg' for key in ('10-0', '10-1', '10-2', '20-0')]
    assert cursors == [None, 'page-two'] and details == [10, 20]
    assert settings['continuation']['exhausted']


def pin(pin_id, board=None):
    return {'pin_id': pin_id, **({'board_id': board} if board else {}),
            'file': {'type': 'image/jpeg', 'url': f'https://gd-hbimg-edge.huabanimg.com/{pin_id}.jpg'}}


@pytest.mark.parametrize('browser', [False, True])
def test_huaban_keyword_continues_page_without_losing_response_tail(monkeypatch, browser):
    pages = []
    def body(page):
        pages.append(page)
        return {'pins': [pin(i) for i in ([100, 99] if page == 1 else [98])], 'total': 3}
    if browser:
        class Bridge:
            def __init__(self, **kwargs): pass
            def search_with_queries(self, queries, **kwargs):
                return [(queries[0], body(kwargs.get('page', 1)))]
        monkeypatch.setattr(hb, 'HuabanBrowserBridge', Bridge)
    else:
        install_http(monkeypatch, lambda request: httpx.Response(200, json=body(int(request.url.params['page']))))
    settings = cfg(**({'huaban_browser_port': 9335} if browser else {}))
    got = [collectors.search_source('huaban', ['包装'], 1, settings)[0].source_url for _ in range(3)]
    assert got == [f'https://huaban.com/pins/{i}/' for i in (100, 99, 98)]
    assert pages == [1, 2] and settings['continuation']['exhausted']


def test_huaban_bridge_forwards_page_to_existing_endpoint(monkeypatch):
    bridge = hb.HuabanBrowserBridge(port=9335)
    expressions = []
    monkeypatch.setattr(bridge, '_operation', lambda *args: contextlib.nullcontext())
    monkeypatch.setattr(bridge, '_tab', lambda *args: contextlib.nullcontext({}))
    monkeypatch.setattr(bridge, '_cdp', lambda tab, expression, end: expressions.append(expression) or {'pins': []})
    assert bridge.search_with_queries(['海报'], page=3) == [('海报', {'pins': []})]
    target = browser_fetch_url(expressions[0])
    assert target.hostname == 'huaban.com' and target.path == '/v3/search/file'
    assert parse_qs(target.query)['page'] == ['3'] and parse_qs(target.query)['text'] == ['海报']


def test_huaban_board_resumes_pin_cursor_and_rejects_duplicate_pages(monkeypatch):
    bridge = hb.HuabanBrowserBridge(port=9335)
    expressions = []
    monkeypatch.setattr(bridge, '_operation', lambda *args: contextlib.nullcontext())
    monkeypatch.setattr(bridge, '_tab', lambda *args: contextlib.nullcontext({}))
    def evaluate(tab, expression, end):
        expressions.append(expression)
        ids = [100, 99] if len(expressions) == 1 else [98] if len(expressions) == 2 else []
        return {'board': {'board_id': 7}, 'pins': [pin(i, 7) for i in ids]}
    monkeypatch.setattr(bridge, '_cdp', evaluate)
    monkeypatch.setattr(hb, 'HuabanBrowserBridge', lambda **kwargs: bridge)
    settings = cfg(huaban_browser_port=9335, source_urls=['https://huaban.com/boards/7'])
    got = [collectors.search_source('huaban', [], 1, settings)[0] for _ in range(3)]
    assert [c.source_url for c in got] == [f'https://huaban.com/pins/{i}/' for i in (100, 99, 98)]
    assert all(c.seed_url == 'https://huaban.com/boards/7' for c in got)
    assert len(expressions) == 2
    target = browser_fetch_url(expressions[1])
    assert target.hostname == 'huaban.com' and target.path == '/v3/boards/7/pins'
    assert parse_qs(target.query)['max'] == ['99']
    assert collectors.search_source('huaban', [], 1, settings) == []
    assert settings['continuation']['exhausted']


def pixiv_asset(key, page=0):
    return f'https://i.pximg.net/img-original/img/2026/01/01/00/00/00/{key}_p{page}.png'


def pixiv_work(key, pages=1):
    return {'id': key, 'title': '風景', 'userId': '77', 'userName': 'Artist', 'illustType': 0,
            'pageCount': pages, 'urls': {'original': pixiv_asset(key)}, 'width': 640, 'height': 480}


def pixiv_response(body):
    return httpx.Response(200, json={'error': False, 'body': body})


@pytest.mark.parametrize('scope', ['work', 'author', 'keyword'])
def test_pixiv_resumes_multi_image_work_then_author_ids_or_real_search_page(monkeypatch, scope):
    requests, pages = [], []
    def reply(request):
        requests.append(request.url.path)
        if '/search/' in request.url.path:
            page = int(request.url.params['p']); pages.append(page)
            assert request.url.params['mode'] == 'safe'
            return pixiv_response({'illustManga': {'data': [{'id': '20' if page == 1 else '10'}], 'total': 120}})
        if '/profile/all' in request.url.path:
            return pixiv_response({'illusts': {'20': None, '10': None}, 'manga': {'99': None}})
        if request.url.path.endswith('/pages'):
            return pixiv_response([{'urls': {'original': pixiv_asset('20', i)}} for i in range(3)])
        key = request.url.path.rsplit('/', 1)[-1]
        return pixiv_response(pixiv_work(key, 3 if key == '20' else 1))
    install_http(monkeypatch, reply)
    extra = {'source_urls': [f'https://pixiv.net/artworks/20']} if scope == 'work' else {'source_urls': ['https://pixiv.net/users/77/illustrations']} if scope == 'author' else {}
    settings = cfg(**extra)
    got = [collectors.search_source('pixiv', ['風景'], 1, settings)[0] for _ in range(3)]
    assert [c.image_url for c in got] == [pixiv_asset('20', i) for i in range(3)]
    assert len(requests) == (2 if scope == 'work' else 3)
    fourth = collectors.search_source('pixiv', ['風景'], 1, settings)
    if scope == 'work':
        assert fourth == [] and settings['continuation']['exhausted']
    else:
        assert [c.image_url for c in fourth] == [pixiv_asset('10')]
        assert not any('/99' in path for path in requests)
        assert pages == ([1, 2] if scope == 'keyword' else [])
        assert settings['continuation']['exhausted']


@pytest.mark.parametrize('source', ['artstation', 'behance', 'huaban', 'pixiv'])
@pytest.mark.parametrize('status', [403, 429])
def test_refused_source_is_not_reenabled_in_later_batch(monkeypatch, source, status):
    requests = []
    install_http(monkeypatch, lambda request: requests.append(request) or httpx.Response(status))
    settings = cfg()
    with pytest.raises(collectors.SourceError):
        collectors.search_source(source, ['poster'], 1, settings)
    assert settings['continuation'].get('blocked') is True
    assert collectors.search_source(source, ['poster'], 1, settings) == []
    assert len(requests) == 1


def test_download_block_provided_by_coordinator_prevents_new_metadata_requests(monkeypatch):
    install_http(monkeypatch, lambda request: pytest.fail('network after download refusal'))
    assert collectors.search_source('artstation', ['poster'], 1, cfg(continuation={'blocked': True})) == []


def test_cancel_before_request_leaves_source_unconsumed(monkeypatch):
    event = threading.Event(); event.set()
    install_http(monkeypatch, lambda request: pytest.fail('network after cancellation'))
    settings = cfg(cancel_event=event)
    with pytest.raises(InterruptedError):
        collectors.search_source('artstation', ['poster'], 1, settings)
    assert not settings['continuation'].get('exhausted') and not settings['continuation'].get('blocked')


def test_x_no_cursor_returns_bounded_acquired_tail_then_stops_with_warning(monkeypatch):
    calls = []
    photos = [{'type': 'photo', 'url': f'https://pbs.twimg.com/media/a{i}.jpg', 'width': 1000, 'height': 1000} for i in range(3)]
    payload = {'code': 200, 'tweet': {'id': '123', 'url': 'https://x.com/demo/status/123', 'text': 'Poster', 'author': {'name': 'Designer'}, 'media': {'photos': photos}}}
    install_http(monkeypatch, lambda request: calls.append(request) or httpx.Response(200, json=payload))
    settings = cfg(source_urls=['https://x.com/demo/status/123'])
    got = [collectors.search_source('x', [], 1, settings)[0] for _ in range(3)]
    assert len({c.image_url for c in got}) == 3 and len(calls) == 1
    assert collectors.search_source('x', [], 1, settings) == []
    assert settings['continuation']['exhausted'] and settings['warnings']


def test_legacy_single_batch_uses_same_first_page_and_original_truncation(monkeypatch):
    pages = []
    def reply(request):
        if '/search/' in request.url.path:
            pages.append(request.url.params['page'])
            return httpx.Response(200, json={'data': [art_project('aa')]})
        return httpx.Response(200, json=art_detail('aa', 2))
    install_http(monkeypatch, reply)
    assert collectors.search_source('artstation', ['poster'], 1)[0].image_url.endswith('aa-0.jpg')
    assert collectors.search_source('artstation', ['poster'], 1)[0].image_url.endswith('aa-0.jpg')
    assert pages == ['1', '1']


def test_pinterest_continuation_passes_native_bookmark_and_drains_page_tail(monkeypatch):
    requests = []
    class Worker:
        returncode = 0
        def __init__(self, *args, **kwargs): pass
        def communicate(self, input=None, timeout=None):
            request = json.loads(input); requests.append(request)
            bookmark = request.get('bookmarks') or []
            ids = [1, 2] if not bookmark else [3]
            return json.dumps({'items': [dict(source='pinterest', title='Pin', image_url=f'https://i.pinimg.com/originals/{i}.jpg',
                source_url=f'https://www.pinterest.com/pin/{i}/', author='', width=0, height=0) for i in ids],
                'bookmarks': ['second' if not bookmark else '-end-']}), ''
        def poll(self): return 0
    monkeypatch.setattr(collectors.subprocess, 'Popen', Worker)
    settings = cfg()
    got = [collectors.search_source('pinterest', ['poster'], 1, settings)[0].image_url for _ in range(3)]
    assert got == [f'https://i.pinimg.com/originals/{i}.jpg' for i in (1, 2, 3)]
    assert [request.get('bookmarks') or [] for request in requests] == [[], ['second']]
    assert settings['continuation']['exhausted']
    assert collectors.search_source('pinterest', ['poster'], 1, settings) == []


def test_pinterest_worker_uses_installed_native_bookmark_parser(monkeypatch):
    import batch_collectors
    from pinterest_dl.scrapers.api_scraper import ApiScraper
    seen = []
    scraper = ApiScraper(max_retries=0)
    class API:
        def get_search(self, size, bookmarks):
            seen.append((size, bookmarks))
            return SimpleNamespace(resource_response={'data': {'results': [{'id': '123', 'type': 'pin',
                'images': {'orig': {'url': 'https://i.pinimg.com/originals/a.jpg', 'width': 800, 'height': 600}},
                'title': 'Poster', 'description': 'Layout'}]}}, get_bookmarks=lambda: ['next'])
    monkeypatch.setattr(ApiScraper, '_create_api', lambda self, url: API())
    result = batch_collectors.pinterest_page_worker({'query': 'poster', 'bookmarks': ['previous'], 'timeout': 3, 'cookies': ''})
    assert seen == [(50, ['previous'])]
    assert result['bookmarks'] == ['next']
    assert result['items'][0]['image_url'] == 'https://i.pinimg.com/originals/a.jpg'


def test_bounded_seed_adapter_reports_exhaustion_without_expanding_scope(monkeypatch):
    import source_discovery
    requests = []
    def collect(source, seeds, limit, settings):
        requests.append(([s.url for s in seeds], limit))
        return [dict(source='pinterest', title='Pin', image_url=f'https://i.pinimg.com/originals/{i}.jpg',
                     source_url=f'https://www.pinterest.com/pin/{i}/', author='', width=0, height=0,
                     seed_url=seeds[0].url, author_url='', curator='Collector', discovery_depth=0) for i in (1, 2)]
    monkeypatch.setattr(source_discovery, 'collect_seeds', collect)
    settings = cfg(source_urls=['https://www.pinterest.com/designer/posters/'])
    got = [collectors.search_source('pinterest', ['ignored'], 1, settings)[0] for _ in range(2)]
    assert [c.image_url for c in got] == ['https://i.pinimg.com/originals/1.jpg', 'https://i.pinimg.com/originals/2.jpg']
    assert len(requests) == 1 and requests[0][0] == ['https://www.pinterest.com/designer/posters/']
    assert settings['continuation']['exhausted'] and settings['warnings']
    assert collectors.search_source('pinterest', ['ignored'], 1, settings) == []


def test_pinterest_native_empty_terminal_page_is_exhausted_without_failure(monkeypatch):
    import batch_collectors
    from pinterest_dl.scrapers.api_scraper import ApiScraper
    class API:
        def get_search(self, size, bookmarks):
            return SimpleNamespace(resource_response={'data': {'results': []}}, get_bookmarks=lambda: ['-end-'])
    monkeypatch.setattr(ApiScraper, '_create_api', lambda self, url: API())
    assert batch_collectors.pinterest_page_worker({'query': 'poster', 'bookmarks': ['previous'], 'timeout': 3, 'cookies': ''}) == {'items': [], 'bookmarks': ['-end-'], 'requests': 0}


def test_pinterest_running_worker_is_killed_when_cancelled(monkeypatch):
    event, killed = threading.Event(), []
    class Worker:
        def __init__(self, *args, **kwargs): pass
        def communicate(self, input=None, timeout=None):
            if timeout is not None:
                event.set()
                raise collectors.subprocess.TimeoutExpired('worker', timeout)
            return '', ''
        def poll(self): return None
        def kill(self): killed.append(True)
    monkeypatch.setattr(collectors.subprocess, 'Popen', Worker)
    with pytest.raises(InterruptedError):
        collectors.search_source('pinterest', ['poster'], 1, cfg(cancel_event=event))
    assert killed == [True]


def test_huaban_malformed_search_stops_with_diagnostic_instead_of_silent_exhaustion(monkeypatch):
    install_http(monkeypatch, lambda request: httpx.Response(200, json={'unexpected': 'private content'}))
    settings = cfg()
    with pytest.raises(collectors.SourceError):
        collectors.search_source('huaban', ['包装'], 1, settings)
    assert settings['continuation']['blocked']
    assert settings['warnings'] and 'private content' not in settings['warnings'][0]


def test_artstation_detail_refusal_keeps_known_covers_and_stops_source_forever(monkeypatch):
    calls = []
    def reply(request):
        calls.append(request.url.path)
        if '/search/' in request.url.path:
            return httpx.Response(200, json={'data': [art_project('aa'), art_project('bb')]})
        return httpx.Response(403)
    install_http(monkeypatch, reply)
    settings = cfg()
    got = collectors.search_source('artstation', ['poster', 'illustration'], 2, settings)
    assert [item.image_url for item in got] == ['https://cdna.artstation.com/aa-cover.jpg', 'https://cdna.artstation.com/bb-cover.jpg']
    assert settings['continuation']['blocked'] and len(calls) == 2
    assert collectors.search_source('artstation', ['poster', 'illustration'], 2, settings) == []
    assert len(calls) == 2


def test_behance_repeated_cursor_keeps_last_valid_results_and_stops(monkeypatch):
    calls = []
    def reply(request):
        body = json.loads(request.content)
        if 'ReferenceSearch' in body['query']:
            calls.append(body['variables']['after'])
            key = 10 if len(calls) == 1 else 20
            return httpx.Response(200, json={'data': {'search': {'nodes': [behance_project(key)], 'pageInfo': {'endCursor': 'same', 'hasNextPage': True}}}})
        key = int(re.search(r'project\(id: (\d+)\)', body['query'])[1])
        return httpx.Response(200, json={'data': {'project': {**behance_project(key), 'allModules': []}}})
    install_http(monkeypatch, reply)
    settings = cfg()
    assert collectors.search_source('behance', ['brand'], 1, settings)
    assert collectors.search_source('behance', ['brand'], 1, settings)
    assert settings['continuation']['exhausted']
    assert collectors.search_source('behance', ['brand'], 1, settings) == []
    assert calls == [None, 'same'] and settings['warnings']


def test_empty_keywords_do_not_start_an_unscoped_batch(monkeypatch):
    install_http(monkeypatch, lambda request: pytest.fail('network for empty scope'))
    with pytest.raises(collectors.SourceError, match='搜索词'):
        collectors.search_source('artstation', [], 1, cfg())


def test_cancelled_huaban_bridge_propagates_interruption_without_blocking_source(monkeypatch):
    event = threading.Event()
    class Bridge:
        def __init__(self, **kwargs): pass
        def search_with_queries(self, *args, **kwargs):
            event.set()
            raise hb.HuabanBrowserError('operation cancelled')
    monkeypatch.setattr(hb, 'HuabanBrowserBridge', Bridge)
    settings = cfg(huaban_browser_port=9335, cancel_event=event)
    with pytest.raises(InterruptedError):
        collectors.search_source('huaban', ['海报'], 1, settings)
    assert not settings['continuation'].get('blocked')


def test_source_scope_change_does_not_silently_reuse_or_restart_old_pages(monkeypatch):
    install_http(monkeypatch, lambda request: httpx.Response(200, json={'data': [art_project('aa')], 'total_count': 1}) if '/search/' in request.url.path else httpx.Response(200, json=art_detail('aa', 2)))
    settings = cfg()
    assert collectors.search_source('artstation', ['poster'], 1, settings)
    with pytest.raises(collectors.SourceError, match='范围不一致'):
        collectors.search_source('artstation', ['new-query'], 1, settings)


def test_pixiv_request_budget_pauses_without_losing_the_next_author_work(monkeypatch):
    details, profiles = [], []
    def reply(request):
        if '/profile/all' in request.url.path:
            profiles.append(request.url.path)
            return pixiv_response({'illusts': {str(key): None for key in range(1, 71)}, 'manga': {}})
        key = request.url.path.rsplit('/', 1)[-1]; details.append(key)
        return pixiv_response(pixiv_work(key))
    install_http(monkeypatch, reply)
    settings = cfg(source_urls=['https://pixiv.net/users/77/illustrations'])
    first = collectors.search_source('pixiv', [], 60, settings)
    assert len(first) == 39
    assert not settings['continuation'].get('blocked') and not settings['continuation'].get('exhausted')
    second = collectors.search_source('pixiv', [], 60, settings)
    assert len(second) == 31 and settings['continuation']['exhausted']
    assert [c.image_url for c in first + second] == [pixiv_asset(str(key)) for key in range(70, 0, -1)]
    assert details == [str(key) for key in range(70, 0, -1)] and len(profiles) == 1


def test_pixiv_budget_between_detail_and_pages_preserves_unfinished_work(monkeypatch):
    import pixiv_collector
    monkeypatch.setattr(pixiv_collector, 'MAX_REQUESTS', 3)
    paths = []
    def reply(request):
        paths.append(request.url.path)
        if '/profile/all' in request.url.path:
            return pixiv_response({'illusts': {'20': None, '10': None}, 'manga': {}})
        if request.url.path.endswith('/pages'):
            return pixiv_response([{'urls': {'original': pixiv_asset('10', i)}} for i in range(3)])
        key = request.url.path.rsplit('/', 1)[-1]
        return pixiv_response(pixiv_work(key, 3 if key == '10' else 1))
    install_http(monkeypatch, reply)
    settings = cfg(source_urls=['https://pixiv.net/users/77'])
    assert [c.image_url for c in collectors.search_source('pixiv', [], 5, settings)] == [pixiv_asset('20')]
    assert not settings['continuation'].get('blocked') and not settings['continuation'].get('exhausted')
    assert [c.image_url for c in collectors.search_source('pixiv', [], 5, settings)] == [pixiv_asset('10', i) for i in range(3)]
    assert settings['continuation']['exhausted'] and paths.count('/ajax/illust/10/pages') == 1


@pytest.mark.parametrize('source', ['artstation', 'behance'])
def test_detail_request_budget_preserves_unread_project_for_next_batch(monkeypatch, source):
    import batch_collectors
    monkeypatch.setattr(batch_collectors, 'MAX_REQUESTS', 2)
    details = []
    def reply(request):
        if source == 'artstation':
            if '/search/' in request.url.path:
                return httpx.Response(200, json={'data': [art_project('aa'), art_project('bb')], 'total_count': 2})
            key = request.url.path.rsplit('/', 1)[-1].split('.')[0]; details.append(key)
            return httpx.Response(200, json=art_detail(key))
        body = json.loads(request.content)
        if 'ReferenceSearch' in body['query']:
            return httpx.Response(200, json={'data': {'search': {'nodes': [behance_project(10), behance_project(20)], 'pageInfo': {'hasNextPage': False}}}})
        key = int(re.search(r'project\(id: (\d+)\)', body['query'])[1]); details.append(key)
        return httpx.Response(200, json={'data': {'project': {**behance_project(key), 'allModules': []}}})
    install_http(monkeypatch, reply)
    settings = cfg()
    first = collectors.search_source(source, ['poster'], 3, settings)
    assert len(first) == 1
    assert not settings['continuation'].get('blocked') and not settings['continuation'].get('exhausted')
    second = collectors.search_source(source, ['poster'], 3, settings)
    assert len(second) == 1 and first[0].image_url != second[0].image_url
    assert settings['continuation']['exhausted']
    assert details == (['aa', 'bb'] if source == 'artstation' else [10, 20])


def test_pinterest_worker_preserves_literal_query_symbols(monkeypatch):
    import batch_collectors
    from pinterest_dl.api.api import Api
    from pinterest_dl.scrapers.api_scraper import ApiScraper
    terms = []
    class API:
        def get_search(self, size, bookmarks):
            return SimpleNamespace(resource_response={'data': {'results': []}}, get_bookmarks=lambda: ['-end-'])
    def create(self, url):
        terms.append(Api._parse_search_query(url))
        return API()
    monkeypatch.setattr(ApiScraper, '_create_api', create)
    batch_collectors.pinterest_page_worker({'query': 'R&D#包装+设计', 'timeout': 3, 'cookies': ''})
    assert terms == ['R&D#包装+设计']


def test_pinterest_worker_budget_pause_does_not_turn_into_permanent_source_block(monkeypatch):
    calls = []
    class Worker:
        returncode = 0
        def __init__(self, *args, **kwargs): pass
        def communicate(self, input=None, timeout=None):
            request = json.loads(input); calls.append(request['bookmarks'])
            if len(calls) == 2:
                return json.dumps({'error': '_BudgetStop', 'budget_stop': True}), ''
            key = 1 if len(calls) == 1 else 2
            return json.dumps({'items': [dict(source='pinterest', title='Pin', image_url=f'https://i.pinimg.com/originals/{key}.jpg',
                source_url=f'https://www.pinterest.com/pin/{key}/', author='', width=0, height=0)],
                'bookmarks': ['next' if key == 1 else '-end-'], 'requests': 2}), ''
        def poll(self): return 0
    monkeypatch.setattr(collectors.subprocess, 'Popen', Worker)
    settings = cfg()
    assert len(collectors.search_source('pinterest', ['poster'], 2, settings)) == 1
    assert not settings['continuation'].get('blocked') and not settings['continuation'].get('exhausted')
    assert collectors.search_source('pinterest', ['poster'], 2, settings)[0].image_url.endswith('/2.jpg')
    assert calls == [[], ['next'], ['next']] and settings['continuation']['exhausted']


def test_unsupported_following_remains_explicit_in_batch_mode(monkeypatch):
    install_http(monkeypatch, lambda request: pixiv_response(pixiv_work('20')))
    settings = cfg(discover_following=True, source_urls=['https://pixiv.net/artworks/20'])
    assert collectors.search_source('pixiv', [], 1, settings)
    assert any('关注' in message and '不支持' in message for message in settings['warnings'])


@pytest.mark.parametrize('status', [302, 403, 429])
def test_pinterest_native_worker_guard_blocks_redirects_and_refusals_without_retry(monkeypatch, status):
    import batch_collectors
    import requests
    calls = []
    def respond(session, method, url, **kwargs):
        calls.append((url, kwargs))
        response = requests.Response()
        response.status_code, response._content, response._content_consumed = status, b'', True
        response.headers['Location'] = 'https://unrelated.test/'
        return response
    monkeypatch.setattr(requests.sessions.Session, 'request', respond)
    with pytest.raises(collectors.SourceError):
        batch_collectors.pinterest_page_worker({'query': 'poster', 'timeout': 3, 'cookies': ''})
    assert len(calls) == 1 and calls[0][1]['allow_redirects'] is False
    assert calls[0][1]['stream'] and 0 < calls[0][1]['timeout'] <= 3


@pytest.mark.parametrize('source', ['artstation', 'behance'])
def test_metadata_refusal_drains_all_acquired_page_covers_without_more_requests(monkeypatch, source):
    requests = []
    def reply(request):
        if source == 'artstation':
            is_search = '/search/' in request.url.path
            payload = {'data': [art_project(f'a{i}') for i in range(1, 7)], 'total_count': 100}
        else:
            is_search = 'ReferenceSearch' in json.loads(request.content)['query']
            payload = {'data': {'search': {'nodes': [behance_project(i) for i in range(1, 7)],
                'pageInfo': {'hasNextPage': True, 'endCursor': 'next-page'}}}}
        requests.append('search' if is_search else 'detail')
        return httpx.Response(200, json=payload) if is_search else httpx.Response(403)
    install_http(monkeypatch, reply)
    settings = cfg()
    first = collectors.search_source(source, ['poster'], 2, settings)
    state = settings['continuation']
    assert len(first) == 2 and state['blocked']
    assert state.get('has_pending') is True and not state.get('exhausted')
    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: pytest.fail('cache drain must not create a client'))
    second = collectors.search_source(source, ['poster'], 2, settings)
    assert len(second) == 2 and state['has_pending'] and not state['exhausted']
    third = collectors.search_source(source, ['poster'], 2, settings)
    assert len(third) == 2 and not state['has_pending'] and state['exhausted']
    assert collectors.search_source(source, ['poster'], 2, settings) == []
    urls = [item.image_url for item in first + second + third]
    expected = [f'https://cdna.artstation.com/a{i}-cover.jpg' for i in range(1, 7)] if source == 'artstation' else [f'https://mir-s3-cdn-cf.behance.net/{i}-cover.jpg' for i in range(1, 7)]
    assert urls == expected and requests == ['search', 'detail']


def test_download_refusal_disables_even_acquired_metadata_cache(monkeypatch):
    install_http(monkeypatch, lambda request: httpx.Response(200, json={'data': [art_project('aa'), art_project('bb')], 'total_count': 2})
                 if '/search/' in request.url.path else httpx.Response(403))
    settings = cfg()
    assert collectors.search_source('artstation', ['poster'], 1, settings)
    settings['continuation']['download_blocked'] = True
    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: pytest.fail('network after download refusal'))
    assert collectors.search_source('artstation', ['poster'], 1, settings) == []
    assert settings['continuation'].get('has_pending') is False
    assert settings['continuation']['exhausted']


def test_cancelled_metadata_cache_drain_propagates_interruption(monkeypatch):
    event = threading.Event()
    settings = cfg(cancel_event=event, continuation={'blocked': True, '_pending': [collectors.Candidate(
        'artstation', 'Cover', 'https://cdna.artstation.com/a.jpg', 'https://www.artstation.com/artwork/aa')]})
    event.set()
    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: pytest.fail('network after cancellation'))
    with pytest.raises(InterruptedError):
        collectors.search_source('artstation', ['poster'], 1, settings)
