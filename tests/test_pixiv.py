import io
import json
import threading

import httpx
from PIL import Image
import pytest

import app
import collectors
from source_discovery import parse_source_link


def artwork(work_id='12345', pages=1, owner='77', **updates):
    return {'id': work_id, 'title': '風景与光', 'userId': owner, 'userName': '画师',
            'illustType': 0, 'pageCount': pages, 'width': 640, 'height': 480,
            'urls': {'original': asset(work_id)}, **updates}


def asset(work_id='12345', page=0):
    return f'https://i.pximg.net/img-original/img/2026/01/01/00/00/00/{work_id}_p{page}.png'


def reply(body):
    return httpx.Response(200, json={'error': False, 'body': body})


def install_client(monkeypatch, handler):
    original = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs))


@pytest.mark.parametrize('url,kind,canonical', [
    ('https://pixiv.net/artworks/12345?from=share', 'work', 'https://www.pixiv.net/artworks/12345'),
    ('https://www.pixiv.net/en/artworks/12345/', 'work', 'https://www.pixiv.net/artworks/12345'),
    ('@ https://www.pixiv.net/zh/users/77/artworks', 'author', 'https://www.pixiv.net/users/77'),
    ('http://www.pixiv.net:80/users/77/illustrations', 'author', 'https://www.pixiv.net/users/77/illustrations'),
    ('https://www.pixiv.net/users/77/manga', 'author', 'https://www.pixiv.net/users/77/manga'),
])
def test_pixiv_supported_urls(url, kind, canonical):
    link = parse_source_link(url)
    assert link and (link.source, link.kind, link.url) == ('pixiv', kind, canonical)
    assert collectors.source_url_type(url) == 'pixiv'


@pytest.mark.parametrize('url', [
    'https://www.pixiv.net.evil.test/artworks/12345', 'https://pixiv.net:444/artworks/12345',
    'https://user:password@pixiv.net/artworks/12345', 'https://pixiv.net/artworks/../12345',
    'https://pixiv.net/artworks%2f12345', 'https://pixiv.net/users/77/bookmarks/artworks',
    'https://pixiv.net/users/77/following', 'https://pixiv.net/artworks/abc',
    'https://pixiv.net/artworks/0', 'https://pixiv.net/tags/風景/artworks',
])
def test_pixiv_rejects_unsupported_scope(url):
    assert parse_source_link(url) is None


def test_pixiv_capabilities_and_request_schemas():
    assert collectors.source_capabilities()['pixiv']['seed_kinds'] == ['work', 'author']
    assert not collectors.source_capabilities()['pixiv']['following']
    body = app.NewJob(brief='风景插画', sources=['pixiv'], source_urls=['https://pixiv.net/artworks/12345'],
                      ai_mode='none', eagle_import=False)
    assert body.source_urls == ['https://www.pixiv.net/artworks/12345']
    visual = app.VisualSearchRequest(text='风景', targets=['external'], sources=list(app.SOURCES), ai_mode='none')
    assert len(visual.sources) == len(app.SOURCES) == 9
    from idea_routes import IdeaRequest
    assert IdeaRequest(text='风景', sources=['pixiv']).sources == ['pixiv']


def test_pixiv_keyword_search_downloads_actual_multi_page_originals(monkeypatch):
    requests = []
    def respond(request):
        requests.append(request)
        assert request.headers['referer'].startswith('https://www.pixiv.net/')
        assert request.url.host == 'www.pixiv.net'
        if '/search/' in request.url.path:
            assert request.url.params['word'] == '風景' and request.url.params['mode'] == 'safe'
            return reply({'illustManga': {'data': [{'id': '12345'}, {'isAdContainer': True}], 'total': 1}})
        if request.url.path.endswith('/pages'):
            return reply([{'urls': {'original': asset(page=i)}, 'width': 640, 'height': 480} for i in range(3)])
        return reply(artwork(pages=3))
    install_client(monkeypatch, respond)
    items = collectors.search_source('pixiv', ['風景'], 2)
    assert len(requests) == 3 and len(items) == 2
    assert [item.image_url for item in items] == [asset(), asset(page=1)]
    assert all(item.source_url == 'https://www.pixiv.net/artworks/12345' and item.author == '画师' for item in items)
    assert all(item.author_url == 'https://www.pixiv.net/users/77' for item in items)
    assert (items[0].width, items[0].height) == (640, 480)


def test_pixiv_explicit_work_never_searches_keywords(monkeypatch):
    requests = []
    install_client(monkeypatch, lambda r: requests.append(r) or reply(artwork()))
    items = collectors.search_source('pixiv', ['ignored'], 2, {'source_urls': ['https://pixiv.net/artworks/12345']})
    assert [r.url.path for r in requests] == ['/ajax/illust/12345']
    assert items[0].image_url == asset() and items[0].seed_url == items[0].source_url


def test_pixiv_author_reads_only_listed_works_and_checks_owner(monkeypatch):
    paths = []
    def respond(request):
        paths.append(request.url.path)
        if '/profile/all' in request.url.path:
            return reply({'illusts': {'12345': None, '34567': None}, 'manga': {'23456': None}, 'novels': {'99999': None}})
        work_id = request.url.path.rsplit('/', 1)[-1]
        return reply(artwork(work_id, owner='88' if work_id == '34567' else '77'))
    install_client(monkeypatch, respond)
    warnings = []
    items = collectors.search_source('pixiv', [], 2, {'source_urls': ['https://pixiv.net/users/77'], 'warnings': warnings})
    assert len(items) == 2 and len(paths) == 4 and not any('99999' in path for path in paths)
    assert all(item.seed_url == 'https://www.pixiv.net/users/77' for item in items)
    assert all(item.author_url == item.seed_url for item in items)
    assert warnings  # Mismatched author is never silently accepted.


@pytest.mark.parametrize('status,phrase', [(401, '登录'), (403, '拒绝'), (429, '频率'), (500, 'HTTP 500'), (302, '登录')])
def test_pixiv_blocks_stop_without_retry(monkeypatch, status, phrase):
    requests = []
    install_client(monkeypatch, lambda r: requests.append(r) or httpx.Response(status, headers={'location': 'https://accounts.pixiv.net/login'}))
    with pytest.raises(collectors.SourceError, match=phrase):
        collectors.search_source('pixiv', ['one', 'two'], 2)
    assert len(requests) == 1


def test_pixiv_later_block_preserves_candidates_and_stops(monkeypatch):
    requests = []
    def respond(request):
        requests.append(request)
        return reply(artwork()) if request.url.path.endswith('12345') else httpx.Response(403)
    install_client(monkeypatch, respond)
    warnings = []
    items = collectors.search_source('pixiv', [], 3, {'warnings': warnings, 'source_urls': [
        f'https://pixiv.net/artworks/{work_id}' for work_id in ('12345', '23456', '34567')]})
    assert len(items) == 1 and len(requests) == 2 and any('403' in w for w in warnings)


def test_pixiv_missing_work_continues_other_explicit_works(monkeypatch):
    paths = []
    def respond(request):
        paths.append(request.url.path)
        return httpx.Response(404) if request.url.path.endswith('12345') else reply(artwork('23456'))
    install_client(monkeypatch, respond)
    warnings = []
    items = collectors.search_source('pixiv', [], 2, {'warnings': warnings, 'source_urls': [
        'https://pixiv.net/artworks/12345', 'https://pixiv.net/artworks/23456']})
    assert len(paths) == 2 and len(items) == 1 and warnings


def test_pixiv_search_paginates_and_deduplicates_work_ids(monkeypatch):
    pages, details = [], []
    def respond(request):
        if '/search/' in request.url.path:
            page = int(request.url.params['p']); pages.append(page)
            return reply({'illustManga': {'data': [{'id': '12345'}] if page == 1 else [{'id': '12345'}, {'id': '23456'}], 'total': 120}})
        work_id = request.url.path.rsplit('/', 1)[-1]; details.append(work_id)
        return reply(artwork(work_id))
    install_client(monkeypatch, respond)
    assert len(collectors.search_source('pixiv', ['風景'], 2)) == 2
    assert pages == [1, 2] and details == ['12345', '23456']


@pytest.mark.parametrize('payload', [[], {'error': True, 'message': 'private upstream text'}, {'body': {}}, {'error': False, 'body': {'illustManga': {'data': 'wrong'}}}])
def test_pixiv_malformed_responses_are_not_success(monkeypatch, payload):
    install_client(monkeypatch, lambda r: httpx.Response(200, json=payload))
    with pytest.raises(collectors.SourceError) as error:
        collectors.search_source('pixiv', ['風景'], 1)
    assert 'private upstream text' not in str(error.value)


@pytest.mark.parametrize('updates', [
    {'illustType': 2}, {'id': '99999'}, {'isMasked': True},
    {'urls': {'original': 'https://evil.test/12345_p0.png'}},
    {'urls': {'original': 'https://i.pximg.net/user-profile/img/12345.png'}},
    {'urls': {'original': 'https://i.pximg.net/img-original/../user-profile/12345_p0.png'}},
    {'urls': {'original': 'https://i.pximg.net/img-original/img/2026/01/01/00/00/00/%2e%2e/12345_p0.png'}},
])
def test_pixiv_rejects_animations_mismatches_and_unrelated_images(monkeypatch, updates):
    install_client(monkeypatch, lambda r: reply(artwork(**updates)))
    with pytest.raises(collectors.SourceError):
        collectors.search_source('pixiv', [], 1, {'source_urls': ['https://pixiv.net/artworks/12345']})


def test_pixiv_cancellation_stops_before_network(monkeypatch):
    event = threading.Event(); event.set()
    install_client(monkeypatch, lambda r: pytest.fail('network after cancellation'))
    with pytest.raises(InterruptedError):
        collectors.search_source('pixiv', ['風景'], 1, {'cancel_event': event})


def test_pixiv_response_size_is_bounded(monkeypatch):
    install_client(monkeypatch, lambda r: httpx.Response(200, content=b' ' * (2 * 1024 * 1024 + 1)))
    with pytest.raises(collectors.SourceError, match='过大'):
        collectors.search_source('pixiv', ['風景'], 1)


def test_pixiv_request_budget_preserves_first_work(monkeypatch):
    import pixiv_collector
    monkeypatch.setattr(pixiv_collector, 'MAX_REQUESTS', 2)
    requests, warnings = [], []
    def respond(request):
        requests.append(request)
        if '/search/' in request.url.path:
            return reply({'illustManga': {'data': [{'id': '12345'}, {'id': '23456'}], 'total': 2}})
        return reply(artwork())
    install_client(monkeypatch, respond)
    items = collectors.search_source('pixiv', ['風景'], 2, {'warnings': warnings})
    assert len(requests) == 2 and len(items) == 1 and any('上限' in w for w in warnings)


def test_pixiv_optional_cookie_file_is_scoped_and_never_persisted(monkeypatch, tmp_path):
    cookie_path = tmp_path / 'cookies.txt'
    cookie_path.write_text('# Netscape HTTP Cookie File\n.pixiv.net\tTRUE\t/\tTRUE\t0\tPHPSESSID\tfixture-only\n.evil.test\tTRUE\t/\tFALSE\t0\tother\tnever-send\n')
    requests = []
    install_client(monkeypatch, lambda r: requests.append(r) or reply(artwork()))
    items = collectors.search_source('pixiv', [], 1, {'pixiv_cookies': str(cookie_path), 'source_urls': ['https://pixiv.net/artworks/12345']})
    assert len(items) == 1 and 'fixture-only' in requests[0].headers['cookie']
    assert 'never-send' not in requests[0].headers['cookie']
    monkeypatch.setattr(app, 'DATA', tmp_path / 'jobs')
    body = app.NewJob(brief='风景', sources=['pixiv'], ai_mode='none', eagle_import=False, pixiv_cookies=str(cookie_path))
    job = app.make_job(body)
    assert str(cookie_path) not in json.dumps(job) and 'fixture-only' not in json.dumps(job)


def test_pixiv_real_job_chain_keeps_referer_source_and_author(monkeypatch, tmp_path):
    output = io.BytesIO(); Image.new('RGB', (640, 480), '#234567').save(output, 'PNG')
    requests = []
    def respond(request):
        requests.append(request)
        if request.url.host == 'www.pixiv.net':
            return reply(artwork())
        assert request.url.host == 'i.pximg.net'
        assert request.headers['referer'] == 'https://www.pixiv.net/artworks/12345'
        assert 'cookie' not in request.headers
        return httpx.Response(200, content=output.getvalue())
    install_client(monkeypatch, respond)
    monkeypatch.setattr(app, 'DATA', tmp_path)
    monkeypatch.setattr(app, 'check_public_url', lambda url: None)
    body = app.NewJob(brief='风景', sources=['pixiv'], source_urls=['https://pixiv.net/artworks/12345'],
                      ai_mode='none', eagle_import=False, limit=1)
    result = app.execute_job(app.make_job(body)['id'], body)
    assert result['status'] == 'complete' and len(result['items']) == 1 and len(requests) == 2
    item = result['items'][0]
    assert item['source'] == 'pixiv' and item['author_url'] == 'https://www.pixiv.net/users/77'
    assert item['seed_url'] == item['source_url'] and item['width'] == 640
    assert result['ai_request_count'] == 0 and result['eagle']['status'] == 'disabled'


def test_pixiv_bad_page_does_not_consume_image_limit(monkeypatch):
    def respond(request):
        if request.url.path.endswith('/pages'):
            return reply([{'urls': {'original': 'https://evil.test/image.png'}},
                          {'urls': {'original': asset(page=1)}, 'width': 640, 'height': 480}])
        return reply(artwork(pages=2))
    install_client(monkeypatch, respond)
    result = collectors.search_source('pixiv', [], 1, {'source_urls': ['https://pixiv.net/artworks/12345']})
    assert len(result) == 1 and result[0].image_url == asset(page=1)


def test_pixiv_cli_run_accepts_login_file(monkeypatch):
    import sys
    import reference_cli
    captured = []
    monkeypatch.setattr(app, 'make_job', lambda body: captured.append(body) or {'id': 'ab' * 16})
    monkeypatch.setattr(app, 'execute_job', lambda *args: {'id': 'ab' * 16, 'status': 'complete', 'items': []})
    monkeypatch.setattr(sys, 'argv', ['reference_cli.py', 'run', '--brief', '风景插画', '--source', 'pixiv',
        '--source-url', 'https://pixiv.net/artworks/12345', '--ai', 'none', '--pixiv-cookies', '/fixture/cookies.txt', '--no-eagle'])
    assert reference_cli.main() == 0
    assert captured[0].pixiv_cookies == '/fixture/cookies.txt'


def test_pixiv_mcp_supports_six_sources():
    import asyncio
    import reference_mcp
    async def check():
        captured = []
        def respond(request):
            captured.append(json.loads(request.content))
            return httpx.Response(200, json={'id': 'ab' * 16, 'status': 'queued', 'query': {}, 'external': {}})
        hub = reference_mcp.ReferenceHubClient(transport=httpx.MockTransport(respond))
        await reference_mcp.create_server(hub).call_tool('visual_search_references', {
            'text': '风景', 'targets': ['external'], 'sources': list(app.SOURCES), 'ai_mode': 'none'})
        assert captured and captured[0]['sources'] == list(app.SOURCES)
    asyncio.run(check())


def test_pixiv_visual_worker_forwards_cookie_and_keeps_public_result_clean(monkeypatch, tmp_path):
    from unittest.mock import Mock
    monkeypatch.setattr(app, 'DATA', tmp_path / 'jobs')
    monkeypatch.setattr(app, 'VISUAL_ROOT', tmp_path / 'visual-searches')
    monkeypatch.setattr(app, 'VISUAL_RESULTS', {})
    monkeypatch.setattr(app, 'VISUAL_CONTEXT', {})
    monkeypatch.setattr(app, 'VISUAL_QUEUE', Mock())
    captured = []
    def execute(job_id, request):
        captured.append(request)
        job = app.read_job(job_id); job['status'] = 'complete'; app.write_job(job)
        return job
    monkeypatch.setattr(app, 'execute_job', execute)
    response = app.visual_search(app.VisualSearchRequest(
        text='风景', sources=['pixiv'], targets=['external'], source_urls=['https://pixiv.net/artworks/12345'],
        ai_mode='none', pixiv_cookies='/fixture/private-cookies.txt'))
    app._run_external_visual_search(response['id'])
    assert captured[0].pixiv_cookies == '/fixture/private-cookies.txt'
    result = app.get_visual_search(response['id'])
    assert 'private-cookies' not in json.dumps(result)
    app.retry_external_visual_search(response['id'], app.VisualExternalRetry(pixiv_cookies='/fixture/new-cookies.txt'))
    assert app.VISUAL_CONTEXT[response['id']]['body'].pixiv_cookies == '/fixture/new-cookies.txt'
    assert 'new-cookies' not in json.dumps(app.get_visual_search(response['id']))


def test_pixiv_preview_fallback_is_explicit(monkeypatch):
    regular = 'https://i.pximg.net/img-master/img/2026/01/01/00/00/00/12345_p0_master1200.jpg'
    install_client(monkeypatch, lambda r: reply(artwork(urls={'regular': regular})))
    items = collectors.search_source('pixiv', [], 1, {'source_urls': ['https://pixiv.net/artworks/12345']})
    assert items[0].image_url == regular and '预览图' in items[0].title


def test_pixiv_bad_cookie_file_does_not_reach_network(monkeypatch, tmp_path):
    path = tmp_path / 'cookies.txt'; path.write_text('not a cookie export')
    install_client(monkeypatch, lambda r: pytest.fail('bad login file should not make requests'))
    with pytest.raises(collectors.SourceError, match='登录态文件'):
        collectors.search_source('pixiv', ['風景'], 1, {'pixiv_cookies': str(path)})


def test_pixiv_timeout_after_first_work_retains_it(monkeypatch):
    paths, warnings = [], []
    def respond(request):
        paths.append(request.url.path)
        if len(paths) == 1:
            return reply(artwork())
        raise httpx.ReadTimeout('private network detail', request=request)
    install_client(monkeypatch, respond)
    items = collectors.search_source('pixiv', [], 2, {'warnings': warnings, 'source_urls': [
        'https://pixiv.net/artworks/12345', 'https://pixiv.net/artworks/23456']})
    assert len(items) == 1 and len(paths) == 2 and '超时' in warnings[-1]
    assert 'private network detail' not in warnings[-1]


@pytest.mark.parametrize('section,expected', [('illustrations', '12345'), ('manga', '23456')])
def test_pixiv_author_section_does_not_expand_scope(monkeypatch, section, expected):
    paths = []
    def respond(request):
        paths.append(request.url.path)
        if request.url.path.endswith('/profile/all'):
            return reply({'illusts': {'12345': None}, 'manga': {'23456': None}})
        assert request.url.path.endswith('/' + expected)
        return reply(artwork(expected))
    install_client(monkeypatch, respond)
    items = collectors.search_source('pixiv', [], 5, {'source_urls': [f'https://pixiv.net/users/77/{section}']})
    assert len(items) == 1 and len(paths) == 2
    assert items[0].seed_url == f'https://www.pixiv.net/users/77/{section}'


@pytest.mark.parametrize('status', [401, 403, 429, 500])
def test_pixiv_download_block_stops_source_and_keeps_other_sources(monkeypatch, tmp_path, status):
    monkeypatch.setattr(app, 'DATA', tmp_path)
    monkeypatch.setattr(app, 'check_public_url', lambda url: None)
    def candidates(source, *args):
        return ([collectors.Candidate('pixiv', '风景', asset(page=i), 'https://www.pixiv.net/artworks/12345') for i in range(3)]
                if source == 'pixiv' else [collectors.Candidate('artstation', '其他来源', 'https://cdna.artstation.com/other.png', 'https://www.artstation.com/artwork/abc')])
    monkeypatch.setattr(collectors, 'search_source', candidates)
    requests = []
    def respond(request):
        requests.append(request)
        if '_p1' in request.url.path:
            return httpx.Response(status)
        assert '_p2' not in request.url.path
        output = io.BytesIO(); Image.new('RGB', (640, 480) if '_p0' in request.url.path else (480, 640), '#345678').save(output, 'PNG')
        return httpx.Response(200, content=output.getvalue())
    install_client(monkeypatch, respond)
    body = app.NewJob(brief='插画风景', sources=['pixiv', 'artstation'], limit=5, ai_mode='none', eagle_import=False)
    result = app.execute_job(app.make_job(body)['id'], body)
    assert len(requests) == 3 and len(result['items']) == 2 and result['status'] == 'partial'
    source = result['source_results']['pixiv']
    assert source['status'] == 'partial' and source['download_failed'] == 1 and source['download_skipped'] == 1
    assert source['download_succeeded'] == 1 and '停止' in source['message']
    assert result['source_results']['artstation']['downloaded'] == 1


@pytest.mark.parametrize('tool,arguments', [
    ('search_references', {'brief': '风景', 'sources': ['pixiv'], 'ai_mode': 'none', 'eagle_import': False}),
    ('visual_search_references', {'text': '风景', 'sources': ['pixiv'], 'targets': ['external'], 'ai_mode': 'none'}),
    ('retry_visual_external', {'search_id': 'ab' * 16, 'sources': ['pixiv'], 'ai_mode': 'none'}),
])
def test_pixiv_mcp_forwards_optional_login_file(tool, arguments):
    import asyncio
    import reference_mcp
    async def check():
        captured = []
        def respond(request):
            payload = json.loads(request.content); captured.append(payload)
            return httpx.Response(200, json={'id': 'ab' * 16, 'status': 'queued', 'query': {}, 'external': {}})
        server = reference_mcp.create_server(reference_mcp.ReferenceHubClient(transport=httpx.MockTransport(respond)))
        result = await server.call_tool(tool, {**arguments, 'pixiv_cookies': '/fixture/private-cookies.txt'})
        assert captured[0].get('pixiv_cookies') == '/fixture/private-cookies.txt'
        assert 'private-cookies' not in str(result)
    asyncio.run(check())
