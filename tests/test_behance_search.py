import json
import time

import httpx
import pytest

import collectors
from collectors import SourceError, search_source


PROJECT = {"__typename": "Project", "id": 123, "name": "包装 Brand", "url": "https://www.behance.net/gallery/123/Brand", "owners": [{"displayName": "Designer"}], "covers": {"size_404": {"url": "https://mir-s3-cdn-cf.behance.net/projects/404/cover.jpg"}}}
IMAGE = {"__typename": "ImageModule", "imageSizes": {"size_original": {"url": "https://mir-s3-cdn-cf.behance.net/project_modules/source/image.jpg", "width": 2000, "height": 1000}}}


def client_for(monkeypatch, handler):
    original = httpx.Client
    monkeypatch.setattr(collectors.httpx, 'Client', lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs))


def search_payload(projects=None):
    return {"data": {"search": {"nodes": projects if projects is not None else [PROJECT], "pageInfo": {"hasNextPage": False}}}}


def detail_payload(modules=None, **updates):
    return {"data": {"project": {**PROJECT, 'matureAccess': 'allowed', 'allModules': modules if modules is not None else [IMAGE], **updates}}}


def test_keywords_use_anonymous_session_and_preserve_original_image_source(monkeypatch):
    requests = []
    def respond(request):
        requests.append(request)
        body = json.loads(request.content)
        if 'ReferenceSearch' in body['query']:
            assert body['variables'] == {'term': '包装', 'first': 6, 'after': None}
            assert request.headers['x-bcp'] in request.headers['cookie']
            assert request.headers['referer'].endswith('search=%E5%8C%85%E8%A3%85')
            return httpx.Response(200, json=search_payload())
        assert 'project(id: 123)' in body['query']
        return httpx.Response(200, json=detail_payload([{'__typename': 'VideoModule'}, IMAGE, {'__typename': 'TextModule'}]))
    client_for(monkeypatch, respond)
    items = search_source('behance', ['包装'], 3)
    assert len(requests) == 2 and all(r.method == 'POST' for r in requests)
    assert all(r.url == 'https://www.behance.net/v3/graphql' for r in requests)
    assert len(items) == 1
    item = items[0]
    assert item.source_url == PROJECT['url'] and item.author == 'Designer'
    assert item.title == '包装 Brand' and item.image_url.endswith('/source/image.jpg')
    assert (item.width, item.height) == (2000, 1000)


def test_explicit_project_links_take_priority_over_keywords(monkeypatch):
    monkeypatch.setattr(collectors, '_search_behance_keywords', lambda *args: pytest.fail('keyword search called'))
    monkeypatch.setattr(collectors.subprocess, 'run', lambda *a, **k: type('Response', (), {'stdout': json.dumps([[3, IMAGE['imageSizes']['size_original']['url'], {'title': 'Explicit', 'extension': 'jpg'}]])})())
    items = search_source('behance', ['unused'], 1, {'source_urls': [PROJECT['url']]})
    assert items[0].title == 'Explicit' and items[0].source_url == PROJECT['url']


@pytest.mark.parametrize('status', [401, 403, 429, 500])
def test_search_blocks_stop_without_retry(monkeypatch, status):
    calls = []
    client_for(monkeypatch, lambda request: calls.append(request) or httpx.Response(status))
    with pytest.raises(SourceError):
        search_source('behance', ['one', 'two'], 3)
    assert len(calls) == 1


@pytest.mark.parametrize('payload', [{'errors': [{'message': 'private upstream text'}]}, {'data': {}}, {'data': {'search': {'nodes': 'invalid'}}}, []])
def test_malformed_search_is_not_reported_as_success(monkeypatch, payload):
    client_for(monkeypatch, lambda request: httpx.Response(200, json=payload))
    with pytest.raises(SourceError) as exc:
        search_source('behance', ['one'], 3)
    assert 'private upstream text' not in str(exc.value)


def test_cover_fallback_is_labelled_and_details_stop_after_block(monkeypatch):
    second = {**PROJECT, 'id': 124, 'url': 'https://www.behance.net/gallery/124/Brand', 'covers': {'size_404': {'url': 'https://mir-s3-cdn-cf.behance.net/projects/404/second.jpg'}}}
    calls = []
    def respond(request):
        calls.append(request)
        if 'ReferenceSearch' in json.loads(request.content)['query']:
            return httpx.Response(200, json=search_payload([PROJECT, second]))
        return httpx.Response(403)
    client_for(monkeypatch, respond)
    warnings = []
    items = search_source('behance', ['one'], 2, {'warnings': warnings})
    assert len(calls) == 2 and len(items) == 2
    assert all(item.title.endswith('（作品封面）') for item in items)
    assert len(warnings) == 1 and '封面' in warnings[0]


@pytest.mark.parametrize('access', ['logged-out', 'restricted-safe', 'blocked'])
def test_restricted_project_is_not_imported_even_as_cover(monkeypatch, access):
    client_for(monkeypatch, lambda request: httpx.Response(200, json=search_payload() if 'ReferenceSearch' in json.loads(request.content)['query'] else detail_payload(matureAccess=access)))
    with pytest.raises(SourceError, match='没有找到'):
        search_source('behance', ['one'], 3)


def test_search_rejects_unrelated_urls_ids_users_and_duplicates():
    nodes = [PROJECT, {**PROJECT, '__typename': 'User'}, {**PROJECT, 'id': True}, {**PROJECT, 'id': '123) { fake'}, {**PROJECT, 'url': 'https://evil.test/gallery/123/Brand'}, {**PROJECT, 'id': 999}, {**PROJECT, 'url': 'https://www.behance.net/search/projects'}]
    assert collectors._behance_projects(search_payload(nodes)) == [PROJECT]


def test_image_selection_prefers_original_and_fits_download_pixel_limit():
    module = {'__typename': 'ImageModule', 'imageSizes': {**IMAGE['imageSizes'], 'size_max_3840': {'url': 'https://cdn.example/max.jpg', 'width': 3840, 'height': 2160}}}
    project = {**PROJECT, 'allModules': [module, {'__typename': 'VideoModule'}, {'__typename': 'AvatarModule'}]}
    assert collectors._behance_project_images(project, 3)[0].image_url == IMAGE['imageSizes']['size_original']['url']
    module['imageSizes']['size_original']['width'] = 8000
    module['imageSizes']['size_original']['height'] = 8000
    item = collectors._behance_project_images(project, 3)[0]
    assert item.image_url.endswith('/max.jpg') and (item.width, item.height) == (3840, 2160)


def test_deadline_stops_before_network(monkeypatch):
    client_for(monkeypatch, lambda request: pytest.fail('network attempted'))
    with httpx.Client() as client, pytest.raises(SourceError, match='时间上限'):
        collectors._behance_request_json(client, {'deadline': time.monotonic()-1, 'timeout': 3}, 'https://www.behance.net/v3/graphql')


def test_response_size_is_bounded(monkeypatch):
    client_for(monkeypatch, lambda request: httpx.Response(200, content=b'x' * 2_000_001))
    with pytest.raises(SourceError, match='过大'):
        search_source('behance', ['one'], 1)


def test_three_query_limit_and_duplicate_project_details(monkeypatch):
    terms = []
    details = []
    def respond(request):
        body = json.loads(request.content)
        if 'ReferenceSearch' in body['query']:
            terms.append(body['variables']['term'])
            return httpx.Response(200, json=search_payload())
        details.append(request)
        return httpx.Response(200, json=detail_payload())
    client_for(monkeypatch, respond)
    items = search_source('behance', ['one', 'two', 'three', 'four'], 9)
    assert terms == ['one', 'two', 'three'] and len(details) == 1 and len(items) == 1


@pytest.mark.parametrize('status', [403, 429])
def test_detail_block_stops_later_keyword_requests(monkeypatch, status):
    calls = []
    def respond(request):
        body = json.loads(request.content)
        calls.append('search' if 'ReferenceSearch' in body['query'] else 'detail')
        return httpx.Response(200, json=search_payload()) if calls[-1] == 'search' else httpx.Response(status)
    client_for(monkeypatch, respond)
    warnings = []
    items = search_source('behance', ['one', 'two'], 6, {'warnings': warnings})
    assert calls == ['search', 'detail'] and len(items) == 1
    assert ('HTTP 403' if status == 403 else '频率') in warnings[0]
