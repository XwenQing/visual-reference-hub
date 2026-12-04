"""Weibo external-source contracts, using synthetic media and HTTP responses."""
import io
from pathlib import Path
import re
import subprocess
import threading
from unittest.mock import Mock

import httpx
from fastapi.testclient import TestClient
from PIL import Image
import pytest

import app
import collectors
from source_discovery import parse_source_link

POST = 'https://weibo.com/123456/AbC123'
ROOT = Path(__file__).resolve().parents[1]


def image_bytes():
    data = io.BytesIO()
    Image.new('RGB', (480, 360), '#f6b247').save(data, 'PNG')
    return data.getvalue()


def mock_http(monkeypatch, respond):
    original = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: original(
        transport=httpx.MockTransport(respond), **kwargs))


def test_status_and_capabilities_expose_weibo(monkeypatch):
    import ai_engine
    import api_settings
    monkeypatch.setattr(ai_engine, 'ai_status', lambda: {})
    monkeypatch.setattr(app, 'eagle_status', lambda: {})
    monkeypatch.setattr(api_settings, 'public_config', lambda: {'available': False, 'model': ''})
    monkeypatch.delenv('HUABAN_BROWSER_CDP_PORT', raising=False)
    import social_collectors
    monkeypatch.setattr(social_collectors, 'service_status', lambda: {})
    with TestClient(app.app) as client:
        status = client.get('/api/status')
        assert status.status_code == 200
        assert next(x for x in status.json()['sources'] if x['id'] == 'weibo') == {
            'id': 'weibo', 'label': '微博',
            'detail': '公开微博帖子链接或画师日更导入；自动携带 Referer 下载原图'}
        response = client.get('/api/source-capabilities')
        assert response.status_code == 200
        capability = response.json()['weibo']
        assert capability['supports_keywords'] is False
        assert capability['supports_source_urls'] is True
        assert capability['note'] == '支持微博公开帖子链接或画师日更浏览器采集导入；不支持匿名全站关键词搜图'


@pytest.mark.parametrize('url,kind,canonical', [
    (POST, 'work', POST),
    ('http://www.weibo.com/123456/123456789?x=1', 'work', 'https://weibo.com/123456/123456789'),
    ('https://weibo.com/u/123456', 'author', 'https://weibo.com/u/123456'),
    ('https://m.weibo.cn/detail/123456789', 'work', 'https://m.weibo.cn/detail/123456789'),
    ('https://m.weibo.cn/status/123456789?x=1', 'work', 'https://m.weibo.cn/detail/123456789'),
    ('https://weibo.cn/123456/AbC123', 'work', POST),
])
def test_weibo_links_are_classified_and_canonicalized(url, kind, canonical):
    link = parse_source_link(url)
    assert (link.source, link.kind, link.url) == ('weibo', kind, canonical)
    assert collectors.source_url_type(url) == 'weibo'
    assert app.NewJob(brief='参考', sources=['weibo'], source_urls=[url], ai_mode='none').source_urls == [canonical]
    assert app.VisualSearchRequest(text='参考', targets=['external'], sources=['weibo'],
                                   source_urls=[url], ai_mode='none').sources == ['weibo']


@pytest.mark.parametrize('url', [
    'https://weibo.com.evil.test/123/AbC', 'https://evil.weibo.com/123/AbC',
    'https://user:pass@weibo.com/123/AbC', 'https://weibo.com:444/123/AbC',
    'https://weibo.com/search', 'https://m.weibo.cn/status/123/extra',
    'https://weibo.com/123/AbC%2Fextra',
])
def test_unsupported_weibo_links_are_rejected(url):
    assert parse_source_link(url) is None


@pytest.mark.parametrize('source,host,referer', [
    ('weibo', 'wx1.sinaimg.cn', 'https://weibo.com/'),
    ('artstation', 'wx2.sinaimg.cn', 'https://weibo.com/'),
    ('weibo', 'images.example.org', 'https://weibo.com/'),
    ('artstation', 'sinaimg.cn.evil.test', 'https://artstation.com/artwork/example'),
])
def test_download_referer_policy(monkeypatch, tmp_path, source, host, referer):
    monkeypatch.setattr(app, 'check_public_url', lambda url: None)
    requests = []
    candidate = collectors.Candidate(source, '参考', f'https://{host}/original.png',
                                      'https://artstation.com/artwork/example')
    with httpx.Client(transport=httpx.MockTransport(lambda request: requests.append(request) or
                      httpx.Response(200, content=image_bytes()))) as client:
        result = app.download_image(candidate, tmp_path, client)
    assert requests[0].headers['Referer'] == referer
    assert Path(result['local_path']).is_file()


def test_keyword_only_weibo_is_actionable_without_network(monkeypatch):
    monkeypatch.setattr(httpx, 'Client', Mock(side_effect=AssertionError('Unexpected HTTP')))
    with pytest.raises(collectors.SourceError) as caught:
        collectors.search_source('weibo', ['插画'], 3)
    assert str(caught.value) == '微博不支持匿名全站关键词搜图，请粘贴微博公开帖子链接，或通过「画师日更」从已登录浏览器导出。'


def post_payload(**extra):
    return {'ok': 1, 'data': {'id': '123456789', 'bid': 'AbC123', 'text': '<b>插画</b>',
            'user': {'id': 123456, 'screen_name': 'Artist'},
            'pics': [{'large': {'url': 'https://wx1.sinaimg.cn/large/original.png'}},
                     {'large': {'url': 'https://evil.test/avatar.png'}}], **extra}}


def test_public_post_preserves_original_and_provenance(monkeypatch):
    requests = []
    mock_http(monkeypatch, lambda request: requests.append(request) or httpx.Response(200, json=post_payload()))
    result = collectors.search_source('weibo', [], 3, {'source_urls': [POST]})
    assert len(result) == 1
    item = result[0]
    assert (item.source, item.source_url, item.seed_url, item.author) == ('weibo', POST, POST, 'Artist')
    assert item.author_url == 'https://weibo.com/u/123456'
    assert item.image_url == 'https://wx1.sinaimg.cn/large/original.png'
    assert requests[0].url.host == 'm.weibo.cn'
    assert requests[0].url.params['id'] == 'AbC123'
    assert requests[0].headers['Referer'] == 'https://weibo.com/'


@pytest.mark.parametrize('response', [
    httpx.Response(403), httpx.Response(429), httpx.Response(302, headers={'location': 'https://weibo.com/login'}),
    httpx.Response(200, text='<html>login</html>'), httpx.Response(200, json={'ok': 0}),
    httpx.Response(200, json=post_payload(id='other', bid='other')),
])
def test_restricted_posts_raise_source_error_without_retry(monkeypatch, response):
    requests = []
    mock_http(monkeypatch, lambda request: requests.append(request) or response)
    with pytest.raises(collectors.SourceError, match='微博'):
        collectors.search_source('weibo', [], 3, {'source_urls': [POST, 'https://m.weibo.cn/detail/987']})
    assert len(requests) == 1


def test_author_profile_reports_browser_import(monkeypatch):
    mock_http(monkeypatch, lambda request: pytest.fail('Profile must not be fetched anonymously'))
    with pytest.raises(collectors.SourceError, match='画师日更'):
        collectors.search_source('weibo', [], 3, {'source_urls': ['https://weibo.com/u/123456']})


def test_batched_posts_read_once_and_drain_pending(monkeypatch):
    requests = []
    pics = [{'large': {'url': f'https://wx1.sinaimg.cn/large/{i}.png'}} for i in range(3)]
    mock_http(monkeypatch, lambda request: requests.append(request) or httpx.Response(200, json=post_payload(pics=pics)))
    state = {}
    settings = {'source_urls': [POST], 'continuation': state}
    items = [collectors.search_source('weibo', [], 1, settings)[0] for _ in range(3)]
    assert len({item.image_url for item in items}) == 3
    assert len(requests) == 1
    assert state['exhausted'] is True
    assert collectors.search_source('weibo', [], 1, settings) == []


def test_weibo_keyword_failure_does_not_stop_other_job_sources(monkeypatch, tmp_path):
    monkeypatch.setattr(app, 'DATA', tmp_path)
    monkeypatch.setattr(app, 'check_public_url', lambda url: None)
    monkeypatch.setattr(collectors, '_search_artstation', lambda *args: [
        collectors.Candidate('artstation', '参考', 'https://images.example.org/art.png',
                             'https://www.artstation.com/artwork/example')])
    mock_http(monkeypatch, lambda request: httpx.Response(200, content=image_bytes()))
    body = app.NewJob(brief='插画参考', sources=['weibo', 'artstation'], ai_mode='none', eagle_import=False, limit=2)
    result = app.execute_job(app.make_job(body)['id'], body)
    assert result['source_results']['weibo']['status'] == 'failed'
    assert '不支持匿名全站关键词搜图' in result['source_results']['weibo']['message']
    assert result['source_results']['artstation']['downloaded'] == 1
    assert result['items'][0]['source'] == 'artstation'


def test_frontend_weibo_option_and_url_classification():
    html = (ROOT / 'static/index.html').read_text()
    assert 'name="sources" value="weibo"' in html
    assert '公开帖 · 带 Referer' in html
    source = (ROOT / 'static/app.js').read_text()
    functions = [re.search(r'^  function ' + name + r'\(.*?^  }', source, re.M | re.S).group(0)
                 for name in ['normalizeSourceUrl', 'classifySourceUrl']]
    script = "const assert = require('node:assert/strict'); const string = value => String(value);\n"
    script += '\n'.join(functions)
    script += "\nfor (const url of ['https://weibo.com/123/AbC', 'https://m.weibo.cn/status/123', 'https://weibo.cn/123/AbC']) assert.equal(classifySourceUrl(url), 'weibo');"
    script += "\nassert.equal(classifySourceUrl('https://weibo.com.evil.test/123/AbC'), '');"
    result = subprocess.run(['node'], input=script, capture_output=True, text=True, encoding='utf-8')
    assert result.returncode == 0, result.stderr


def test_download_redirect_rechecks_weibo_cdn_referer(monkeypatch, tmp_path):
    checked, requests = [], []
    monkeypatch.setattr(app, 'check_public_url', lambda url: checked.append(url))
    def respond(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(302, headers={'location': 'https://wx1.sinaimg.cn/original.png'})
        return httpx.Response(200, content=image_bytes())
    candidate = collectors.Candidate('artstation', '参考', 'https://images.example.org/redirect',
                                      'https://www.artstation.com/artwork/example')
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        app.download_image(candidate, tmp_path, client)
    assert checked == [str(request.url) for request in requests]
    assert requests[1].headers['Referer'] == 'https://weibo.com/'


def test_metadata_size_is_bounded(monkeypatch):
    mock_http(monkeypatch, lambda request: httpx.Response(200, content=b'x' * (2 * 1024 * 1024 + 1)))
    with pytest.raises(collectors.SourceError, match='大小限制'):
        collectors.search_source('weibo', [], 1, {'source_urls': [POST]})


def test_cancelled_weibo_does_not_send_requests(monkeypatch):
    event = threading.Event()
    event.set()
    mock_http(monkeypatch, lambda request: pytest.fail('Cancelled source requested HTTP'))
    with pytest.raises(InterruptedError):
        collectors.search_source('weibo', [], 1, {'source_urls': [POST], 'cancel_event': event})


def test_later_restriction_retains_earlier_images(monkeypatch):
    calls, warnings = [], []
    def respond(request):
        calls.append(request)
        return httpx.Response(200, json=post_payload()) if len(calls) == 1 else httpx.Response(403)
    mock_http(monkeypatch, respond)
    result = collectors.search_source('weibo', [], 3, {
        'source_urls': [POST, 'https://m.weibo.cn/status/987'], 'warnings': warnings})
    assert len(result) == 1 and result[0].source_url == POST
    assert len(warnings) == 1 and '访问受限' in warnings[0]
