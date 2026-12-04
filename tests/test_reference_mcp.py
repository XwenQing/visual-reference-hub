"""HTTP forwarding and tool schemas; no live collection, model use or Eagle writes."""
import asyncio
import json

import httpx
import pytest

pytest.importorskip("mcp", reason="Optional MCP bridge: install requirements-mcp.txt to run these tests")

import reference_mcp
from reference_mcp import BridgeError, ReferenceHubClient, create_server, validate_base_url


JOB_ID = "ab" * 16
SOURCE_URL = "https://x.com/Designer/status/123456789"


def run(awaitable):
    return asyncio.run(awaitable)


def client(handler):
    return ReferenceHubClient(transport=httpx.MockTransport(handler))


def job(**values):
    return {"id": JOB_ID, "brief": "咖啡包装参考", "status": "queued", "sources": ["pinterest", "x"],
            "limit": 24, "ai_mode": "api", "created_at": "2026-10-09T10:00:00", "updated_at": "2026-10-09T10:00:00",
            "items": [], "warnings": [], "progress": {"done": 0, "total": 24}, "eagle": {"status": "waiting"}, **values}


def item(number=0):
    return {"id": str(number), "title": "原始图片", "source": "x", "source_url": SOURCE_URL,
            "local_path": "/private/model-key", "image_url": "https://cdn.example.org/signed-image.jpg",
            "local_url": f"/api/jobs/{JOB_ID}/files/images/image{number}.jpg",
            "thumbnail_url": f"/api/jobs/{JOB_ID}/files/thumbnails/image{number}.jpg", "width": 400, "height": 300,
            "category": "版式", "reason": "适合作为留白参考", "tags": ["留白"], "palette": ["#FFFFFF"],
            "score": 87, "analysis_status": "complete", "starred": True,
            "duplicate_sources": [{"source": "pinterest", "source_url": "https://pinterest.com/pin/123"}]}


@pytest.mark.parametrize("value, expected", [
    ("http://127.0.0.1:8766", "http://127.0.0.1:8766"),
    ("http://localhost:8766/", "http://127.0.0.1:8766"),
    ("http://127.42.0.1:9000", "http://127.42.0.1:9000"),
    ("https://[::1]:8766", "https://[::1]:8766"),
])
def test_loopback_origin_is_normalized_without_dns(value, expected):
    assert validate_base_url(value) == expected


@pytest.mark.parametrize("value", [
    "https://example.com", "http://192.168.1.5:8766", "http://0.0.0.0:8766", "file:///tmp/config",
    "http://127.0.0.1:8766/api", "http://user:password@127.0.0.1:8766", "http://@localhost:8766",
    "http://127.0.0.1:8766?token=private", "http://127.0.0.1:8766?", "http://127.0.0.1:8766#",
    "http://127.0.0.1:8766#frag", "http://127.0.0.1:99999", "http://127.0.0.1:0", "http://localhost.evil.test",
    "http://127.0.0.1%2eevil.test", "http://[::ffff:127.0.0.1]:8766", "http://2130706433:8766",
    " http://127.0.0.1:8766", "http://127.0.0.1:\n8766", None,
])
def test_reject_non_loopback_and_ambiguous_origins(value):
    with pytest.raises(BridgeError, match="本机 HTTP"):
        validate_base_url(value)


@pytest.mark.parametrize("value", ["../settings/ai", JOB_ID + "/cancel", "A" * 32, "a" * 31,
                                   JOB_ID + "?api_key=private", "%2e%2e", "", None])
def test_reject_task_path_injection_without_http(value):
    requests = []
    hub = client(lambda request: requests.append(request) or httpx.Response(200, json=job()))
    with pytest.raises(BridgeError, match="任务 ID"):
        run(hub.get_job(value))
    assert not requests


@pytest.mark.parametrize("value", ["../../settings", "FOO?token=x", "FOO%2fBAR", "", "X" * 101, None])
def test_reject_eagle_path_injection_without_http(value):
    requests = []
    hub = client(lambda request: requests.append(request) or httpx.Response(200, json={}))
    with pytest.raises(BridgeError, match="合集 ID"):
        run(hub.get_eagle_collection(value))
    assert not requests


def test_sdk_registers_only_fixed_tools_with_explicit_side_effects():
    tools = {tool.name: tool for tool in run(create_server().list_tools())}
    assert set(tools) == {"get_status", "search_references", "list_jobs", "get_job", "cancel_job",
                         "list_eagle_collections", "get_eagle_collection", "search_eagle_items", "import_to_eagle", "get_export_links",
                         "upload_reference_image", "visual_search_references", "get_visual_search", "retry_visual_external", "import_visual_to_eagle",
                         "set_visual_feedback", "cancel_visual_search", "get_platform_status", "run_download_preflight",
                         "start_platform_login", "poll_platform_login", "get_xhs_service_status", "manage_xhs_service", "get_setup_verify"}
    assert tools["get_status"].annotations.readOnlyHint is True
    assert tools["search_references"].annotations.openWorldHint is True
    assert tools["search_references"].annotations.readOnlyHint is False
    assert tools["search_references"].annotations.idempotentHint is False
    assert tools["cancel_job"].annotations.destructiveHint is True
    assert tools["import_to_eagle"].annotations.readOnlyHint is False
    eagle_search = tools["search_eagle_items"]
    assert eagle_search.annotations.readOnlyHint is True
    assert eagle_search.annotations.destructiveHint is False
    assert eagle_search.annotations.idempotentHint is True
    assert eagle_search.annotations.openWorldHint is False
    search_properties = eagle_search.inputSchema["properties"]
    assert search_properties["query"]["maxLength"] == 200
    assert search_properties["limit"]["default"] == 60 and search_properties["limit"]["maximum"] == 200
    assert search_properties["library_key"]["default"] == ""
    detail_properties = tools["get_eagle_collection"].inputSchema["properties"]
    assert detail_properties["library_key"]["default"] == "" and detail_properties["library_key"]["maxLength"] == 100
    properties = tools["search_references"].inputSchema["properties"]
    assert properties["ai_mode"]["default"] == "api"
    assert properties["eagle_import"]["default"] is True
    assert "pinterest_cookies" not in properties
    assert "api_key" not in properties
    assert "可选 Behance" in properties["source_urls"]["description"]
    assert "不填则按关键词搜索" in properties["source_urls"]["description"]
    assert "模型用量" in tools["search_references"].description
    assert tools["upload_reference_image"].annotations.openWorldHint is False
    assert tools["upload_reference_image"].annotations.readOnlyHint is False
    assert tools["get_visual_search"].annotations.readOnlyHint is True
    assert tools["retry_visual_external"].annotations.openWorldHint is True
    assert tools["import_visual_to_eagle"].inputSchema['properties']['result_ids']['minItems'] == 1
    assert tools["import_visual_to_eagle"].inputSchema['properties']['result_ids']['maxItems'] == 600
    image_schema = tools['visual_search_references'].inputSchema['properties']['images']['anyOf'][0]
    assert image_schema['minItems'] == 1 and image_schema['maxItems'] == 4
    entry_schema = tools['visual_search_references'].inputSchema['$defs']['VisualReferenceImage']
    assert entry_schema['required'] == ['image_id'] and entry_schema['additionalProperties'] is False
    assert entry_schema['properties']['image_id']['pattern'] == '^[a-f0-9]{32}$'
    assert entry_schema['properties']['role']['enum'] == ['positive', 'negative']
    assert tools['set_visual_feedback'].annotations.readOnlyHint is False
    assert tools['set_visual_feedback'].annotations.openWorldHint is False
    for tool_name in ('search_references', 'visual_search_references', 'retry_visual_external'):
        schema = tools[tool_name].inputSchema
        assert schema['properties']['precision']['default'] is None
        assert schema['properties']['discover_following']['default'] is None
        assert 'source_urls' in schema['properties'] and 'max_following_authors' in schema['properties']
        assert schema['$defs']['PrecisionSettings']['properties']['min_score']['maximum'] == 100


def visual_result(**values):
    return {'id': JOB_ID, 'status': 'queued', 'query': {'image_id': 'cd' * 16, 'text': '包装', 'targets': ['eagle', 'external']},
            'keywords': ['packaging', '包装'], 'warnings': ['private-provider-path'],
            'eagle': {'status': 'complete', 'items': [{**item(), 'similarity_score': 0.93,
                      'visual_score': 0.96, 'text_score': 0.88, 'match_reasons': ['标题命中：包装']}],
                      'total': 1, 'scanned_count': 2000, 'candidate_count': 1800, 'visual_count': 1700,
                      'skipped_count': 100, 'truncated': True, 'library_key': 'current-key'},
            'external': {'status': 'queued', 'items': [], 'total': 0},
            'plan': {'private-path': '/private/credentials'}, **values}


@pytest.mark.parametrize('sources', [['huaban'], ['pinterest', 'huaban', 'artstation', 'behance', 'x']])
def test_visual_search_forwards_crop_keywords_and_returns_safe_result(sources):
    def response(request):
        assert request.method == 'POST' and request.url.path == '/api/visual-searches'
        payload = json.loads(request.content)
        assert payload['crop'] == {'x': 0, 'y': 0.2, 'width': 0.5, 'height': 0.7}
        assert payload['image_id'] == 'cd' * 16 and payload['keywords'] == ['包装', 'packaging']
        assert payload['targets'] == ['eagle', 'external'] and payload['offset'] == 0
        assert payload['sources'] == sources
        return httpx.Response(200, json=visual_result())
    result = run(create_server(client(response)).call_tool('visual_search_references', {
        'text': '包装', 'image_id': 'cd' * 16, 'targets': ['eagle', 'external'], 'sources': sources,
        'keywords': ['包装', 'packaging'], 'crop': {'x': 0, 'y': 0.2, 'width': 0.5, 'height': 0.7}}))[1]
    assert result['eagle']['items'][0]['similarity_score'] == 0.93
    assert result['eagle']['visual_count'] == 1700 and result['eagle']['truncated']
    assert result['eagle']['items'][0]['thumbnail_url'].startswith('http://127.0.0.1:8766/api/')
    assert result['effects'] == {'external_search': True, 'model_usage': False, 'eagle_import': False}
    assert 'private' not in json.dumps(result)


@pytest.mark.parametrize('image_count', [2, 4])
def test_visual_search_forwards_every_image_and_per_image_crop(image_count):
    images = [{'image_id': f'{index:032x}', 'crop': {'x': 0, 'y': 0.2, 'width': 0.5, 'height': 0.7}}
              for index in range(1, image_count + 1)]
    images[-1].pop('crop')
    calls = []

    def response(request):
        calls.append(request)
        payload = json.loads(request.content)
        assert request.url.path == '/api/visual-searches' and request.method == 'POST'
        assert payload['images'] == images and payload['text'] == '组合参考的暖色包装'
        assert 'image_id' not in payload and 'crop' not in payload
        return httpx.Response(200, json=visual_result(query={'images': [
            {**image, 'private_path': '/private/original.png'} for image in images],
            'text': payload['text'], 'targets': ['eagle', 'external']}))

    result = run(create_server(client(response)).call_tool('visual_search_references', {
        'text': '组合参考的暖色包装', 'images': images, 'targets': ['eagle', 'external'], 'sources': ['huaban']}))[1]
    assert result['query']['images'] == images and len(calls) == 1
    assert result['effects']['model_usage'] is True
    assert 'private' not in json.dumps(result)


@pytest.mark.parametrize('payload', [
    {'images': []},
    {'images': [{'image_id': f'{index:032x}'} for index in range(1, 6)]},
    {'images': [{'image_id': 'cd' * 16}], 'image_id': 'ab' * 16},
    {'images': [{'image_id': 'cd' * 16}], 'crop': {'x': 0, 'y': 0, 'width': 1, 'height': 1}},
    {'images': [{'image_id': 'cd' * 16, 'weight': 1}]},
    {'images': [{'image_id': 'cd' * 16, 'crop': {'x': 0, 'y': 0, 'width': 1}}]},
    {'images': [{'image_id': 'cd' * 16, 'crop': {'x': 0.8, 'y': 0, 'width': 0.5, 'height': 1}}]},
    {'images': [{'image_id': 'cd' * 16, 'crop': {'x': True, 'y': 0, 'width': 1, 'height': 1}}]},
    {'images': [{'image_id': '../outside'}]},
    {'images': [{'image_id': 'cd' * 16}, {'image_id': 'cd' * 16}]},
])
def test_invalid_multi_image_tool_and_client_inputs_are_rejected_before_http(payload):
    requests = []
    hub = client(lambda request: requests.append(request) or httpx.Response(200, json=visual_result()))
    with pytest.raises(BridgeError):
        run(hub.visual_search_references(payload))
    with pytest.raises(Exception):
        run(create_server(hub).call_tool('visual_search_references', payload))
    assert not requests


def test_mcp_upload_uses_multipart_without_returning_private_paths(tmp_path):
    image = tmp_path / 'example.png'
    image.write_bytes(b'fixture image')
    def response(request):
        assert request.url.path == '/api/reference-images' and request.method == 'POST'
        assert request.headers['content-type'].startswith('multipart/form-data')
        assert b'fixture image' in request.content
        return httpx.Response(201, json={'image_id': 'cd' * 16, 'width': 640, 'height': 480,
            'expires_at': '2026-10-10T12:00:00Z', 'path': '/private/query.png'})
    value = run(client(response).upload_reference_image(str(image)))
    assert value['image_id'] == 'cd' * 16 and 'path' not in value
    assert value['thumbnail_url'].endswith('/thumbnail')


@pytest.mark.parametrize('operation', ['get_visual_search', 'cancel_visual_search', 'retry_visual_external', 'import_visual_to_eagle'])
def test_visual_tools_reject_path_injection_without_http(operation):
    requests = []
    hub = client(lambda request: requests.append(request) or httpx.Response(200, json={}))
    with pytest.raises(BridgeError):
        run(getattr(hub, operation)('../settings') if operation in {'get_visual_search', 'cancel_visual_search'}
            else getattr(hub, operation)('../settings', {}))
    assert not requests


def test_visual_poll_retry_and_selective_import_use_fixed_routes():
    requests = []
    def response(request):
        requests.append(request)
        if request.url.path.endswith('/import-eagle'):
            assert json.loads(request.content)['result_ids'] == ['chosen']
            return httpx.Response(200, json={'status': 'queued', 'job_id': JOB_ID})
        if request.url.path.endswith('/external'):
            assert json.loads(request.content) == {'keywords': ['edited words'], 'ai_mode': 'none'}
        return httpx.Response(200, json=visual_result())
    hub = client(response)
    assert run(hub.get_visual_search(JOB_ID))['id'] == JOB_ID
    assert run(hub.retry_visual_external(JOB_ID, {'keywords': ['edited words'], 'ai_mode': 'none'}))['status'] == 'queued'
    assert run(hub.import_visual_to_eagle(JOB_ID, {'result_ids': ['chosen']}))['job_id'] == JOB_ID
    assert [(request.method, request.url.path) for request in requests] == [
        ('GET', f'/api/visual-searches/{JOB_ID}'), ('POST', f'/api/visual-searches/{JOB_ID}/external'),
        ('POST', f'/api/visual-searches/{JOB_ID}/import-eagle')]


@pytest.mark.parametrize('count', [201, 600])
def test_visual_import_forwards_all_batch_selection_ids_once(count):
    selected = [f'result-{index}' for index in range(count)]
    calls = []

    def response(request):
        calls.append((request.method, request.url.path))
        assert json.loads(request.content)['result_ids'] == selected
        return httpx.Response(200, json={'status': 'queued', 'job_id': JOB_ID})

    result = run(create_server(client(response)).call_tool('import_visual_to_eagle', {
        'search_id': JOB_ID, 'result_ids': selected}))[1]
    assert result['status'] == 'queued' and result['job_id'] == JOB_ID
    assert calls == [('POST', f'/api/visual-searches/{JOB_ID}/import-eagle')]


@pytest.mark.parametrize('entry', ['tool', 'client'])
def test_visual_import_rejects_more_than_six_hundred_selection_ids_before_http(entry):
    selected = [f'result-{index}' for index in range(601)]
    hub = client(lambda request: pytest.fail('oversized visual selection must not request HTTP'))
    if entry == 'tool':
        with pytest.raises(Exception, match='validation error'):
            run(create_server(hub).call_tool('import_visual_to_eagle', {'search_id': JOB_ID, 'result_ids': selected}))
    else:
        with pytest.raises(BridgeError, match='600'):
            run(hub.import_visual_to_eagle(JOB_ID, {'result_ids': selected}))


def test_tool_creates_once_and_returns_async_id_with_sources_and_eagle_target():
    requests = []
    def response(request):
        requests.append(request)
        assert request.url.path == "/api/jobs" and request.method == "POST"
        payload = json.loads(request.content)
        assert payload["sources"] == ["behance", "x"]
        assert payload["source_urls"] == ["https://behance.net/gallery/123/Gift", SOURCE_URL]
        assert payload["keywords"] == ["包装", "design"]
        assert payload["eagle_folder_id"] == "FOLDER_A" and payload["eagle_library_key"] == "current-key"
        assert "pinterest_cookies" not in payload
        return httpx.Response(200, json=job())
    server = create_server(client(response))
    result = run(server.call_tool("search_references", {
        "brief": "咖啡包装参考", "sources": ["behance", "x"], "keywords": ["包装", "design"],
        "source_urls": ["https://behance.net/gallery/123/Gift", SOURCE_URL],
        "eagle_folder_id": "FOLDER_A", "eagle_library_key": "current-key",
    }))
    structured = result[1]
    assert structured["id"] == JOB_ID and structured["status"] == "queued"
    assert structured["effects"] == {"external_search": True, "model_usage": True, "eagle_import": True}
    assert len(requests) == 1


def test_none_mode_and_disabled_import_forward_without_configuration_reads():
    def response(request):
        body = json.loads(request.content)
        assert body["ai_mode"] == "none" and body["eagle_import"] is False
        assert "sources" not in body and "keywords" not in body and "source_urls" not in body
        return httpx.Response(200, json=job(ai_mode="none"))
    result = run(create_server(client(response)).call_tool("search_references", {
        "brief": "素材搜索", "ai_mode": "none", "eagle_import": False,
    }))[1]
    assert result["effects"]["model_usage"] is False and result["effects"]["eagle_import"] is False


@pytest.mark.parametrize("keywords", [None, ["coffee packaging"]])
def test_behance_keyword_search_tool_forwards_without_required_links(keywords):
    calls = []
    def response(request):
        calls.append(request)
        assert request.method == "POST" and request.url.path == "/api/jobs"
        body = json.loads(request.content)
        assert body["sources"] == ["behance"] and body["brief"] == "coffee packaging"
        assert "source_urls" not in body
        if keywords is None:
            assert "keywords" not in body
        else:
            assert body["keywords"] == keywords
        assert body["ai_mode"] == "none" and body["eagle_import"] is False
        return httpx.Response(200, json=job(ai_mode="none", sources=["behance"]))
    arguments = {"brief": "coffee packaging", "sources": ["behance"], "ai_mode": "none", "eagle_import": False}
    if keywords is not None:
        arguments["keywords"] = keywords
    result = run(create_server(client(response)).call_tool("search_references", arguments))[1]
    assert result["sources"] == ["behance"] and result["effects"]["model_usage"] is False
    assert result["effects"]["eagle_import"] is False and len(calls) == 1


@pytest.mark.parametrize("arguments", [
    {"brief": "x"}, {"brief": "valid brief", "limit": 61}, {"brief": "valid brief", "sources": []},
    {"brief": "valid brief", "keywords": ["x" * 201]}, {"brief": "valid brief", "ai_mode": "provider-secret"},
    {"brief": "valid brief", "source_urls": ["x"] * 11},
])
def test_sdk_schema_rejects_bounds_before_http(arguments):
    requests = []
    server = create_server(client(lambda request: requests.append(request) or httpx.Response(200, json=job())))
    with pytest.raises(Exception, match="validation error"):
        run(server.call_tool("search_references", arguments))
    assert not requests


def test_semantic_source_validation_is_delegated_to_running_service():
    requests = []
    def response(request):
        requests.append(request)
        assert json.loads(request.content)["sources"] == ["unknown-source"]
        return httpx.Response(422, json={"detail": [{"input": "provider-token-private", "msg": "raw provider body"}]})
    with pytest.raises(Exception) as failure:
        run(create_server(client(response)).call_tool("search_references", {
            "brief": "视觉参考", "sources": ["unknown-source"], "ai_mode": "none", "eagle_import": False,
        }))
    assert "工作台校验" in str(failure.value)
    assert "provider-token-private" not in str(failure.value) and "raw provider body" not in str(failure.value)
    assert len(requests) == 1


def test_list_and_detail_are_bounded_and_remove_local_paths_and_error_bodies():
    values = [job(id=f"{number:032x}", items=[item()], item_count=1, owner_pid=123,
                  eagle_library_path="/private/library", warnings=["Authorization: Bearer provider-secret"])
              for number in range(80)]
    listing = run(client(lambda request: httpx.Response(200, json=values)).list_jobs(2, 3))
    assert len(listing["jobs"]) == 2 and listing["total"] == 80 and listing["has_more"] is True
    assert listing["jobs"][0]["id"] == f"{3:032x}" and listing["jobs"][0]["warning_count"] == 1
    assert "provider-secret" not in json.dumps(listing) and "/private/library" not in json.dumps(listing)
    body = job(items=[item(number) for number in range(80)],
               source_results={"x": {"status": "partial", "found": 100, "downloaded": 80,
                                     "message": "provider-secret", "warnings": ["provider-secret"]}},
               eagle={"status": "failed", "message": "provider-secret", "imported": 0},
               progress={"message": "provider-secret", "done": 80, "total": 80})
    detail = run(client(lambda request: httpx.Response(200, json=body)).get_job(JOB_ID, 2, 3))
    assert len(detail["items"]) == 2 and detail["items"][0]["id"] == "3"
    assert detail["items"][0]["source_url"] == SOURCE_URL
    assert detail["items"][0]["duplicate_sources"][0]["source"] == "pinterest"
    assert detail["items"][0]["local_url"].startswith("http://127.0.0.1:8766/api/jobs/")
    assert detail["source_results"]["x"]["downloaded"] == 80
    assert "provider-secret" not in json.dumps(detail) and "/private/model-key" not in json.dumps(detail)


def test_source_results_include_only_safe_download_counters_and_warning_count():
    body = job(source_results={"huaban": {
        "status": "partial", "found": 15, "downloaded": 0, "download_failed": 1,
        "blocked_skipped": 12, "download_succeeded": 2, "download_duplicates": 2,
        "message": "provider-secret", "warnings": ["provider-secret"],
        "blocked_hosts": ["private-cdn-secret.example"], "api_key": "provider-secret",
    }})
    detail = run(client(lambda request: httpx.Response(200, json=body)).get_job(JOB_ID))
    assert detail["source_results"]["huaban"] == {
        "status": "partial", "found": 15, "downloaded": 0, "warning_count": 1,
        "download_failed": 1, "blocked_skipped": 12, "download_succeeded": 2, "download_duplicates": 2,
    }
    assert "provider-secret" not in json.dumps(detail)
    assert "private-cdn-secret" not in json.dumps(detail)


def test_source_results_omit_optional_download_counters_for_old_records():
    body = job(source_results={"huaban": {"status": "complete", "found": 3, "downloaded": 3}})
    detail = run(client(lambda request: httpx.Response(200, json=body)).get_job(JOB_ID))
    assert detail["source_results"]["huaban"] == {
        "status": "complete", "found": 3, "downloaded": 3, "warning_count": 0,
    }


@pytest.mark.parametrize("value", ["provider-secret", {"api_key": "provider-secret"},
                                    ["provider-secret"], None, -1, 1.5, True])
def test_source_results_sanitize_malformed_download_counters_without_leaking_contents(value):
    counters = ("download_failed", "blocked_skipped", "download_succeeded", "download_duplicates")
    body = job(source_results={"huaban": {
        "status": "failed", **{counter: value for counter in counters},
    }})
    detail = run(client(lambda request: httpx.Response(200, json=body)).get_job(JOB_ID))
    projected = detail["source_results"]["huaban"]
    assert all(type(projected[counter]) is int and projected[counter] == 0 for counter in counters)
    assert "provider-secret" not in json.dumps(detail)


@pytest.mark.parametrize("method, limit, offset", [("list_jobs", 51, 0), ("list_jobs", 0, 0),
    ("list_jobs", True, 0), ("list_jobs", 20, -1), ("list_jobs", 20, 10001), ("list_eagle_collections", 101, 0)])
def test_invalid_pagination_makes_no_http_call(method, limit, offset):
    requests = []
    hub = client(lambda request: requests.append(request) or httpx.Response(200, json=[]))
    with pytest.raises(BridgeError, match="分页参数"):
        run(getattr(hub, method)(limit, offset))
    assert not requests


def test_get_status_omits_sensitive_detail_and_only_reads_status_route():
    def response(request):
        assert request.url.path == "/api/status" and request.method == "GET"
        return httpx.Response(200, json={"app": "visual-reference-hub", "version": "0.5.0",
            "ai": {"available": True, "provider": "codex", "detail": "/private/key"},
            "ai_api": {"available": True, "model": "model-name", "api_key": "provider-secret"},
            "eagle": {"available": False, "detail": "provider-secret", "library_name": "design"},
            "sources": [{"id": "x", "label": "X", "detail": "关键词搜索"}], "default_ai_mode": "api"})
    result = run(client(response).get_status())
    assert result["ai_api"] == {"available": True, "model": "model-name"}
    assert result["sources"][0]["id"] == "x"
    assert "/private/key" not in json.dumps(result) and "provider-secret" not in json.dumps(result)


def test_eagle_collections_are_flat_paged_and_detail_has_no_paths():
    child = {"id": "CHILD_A", "name": "版式", "parent_id": "ROOT_A", "image_count": 2, "children": []}
    root = {"id": "ROOT_A", "name": "咖啡包装", "parent_id": "", "children": [child]}
    def response(request):
        assert request.method == "GET"
        if request.url.path == "/api/eagle/collections":
            return httpx.Response(200, json={"library_name": "design", "library_key": "current-key",
                "collections": [root], "folders": [root], "truncated": False, "library_path": "/private/library"})
        assert request.url.path == "/api/eagle/collections/ROOT_A"
        assert not request.url.params
        return httpx.Response(200, json={"library_name": "design", "library_key": "current-key",
            "folder": root, "children": [child], "ancestors": [], "items": [item(0), item(1)], "truncated": False})
    hub = client(response)
    listing = run(hub.list_eagle_collections(1, 1))
    assert listing["folders"][0]["id"] == "CHILD_A" and listing["total"] == 2
    assert listing["library_key"] == "current-key" and listing["managed_collection_ids"] == ["ROOT_A"]
    assert "/private/library" not in json.dumps(listing)
    detail = run(hub.get_eagle_collection("ROOT_A", 1, 1))
    assert detail["items"][0]["id"] == "1" and detail["has_more"] is False
    assert "children" not in detail["folder"]


def test_eagle_collection_detail_forwards_encoded_library_key_and_keeps_positional_pagination():
    calls = []
    key = "current-key&offset=0?other=value"
    def response(request):
        calls.append(request)
        assert request.method == "GET" and request.url.path == "/api/eagle/collections/ROOT_A"
        assert dict(request.url.params) == {"library_key": key}
        return httpx.Response(200, json={"library_name": "design", "library_key": key,
            "folder": {"id": "ROOT_A", "name": "包装"}, "items": [item(number) for number in range(5)],
            "ancestors": [], "children": [], "truncated": False})
    hub = client(response)
    direct = run(hub.get_eagle_collection("ROOT_A", 2, 1, key))
    assert [entry["id"] for entry in direct["items"]] == ["1", "2"]
    assert direct["offset"] == 1 and direct["limit"] == 2
    tool = run(create_server(hub).call_tool("get_eagle_collection", {
        "folder_id": "ROOT_A", "limit": 1, "offset": 3, "library_key": key,
    }))[1]
    assert [entry["id"] for entry in tool["items"]] == ["3"] and len(calls) == 2


@pytest.mark.parametrize("key", ["x" * 101, None, False, 1])
def test_eagle_collection_detail_rejects_invalid_library_key_without_http(key):
    requests = []
    hub = client(lambda request: requests.append(request) or httpx.Response(200, json={}))
    with pytest.raises(BridgeError, match="素材库标识"):
        run(hub.get_eagle_collection("ROOT_A", library_key=key))
    assert not requests


def test_eagle_collection_detail_tool_rejects_long_library_key_before_http():
    requests = []
    server = create_server(client(lambda request: requests.append(request) or httpx.Response(200, json={})))
    with pytest.raises(Exception, match="validation error"):
        run(server.call_tool("get_eagle_collection", {"folder_id": "ROOT_A", "library_key": "x" * 101}))
    assert not requests


def test_eagle_search_forwards_encoded_query_and_preserves_server_pagination():
    requests = []
    def response(request):
        requests.append(request)
        assert request.method == "GET" and request.url.path == "/api/eagle/search"
        assert dict(request.url.params) == {"q": "红色 & 包装?offset=0", "library_key": "current-key",
                                           "limit": "2", "offset": "3"}
        rows = [item(3), item(4)]
        rows[0]["memberships"] = [{"id": "CHILD_A", "name": "版式", "path": "咖啡包装 / 版式",
                                   "library_path": "/private/library", "api_key": "provider-secret"}]
        return httpx.Response(200, json={"library_name": "design", "library_key": "current-key",
            "query": "红色 & 包装?offset=0", "items": rows, "total": 9, "offset": 3, "limit": 2,
            "has_more": True, "truncated": True, "scanned_count": 2000,
            "library_path": "/private/library", "detail": "provider-secret"})
    result = run(create_server(client(response)).call_tool("search_eagle_items", {
        "query": " 红色 & 包装?offset=0 ", "library_key": "current-key", "limit": 2, "offset": 3,
    }))[1]
    assert [entry["id"] for entry in result["items"]] == ["3", "4"]
    assert result["items"][0]["memberships"] == [{"id": "CHILD_A", "name": "版式", "path": "咖啡包装 / 版式"}]
    assert result["library_key"] == "current-key" and result["offset"] == 3 and result["limit"] == 2
    assert result["total"] == 9 and result["has_more"] is True and result["truncated"] is True
    assert result["scanned_count"] == 2000 and len(requests) == 1
    assert "/private" not in json.dumps(result) and "provider-secret" not in json.dumps(result)


def test_eagle_search_bounds_memberships_and_response_fields():
    rows = [item(number) for number in range(5)]
    rows[0]["memberships"] = [{"id": "X" * 200, "name": "N" * 400, "path": "P" * 3000} for _ in range(101)] + ["invalid"]
    rows[1]["memberships"] = "not-a-list"
    result = run(client(lambda request: httpx.Response(200, json={
        "library_name": "L" * 400, "library_key": "K" * 200, "query": "Q" * 300,
        "items": rows, "total": True, "has_more": "true", "truncated": 1, "scanned_count": -5,
    })).search_eagle_items("包装", limit=2))
    assert len(result["items"]) == 2 and len(result["items"][0]["memberships"]) == 100
    membership = result["items"][0]["memberships"][0]
    assert len(membership["id"]) == 128 and len(membership["name"]) == 300 and len(membership["path"]) == 2000
    assert result["items"][1]["memberships"] == []
    assert len(result["library_name"]) == 300 and len(result["library_key"]) == 100 and len(result["query"]) == 200
    assert result["total"] == 0 and result["scanned_count"] == 0
    assert result["has_more"] is False and result["truncated"] is False


@pytest.mark.parametrize("arguments, message", [
    ({"query": ""}, "搜索词"), ({"query": " \n "}, "搜索词"), ({"query": "x" * 201}, "搜索词"),
    ({"query": None}, "搜索词"), ({"query": "包装", "library_key": None}, "素材库标识"),
    ({"query": "包装", "library_key": "x" * 101}, "素材库标识"),
    ({"query": "包装", "limit": 201}, "分页参数"), ({"query": "包装", "limit": True}, "分页参数"),
    ({"query": "包装", "offset": -1}, "分页参数"), ({"query": "包装", "offset": 10001}, "分页参数"),
])
def test_invalid_eagle_search_parameters_make_no_http_call(arguments, message):
    requests = []
    hub = client(lambda request: requests.append(request) or httpx.Response(200, json={}))
    with pytest.raises(BridgeError, match=message):
        run(hub.search_eagle_items(**arguments))
    assert not requests


@pytest.mark.parametrize("arguments", [
    {"query": ""}, {"query": "x" * 201}, {"query": "包装", "library_key": "x" * 101},
    {"query": "包装", "limit": 201}, {"query": "包装", "offset": 10001},
])
def test_eagle_search_tool_schema_rejects_bounds_before_http(arguments):
    requests = []
    server = create_server(client(lambda request: requests.append(request) or httpx.Response(200, json={})))
    with pytest.raises(Exception, match="validation error"):
        run(server.call_tool("search_eagle_items", arguments))
    assert not requests


def test_import_omits_unspecified_target_so_existing_binding_is_reused():
    calls = []
    def response(request):
        calls.append(request)
        assert request.url.path == f"/api/jobs/{JOB_ID}/eagle" and request.method == "POST"
        assert json.loads(request.content) == {}
        return httpx.Response(200, json={"status": "queued", "message": "provider-secret", "total": 3})
    result = run(create_server(client(response)).call_tool("import_to_eagle", {"job_id": JOB_ID}))[1]
    assert result["job_id"] == JOB_ID and result["eagle"] == {"status": "queued", "total": 3}
    assert len(calls) == 1 and "provider-secret" not in json.dumps(result)


def test_import_forwards_explicit_eagle_target_and_cancel_is_fixed_route():
    def response(request):
        if request.url.path.endswith("/eagle"):
            assert json.loads(request.content) == {"folder_id": "ROOT_A", "subfolder_id": "CHILD_A", "library_key": "key"}
            return httpx.Response(200, json={"status": "queued"})
        assert request.url.path == f"/api/jobs/{JOB_ID}/cancel" and request.method == "POST"
        return httpx.Response(200, json=job(status="cancelled"))
    hub = client(response)
    result = run(create_server(hub).call_tool("import_to_eagle", {"job_id": JOB_ID,
        "folder_id": "ROOT_A", "subfolder_id": "CHILD_A", "library_key": "key"}))[1]
    assert result["eagle"]["status"] == "queued"
    assert run(hub.cancel_job(JOB_ID))["status"] == "cancelled"


@pytest.mark.parametrize("status, ready", [("classifying", False), ("syncing", False), ("complete", True), ("partial", True)])
def test_export_only_reads_job_and_returns_fixed_download_links(status, ready):
    def response(request):
        assert request.url.path == f"/api/jobs/{JOB_ID}" and request.method == "GET"
        return httpx.Response(200, json=job(status=status))
    result = run(client(response).get_export_links(JOB_ID))
    assert result["zip_ready"] is ready
    assert result["manifest_url"] == f"http://127.0.0.1:8766/api/jobs/{JOB_ID}/manifest.json"
    assert result["zip_url"] == (f"http://127.0.0.1:8766/api/jobs/{JOB_ID}/export.zip" if ready else "")


@pytest.mark.parametrize("status", [301, 302, 400, 401, 403, 404, 409, 422, 500, 503])
def test_error_bodies_and_redirect_locations_never_leave_bridge(status):
    requests = []
    def response(request):
        requests.append(request)
        return httpx.Response(status, json={"detail": "provider-secret", "api_key": "secret-key"},
                              headers={"Location": "https://evil.test/private"})
    with pytest.raises(BridgeError) as error:
        run(client(response).get_status())
    assert f"HTTP {status}" in str(error.value)
    assert "provider-secret" not in str(error.value) and "secret-key" not in str(error.value)
    assert "evil.test" not in str(error.value) and len(requests) == 1


@pytest.mark.parametrize("kind", [httpx.ConnectError, httpx.ReadTimeout])
def test_network_errors_are_safe_and_not_retried(kind):
    calls = []
    def response(request):
        calls.append(request)
        raise kind("api-key=provider-secret", request=request)
    with pytest.raises(BridgeError) as error:
        run(client(response).search_references({"brief": "视觉参考"}))
    assert "provider-secret" not in str(error.value) and len(calls) == 1
    if kind is httpx.ReadTimeout:
        assert "可能已被接收" in str(error.value)


@pytest.mark.parametrize("content", [b"not JSON provider-secret", b"[]"])
def test_malformed_response_is_safe(content):
    with pytest.raises(BridgeError, match="格式异常") as error:
        run(client(lambda request: httpx.Response(200, content=content)).get_status())
    assert "provider-secret" not in str(error.value)


def test_stream_response_has_size_limit(monkeypatch):
    monkeypatch.setattr(reference_mcp, "MAX_RESPONSE_BYTES", 20)
    with pytest.raises(BridgeError, match="响应过大"):
        run(client(lambda request: httpx.Response(200, content=b"x" * 21)).get_status())


def test_http_client_disables_proxy_environment_and_redirects(monkeypatch):
    original = httpx.AsyncClient
    calls = []
    def tracked(**kwargs):
        calls.append(kwargs)
        return original(**kwargs)
    monkeypatch.setattr(reference_mcp.httpx, "AsyncClient", tracked)
    run(client(lambda request: httpx.Response(200, json={})).get_status())
    assert calls[0]["trust_env"] is False and calls[0]["follow_redirects"] is False
    assert calls[0]["timeout"].connect == 3 and calls[0]["timeout"].read == 15


def test_server_origin_only_comes_from_environment(monkeypatch):
    monkeypatch.setenv("REFERENCE_HUB_URL", "http://localhost:9876")
    server = create_server()
    properties = {tool.name: tool.inputSchema.get("properties", {}) for tool in run(server.list_tools())}
    assert all("base_url" not in value and "url" not in value for value in properties.values())
    monkeypatch.setenv("REFERENCE_HUB_URL", "https://evil.test")
    with pytest.raises(BridgeError, match="本机 HTTP"):
        create_server()


@pytest.mark.parametrize('tool_name', ['search_references', 'visual_search_references'])
def test_precision_tools_forward_sources_constraints_and_discovery(tool_name):
    precision = {'enabled': True, 'must_have': '手绘', 'exclude': '摄影', 'focus': ['layout', 'texture'], 'min_score': 85}
    def response(request):
        payload = json.loads(request.content)
        assert payload['precision'] == precision
        assert payload['source_urls'] == ['https://www.behance.net/designer']
        assert payload['discover_following'] is True and payload['max_following_authors'] == 2
        return httpx.Response(200, json=job() if tool_name == 'search_references' else visual_result())
    arguments = {'precision': precision, 'source_urls': ['https://www.behance.net/designer'],
                 'sources': ['behance'], 'discover_following': True, 'max_following_authors': 2}
    if tool_name == 'search_references':
        arguments['brief'] = '手绘海报'
    else:
        arguments.update(targets=['external'], keywords=['hand drawn poster'])
    result = run(create_server(client(response)).call_tool(tool_name, arguments))[1]
    assert result['effects']['model_usage'] is True


def test_precision_retry_merges_only_explicit_fields_and_preserves_enabled():
    existing = {'enabled': True, 'focus': ['color'], 'must_have': '手绘', 'exclude': '摄影', 'min_score': 70, 'max_per_author': 2}
    requests = []
    def response(request):
        requests.append((request.method, request.url.path))
        if request.method == 'GET':
            return httpx.Response(200, json=visual_result(query={'precision': existing}))
        assert json.loads(request.content) == {'precision': {**existing, 'min_score': 90}, 'discover_following': False}
        return httpx.Response(200, json=visual_result())
    run(create_server(client(response)).call_tool('retry_visual_external', {
        'search_id': JOB_ID, 'precision': {'min_score': 90}, 'discover_following': False}))
    assert requests == [('GET', f'/api/visual-searches/{JOB_ID}'), ('POST', f'/api/visual-searches/{JOB_ID}/external')]


def test_precision_and_counterexamples_roundtrip_with_safe_review_result():
    images = [{'image_id': 'cd' * 16, 'role': 'positive', 'focus': '排版'},
              {'image_id': 'ef' * 16, 'role': 'negative', 'focus': '反感这种配色'}]
    def response(request):
        assert json.loads(request.content)['images'] == images
        return httpx.Response(200, json=visual_result(query={'images': images},
            precision={'enabled': True, 'status': 'partial', 'pending_count': 1, 'accepted_count': 0,
                       'private_config': 'private-data'},
            review_results=[{**item(), 'selection_status': 'pending', 'selection_reason': '需要确认',
                             'precision_review': {'score': 50, 'verdict': 'uncertain', 'reason': '字体太小',
                                 'violations': [], 'dimension_scores': {'typography': 50}, 'private_config': 'private-data'},
                             'feedback': {'vote': 'dislike', 'reason': '字体不合适', 'private_path': '/private/file'}}]))
    result = run(create_server(client(response)).call_tool('visual_search_references', {
        'images': images, 'targets': ['external'], 'precision': {'enabled': True}}))[1]
    assert result['query']['images'] == images
    assert result['precision']['pending_count'] == 1
    assert result['review_results'][0]['precision_review']['dimension_scores'] == {'typography': 50}
    assert result['review_results'][0]['selection_status'] == 'pending'
    assert result['review_results'][0]['feedback']['vote'] == 'dislike'
    assert 'private' not in json.dumps(result)


def test_feedback_tool_updates_only_fixed_route_without_other_effects():
    def response(request):
        assert request.url.path == f'/api/visual-searches/{JOB_ID}/feedback'
        assert json.loads(request.content) == {'result_id': 'candidate', 'vote': 'like', 'reason': '版式接近'}
        return httpx.Response(200, json=visual_result(precision={'enabled': True, 'accepted_count': 1}))
    result = run(create_server(client(response)).call_tool('set_visual_feedback', {
        'search_id': JOB_ID, 'result_id': 'candidate', 'vote': 'like', 'reason': '版式接近'}))[1]
    assert result['precision']['accepted_count'] == 1


@pytest.mark.parametrize('precision', [{'min_score': 101}, {'focus': ['not-a-dimension']}, {'max_per_project': 0}, {'unknown': True}])
def test_precision_schema_and_direct_client_reject_invalid_options_without_http(precision):
    hub = client(lambda request: pytest.fail('invalid precision must not send HTTP'))
    with pytest.raises(BridgeError):
        run(hub.visual_search_references({'text': '海报', 'precision': precision}))
    with pytest.raises(Exception):
        run(create_server(hub).call_tool('visual_search_references', {'text': '海报', 'precision': precision}))


def test_legacy_search_omits_all_new_options():
    def response(request):
        payload = json.loads(request.content)
        assert not {'precision', 'source_urls', 'discover_following', 'max_following_authors'} & set(payload)
        return httpx.Response(200, json=visual_result())
    run(create_server(client(response)).call_tool('visual_search_references', {'text': '海报'}))


@pytest.mark.parametrize('tool_name, arguments', [
    ('search_references', {'brief': '批次海报', 'limit': 24, 'eagle_import': False}),
    ('visual_search_references', {'text': '批次海报', 'limit': 200}),
    ('retry_visual_external', {'search_id': JOB_ID}),
])
@pytest.mark.parametrize('batch_count', [1, 3, 10])
def test_batch_tools_forward_count_once_and_preserve_original_limit(tool_name, arguments, batch_count):
    calls = []

    def response(request):
        calls.append(request)
        payload = json.loads(request.content)
        assert payload['batch_count'] == batch_count
        if 'limit' in arguments:
            assert payload['limit'] == arguments['limit']
        assert request.method == 'POST'
        return httpx.Response(200, json=job() if tool_name == 'search_references' else visual_result())

    run(create_server(client(response)).call_tool(tool_name, {**arguments, 'batch_count': batch_count}))
    assert len(calls) == 1


def test_batch_tool_defaults_and_read_only_pagination_limits_stay_separate():
    tools = {tool.name: tool for tool in run(create_server().list_tools())}
    for name in ('search_references', 'visual_search_references', 'retry_visual_external'):
        field = tools[name].inputSchema['properties']['batch_count']
        bounds = field if 'maximum' in field else field['anyOf'][0]
        assert bounds['minimum'] == 1 and bounds['maximum'] == 10
        assert field['default'] == (None if name == 'retry_visual_external' else 1)
    for name in ('get_job', 'get_eagle_collection'):
        field = tools[name].inputSchema['properties']['limit']
        assert field['default'] == 60 and field['maximum'] == 60
    assert tools['list_jobs'].inputSchema['properties']['limit']['maximum'] == 50
    assert tools['cancel_visual_search'].annotations.destructiveHint is True
    assert tools['cancel_visual_search'].annotations.idempotentHint is True
    assert tools['cancel_visual_search'].annotations.openWorldHint is False


@pytest.mark.parametrize('tool_name, arguments', [
    ('search_references', {'brief': '批次海报'}),
    ('visual_search_references', {'text': '批次海报'}),
    ('retry_visual_external', {'search_id': JOB_ID}),
])
@pytest.mark.parametrize('value', [0, 11, -1, 1.5, 1.0, True, False, '2'])
def test_batch_tools_reject_non_strict_counts_before_http(tool_name, arguments, value):
    hub = client(lambda request: pytest.fail('invalid count must not request HTTP'))
    with pytest.raises(Exception):
        run(create_server(hub).call_tool(tool_name, {**arguments, 'batch_count': value}))


@pytest.mark.parametrize('method, arguments', [
    ('search_references', {'brief': '批次海报'}),
    ('visual_search_references', {'text': '批次海报'}),
    ('retry_visual_external', {}),
])
@pytest.mark.parametrize('value', [0, 11, -1, 1.5, 1.0, True, False, '2', None])
def test_direct_clients_validate_batch_count_before_http(method, arguments, value):
    hub = client(lambda request: pytest.fail('invalid count must not request HTTP'))
    payload = {**arguments, 'batch_count': value}
    with pytest.raises(BridgeError, match='批次'):
        run(getattr(hub, method)(JOB_ID, payload) if method == 'retry_visual_external'
            else getattr(hub, method)(payload))


def batch_metadata():
    return {'current': 2, 'completed': 1, 'total': 3, 'stop_reason': 'cancelled',
        'history': [{'index': 1, 'status': 'complete', 'saved': 24, 'duplicates': 2,
            'accepted': 18, 'pending': 4, 'cursor': 'private-cursor', 'path': '/private/cache',
            'cookie': 'private-cookie'}], 'continuation': {'cursor': 'private-cursor'}}


@pytest.mark.parametrize('method', ['get_job', 'list_jobs', 'cancel_job'])
def test_job_batch_progress_is_public_and_nested_private_state_is_removed(method):
    body = job(status='searching', cancel_requested=True, batch_count=3, result_limit=72,
               batches=batch_metadata())
    hub = client(lambda request: httpx.Response(200, json=[body] if method == 'list_jobs' else body))
    result = run(hub.list_jobs())['jobs'][0] if method == 'list_jobs' else run(getattr(hub, method)(JOB_ID))
    assert result['batch_count'] == 3 and result['result_limit'] == 72
    assert result['status'] == 'searching'
    assert result['cancel_requested'] is True and result['message'] == '正在停止并保留已有图片'
    assert result['batches'] == {'current': 2, 'completed': 1, 'total': 3, 'stop_reason': 'cancelled',
        'history': [{'index': 1, 'status': 'complete', 'saved': 24, 'duplicates': 2, 'accepted': 18, 'pending': 4}]}
    assert 'private' not in json.dumps(result) and 'cursor' not in json.dumps(result)


def test_legacy_job_summary_keeps_single_batch_compatibility():
    result = run(client(lambda request: httpx.Response(200, json=job())).get_job(JOB_ID))
    assert result['batch_count'] == 1 and result['result_limit'] == 24


def test_visual_cancel_uses_only_fixed_post_and_preserves_safe_progress_and_saved_items():
    calls = []

    def response(request):
        calls.append((request.method, request.url.path))
        return httpx.Response(200, json=visual_result(status='cancel_requested', cancel_requested=True,
            query={'text': '批次海报', 'targets': ['external'], 'batch_count': 3},
            external={'status': 'cancel_requested', 'items': [item()], 'total': 1, 'batches': batch_metadata()}))

    result = run(create_server(client(response)).call_tool('cancel_visual_search', {'search_id': JOB_ID}))[1]
    assert calls == [('POST', f'/api/visual-searches/{JOB_ID}/cancel')]
    assert result['status'] == 'cancel_requested' and result['cancel_requested'] is True
    assert result['query']['batch_count'] == 3 and result['external']['batches']['completed'] == 1
    assert result['external']['items'][0]['id'] == '0'
    assert 'private' not in json.dumps(result) and 'cursor' not in json.dumps(result)


@pytest.mark.parametrize('value, expected', [(True, True), (False, False), (None, False), (1, False), ('private-cookie', False)])
def test_visual_external_cancel_intent_is_a_safe_boolean(value, expected):
    body = visual_result(external={'status': 'searching', 'items': [], 'total': 0, 'cancel_requested': value})
    result = run(client(lambda request: httpx.Response(200, json=body)).get_visual_search(JOB_ID))
    assert result['external']['cancel_requested'] is expected
    assert 'private' not in json.dumps(result)


def test_stopping_job_is_not_export_ready():
    result = run(client(lambda request: httpx.Response(200, json=job(status='cancel_requested'))).get_export_links(JOB_ID))
    assert result['zip_ready'] is False and result['zip_url'] == ''


def test_visual_batch_results_preserve_all_six_hundred_external_items_but_bound_local_results():
    body = visual_result(external={'status': 'complete', 'items': [item(index) for index in range(601)], 'total': 600},
                         eagle={'status': 'complete', 'items': [item(index) for index in range(201)], 'total': 200},
                         review_results=[item(index) for index in range(601)])
    result = run(client(lambda request: httpx.Response(200, json=body)).get_visual_search(JOB_ID))
    assert len(result['external']['items']) == 600 and len(result['review_results']) == 600
    assert len(result['eagle']['items']) == 200 and 'private' not in json.dumps(result)


@pytest.mark.parametrize('malformed', ['private-cursor', {'cursor': 'private-cursor'}, True, None])
def test_batch_progress_sanitizes_unexpected_values_without_exposing_private_diagnostics(malformed):
    body = job(batch_count=malformed, result_limit=malformed, batches={
        'current': malformed, 'completed': malformed, 'total': malformed, 'stop_reason': 'private-cursor',
        'history': [{'index': malformed, 'status': 'private-cursor', 'saved': malformed,
                     'duplicates': malformed, 'accepted': malformed, 'pending': malformed}]})
    result = run(client(lambda request: httpx.Response(200, json=body)).get_job(JOB_ID))
    assert 'private' not in json.dumps(result)
    assert result['batches']['stop_reason'] == '' and result['batches']['history'][0]['status'] == ''
