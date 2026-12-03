"""CLI visual-search forwarding: no live providers, model calls or Eagle writes."""
import json
import sys

import httpx
import pytest

import reference_cli


SEARCH_ID = 'ab' * 16
IMAGE_ID = 'cd' * 16


def mock_service(monkeypatch, handler):
    original = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs))


@pytest.mark.parametrize('source', ['pinterest', 'huaban'])
def test_cli_upload_search_and_wait_preserve_image_text_crop_and_manual_keywords(tmp_path, monkeypatch, capsys, source):
    image = tmp_path / 'query.png'
    image.write_bytes(b'fixture image')
    calls = []
    def response(request):
        calls.append((request.method, request.url.path))
        assert request.url.host == '127.0.0.1' and request.url.port == 9876
        if request.url.path == '/api/reference-images':
            assert b'fixture image' in request.content
            return httpx.Response(201, json={'image_id': IMAGE_ID})
        if request.method == 'POST':
            payload = json.loads(request.content)
            assert payload['image_id'] == IMAGE_ID and payload['text'] == '红色 包装'
            assert payload['crop'] == {'x': 0.1, 'y': 0.2, 'width': 0.5, 'height': 0.6}
            assert payload['keywords'] == ['red packaging'] and payload['targets'] == ['eagle', 'external']
            assert payload['sources'] == [source] and payload['library_key'] == 'current-key'
            return httpx.Response(200, json={'id': SEARCH_ID, 'status': 'queued', 'eagle': {'items': []}})
        return httpx.Response(200, json={'id': SEARCH_ID, 'status': 'complete', 'external': {'items': [{'id': 'result'}]}})
    mock_service(monkeypatch, response)
    monkeypatch.setattr(reference_cli.time, 'sleep', lambda _: None)
    monkeypatch.setattr(sys, 'argv', ['reference_cli.py', 'visual-search', '--image', str(image), '--text', '红色 包装',
        '--crop', '0.1,0.2,0.5,0.6', '--keyword', 'red packaging', '--target', 'eagle', '--target', 'external',
        '--source', source, '--library-key', 'current-key', '--url', 'http://localhost:9876', '--wait'])
    assert reference_cli.main() == 0
    assert json.loads(capsys.readouterr().out)['status'] == 'complete'
    assert calls == [('POST', '/api/reference-images'), ('POST', '/api/visual-searches'), ('GET', f'/api/visual-searches/{SEARCH_ID}')]


@pytest.mark.parametrize('image_count', [2, 4])
def test_cli_repeated_image_options_upload_all_references_and_forward_them_in_order(tmp_path, monkeypatch, capsys, image_count):
    images = []
    for index in range(image_count):
        path = tmp_path / f'reference-{index}.png'
        path.write_bytes(f'fixture-{index}'.encode())
        images.append(path)
    uploads = []
    image_ids = [f'{index:032x}' for index in range(1, image_count + 1)]

    def response(request):
        if request.url.path == '/api/reference-images':
            index = len(uploads)
            assert f'fixture-{index}'.encode() in request.content
            uploads.append(request)
            return httpx.Response(201, json={'image_id': image_ids[index]})
        assert request.url.path == '/api/visual-searches'
        payload = json.loads(request.content)
        assert payload['images'] == [{'image_id': image_id} for image_id in image_ids]
        assert 'image_id' not in payload and 'crop' not in payload
        assert payload['text'] == '结合参考的暖色包装' and payload['sources'] == ['huaban']
        return httpx.Response(200, json={'id': SEARCH_ID, 'status': 'complete'})

    mock_service(monkeypatch, response)
    options = [option for path in images for option in ('--image', str(path))]
    monkeypatch.setattr(sys, 'argv', ['reference_cli.py', 'visual-search', *options,
                                     '--text', '结合参考的暖色包装', '--source', 'huaban'])
    assert reference_cli.main() == 0
    assert len(uploads) == image_count
    assert json.loads(capsys.readouterr().out)['status'] == 'complete'


@pytest.mark.parametrize('scenario', ['too-many', 'multi-crop', 'missing-later'])
def test_cli_invalid_multi_image_options_are_rejected_before_upload(tmp_path, monkeypatch, scenario):
    image = tmp_path / 'exists.png'
    image.write_bytes(b'fixture image')
    paths = [image] * (5 if scenario == 'too-many' else 2)
    if scenario == 'missing-later':
        paths[1] = tmp_path / 'missing.png'
    options = [option for path in paths for option in ('--image', str(path))]
    if scenario == 'multi-crop':
        options += ['--crop', '0,0,1,1']
    monkeypatch.setattr(sys, 'argv', ['reference_cli.py', 'visual-search', *options])
    requests = []
    mock_service(monkeypatch, lambda request: requests.append(request) or httpx.Response(200, json={}))
    with pytest.raises(SystemExit) as error:
        reference_cli.main()
    assert error.value.code == 2 and not requests


@pytest.mark.parametrize('command, options, path, expected', [
    ('visual-retry', ['--text', '更简洁', '--ai', 'codex'], 'external', {'text': '更简洁', 'ai_mode': 'codex'}),
    ('visual-retry', ['--keyword', 'edited query'], 'external', {'keywords': ['edited query']}),
    ('visual-retry', ['--keyword', '包装', '--source', 'huaban'], 'external', {'keywords': ['包装'], 'sources': ['huaban']}),
    ('import-visual-eagle', ['--result-id', 'chosen', '--folder-id', 'FOLDER', '--library-key', 'current'], 'import-eagle',
     {'result_ids': ['chosen'], 'folder_id': 'FOLDER', 'subfolder_id': '', 'folder_name': '', 'library_key': 'current'}),
])
def test_cli_retry_and_selected_import_forward_only_requested_fields(monkeypatch, capsys, command, options, path, expected):
    def response(request):
        assert request.method == 'POST' and request.url.path == f'/api/visual-searches/{SEARCH_ID}/{path}'
        assert json.loads(request.content) == expected
        return httpx.Response(200, json={'id': SEARCH_ID, 'status': 'queued'})
    mock_service(monkeypatch, response)
    monkeypatch.setattr(sys, 'argv', ['reference_cli.py', command, SEARCH_ID, *options])
    assert reference_cli.main() == 0


@pytest.mark.parametrize('count', [201, 600])
def test_cli_visual_import_forwards_all_batch_selection_ids_without_truncation(monkeypatch, capsys, count):
    selected = [f'result-{index}' for index in range(count)]
    calls = []

    def response(request):
        calls.append((request.method, request.url.path))
        assert json.loads(request.content)['result_ids'] == selected
        return httpx.Response(200, json={'status': 'queued', 'job_id': SEARCH_ID})

    mock_service(monkeypatch, response)
    options = [option for identifier in selected for option in ('--result-id', identifier)]
    monkeypatch.setattr(sys, 'argv', ['reference_cli.py', 'import-visual-eagle', SEARCH_ID, *options])
    assert reference_cli.main() == 0
    assert calls == [('POST', f'/api/visual-searches/{SEARCH_ID}/import-eagle')]


@pytest.mark.parametrize('options', [[], ['--text', '包装', '--crop', '0,0,1,1'],
    ['--text', '包装', '--url', 'https://public.example'], ['--text', '包装', '--crop', '0.8,0,0.5,1']])
def test_cli_rejects_invalid_query_crop_or_nonlocal_origin_without_http(monkeypatch, options):
    monkeypatch.setattr(sys, 'argv', ['reference_cli.py', 'visual-search', *options])
    requests = []
    mock_service(monkeypatch, lambda request: requests.append(request) or httpx.Response(200, json={}))
    with pytest.raises(SystemExit) as error:
        reference_cli.main()
    assert error.value.code == 2 and not requests


def test_cli_wait_timeout_keeps_search_id_for_later_poll(monkeypatch, capsys):
    mock_service(monkeypatch, lambda request: httpx.Response(200, json={'id': SEARCH_ID, 'status': 'queued'}))
    monkeypatch.setattr(sys, 'argv', ['reference_cli.py', 'visual-show', SEARCH_ID, '--wait', '--wait-timeout', '0'])
    assert reference_cli.main() == 2
    output = capsys.readouterr()
    assert json.loads(output.out)['id'] == SEARCH_ID and '继续运行' in output.err


def test_cli_source_only_precision_search_forwards_explicit_constraints(monkeypatch, capsys):
    def response(request):
        assert request.method == 'POST' and request.url.path == '/api/visual-searches'
        payload = json.loads(request.content)
        assert payload['source_urls'] == ['https://www.behance.net/designer']
        assert payload['discover_following'] is True and payload['max_following_authors'] == 2
        assert payload['precision'] == {'enabled': True, 'must_have': '海报', 'exclude': '人物摄影',
                                        'focus': ['layout', 'color'], 'min_score': 82}
        return httpx.Response(200, json={'id': SEARCH_ID, 'status': 'queued'})
    mock_service(monkeypatch, response)
    monkeypatch.setattr(sys, 'argv', ['reference_cli.py', 'visual-search', '--source-url', 'https://www.behance.net/designer',
        '--target', 'external', '--source', 'behance', '--precision', '--must-have', '海报', '--exclude', '人物摄影',
        '--focus', 'layout', '--focus', 'color', '--min-score', '82', '--discover-following', '--max-following-authors', '2'])
    assert reference_cli.main() == 0


def test_cli_retry_precision_patch_preserves_unmentioned_options(monkeypatch, capsys):
    original = {'enabled': True, 'focus': ['color'], 'must_have': '手绘', 'exclude': '摄影',
                'min_score': 80, 'max_per_author': 2, 'max_per_project': 1, 'candidate_multiplier': 3}
    calls = []
    def response(request):
        calls.append(request.method)
        if request.method == 'GET':
            assert request.url.path == f'/api/visual-searches/{SEARCH_ID}'
            return httpx.Response(200, json={'id': SEARCH_ID, 'query': {'precision': original}})
        payload = json.loads(request.content)
        assert payload == {'precision': {**original, 'min_score': 90}, 'discover_following': False}
        return httpx.Response(200, json={'id': SEARCH_ID, 'status': 'queued'})
    mock_service(monkeypatch, response)
    monkeypatch.setattr(sys, 'argv', ['reference_cli.py', 'visual-retry', SEARCH_ID, '--min-score', '90', '--no-discover-following'])
    assert reference_cli.main() == 0 and calls == ['GET', 'POST']


def test_cli_run_precision_forwards_without_running_pipeline(monkeypatch, capsys):
    import app
    captured = []
    monkeypatch.setattr(app, 'make_job', lambda body: captured.append(body) or {'id': SEARCH_ID})
    monkeypatch.setattr(app, 'execute_job', lambda *args: {'id': SEARCH_ID, 'status': 'complete', 'items': []})
    monkeypatch.setattr(sys, 'argv', ['reference_cli.py', 'run', '--brief', '海报参考', '--source', 'behance',
        '--source-url', 'https://www.behance.net/designer', '--precision', '--exclude', '摄影',
        '--discover-following', '--max-following-authors', '2', '--no-eagle'])
    assert reference_cli.main() == 0
    assert captured[0].precision.enabled is True and captured[0].precision.exclude == '摄影'
    assert captured[0].discover_following is True and captured[0].max_following_authors == 2
    assert captured[0].eagle_import is False


def test_cli_feedback_uses_fixed_route(monkeypatch, capsys):
    def response(request):
        assert request.method == 'POST' and request.url.path == f'/api/visual-searches/{SEARCH_ID}/feedback'
        assert json.loads(request.content) == {'result_id': 'candidate', 'vote': 'dislike', 'reason': '版式太挤'}
        return httpx.Response(200, json={'id': SEARCH_ID, 'status': 'complete'})
    mock_service(monkeypatch, response)
    monkeypatch.setattr(sys, 'argv', ['reference_cli.py', 'visual-feedback', SEARCH_ID, '--result-id', 'candidate',
                                     '--vote', 'dislike', '--reason', '版式太挤'])
    assert reference_cli.main() == 0


def test_cli_invalid_precision_rejected_before_upload_or_search(monkeypatch):
    mock_service(monkeypatch, lambda request: pytest.fail('invalid options must not request HTTP'))
    monkeypatch.setattr(sys, 'argv', ['reference_cli.py', 'visual-search', '--text', '海报', '--min-score', '101'])
    with pytest.raises(SystemExit) as error:
        reference_cli.main()
    assert error.value.code == 2


@pytest.mark.parametrize('command, options, expected_path', [
    ('visual-search', ['--text', '批次海报', '--limit', '200'], '/api/visual-searches'),
    ('visual-retry', [SEARCH_ID], f'/api/visual-searches/{SEARCH_ID}/external'),
])
@pytest.mark.parametrize('batch_count', [1, 3, 10])
def test_cli_visual_batch_count_is_forwarded_once_without_changing_limit(
        monkeypatch, capsys, command, options, expected_path, batch_count):
    calls = []

    def response(request):
        calls.append((request.method, request.url.path))
        assert request.method == 'POST' and request.url.path == expected_path
        payload = json.loads(request.content)
        assert payload['batch_count'] == batch_count
        if command == 'visual-search':
            assert payload['limit'] == 200
        return httpx.Response(200, json={'id': SEARCH_ID, 'status': 'queued'})

    mock_service(monkeypatch, response)
    monkeypatch.setattr(sys, 'argv', ['reference_cli.py', command, *options, '--batch-count', str(batch_count)])
    assert reference_cli.main() == 0 and len(calls) == 1


def test_cli_visual_search_defaults_to_one_batch(monkeypatch, capsys):
    def response(request):
        assert json.loads(request.content)['batch_count'] == 1
        return httpx.Response(200, json={'id': SEARCH_ID, 'status': 'queued'})

    mock_service(monkeypatch, response)
    monkeypatch.setattr(sys, 'argv', ['reference_cli.py', 'visual-search', '--text', '批次海报'])
    assert reference_cli.main() == 0


@pytest.mark.parametrize('batch_count', [None, 3, 10])
def test_cli_run_forwards_batch_count_to_job_without_running_pipeline(monkeypatch, capsys, batch_count):
    import app
    captured = []
    monkeypatch.setattr(app, 'make_job', lambda body: captured.append(body) or {'id': SEARCH_ID})
    monkeypatch.setattr(app, 'execute_job', lambda *args: {'id': SEARCH_ID, 'status': 'complete', 'items': []})
    options = [] if batch_count is None else ['--batch-count', str(batch_count)]
    monkeypatch.setattr(sys, 'argv', ['reference_cli.py', 'run', '--brief', '批次海报', '--no-eagle', *options])
    assert reference_cli.main() == 0
    assert captured[0].batch_count == (1 if batch_count is None else batch_count)
    assert captured[0].limit == 24 and captured[0].eagle_import is False


@pytest.mark.parametrize('command, options', [
    ('run', ['--brief', '批次海报', '--no-eagle']),
    ('visual-search', ['--text', '批次海报']),
    ('visual-retry', [SEARCH_ID]),
])
@pytest.mark.parametrize('value', ['0', '11', '-1', '1.5', 'true', '1.0'])
def test_cli_rejects_invalid_batch_count_before_pipeline_or_http(monkeypatch, command, options, value):
    import app
    monkeypatch.setattr(app, 'make_job', lambda _: pytest.fail('invalid count must not create a job'))
    mock_service(monkeypatch, lambda request: pytest.fail('invalid count must not request HTTP'))
    monkeypatch.setattr(sys, 'argv', ['reference_cli.py', command, *options, '--batch-count', value])
    with pytest.raises(SystemExit) as error:
        reference_cli.main()
    assert error.value.code == 2


@pytest.mark.parametrize('command', ['visual-cancel', 'visual-show'])
def test_cli_waits_for_cancel_acknowledgement_and_keeps_existing_results(monkeypatch, capsys, command):
    calls = []

    def response(request):
        calls.append((request.method, request.url.path))
        if len(calls) == 1:
            expected_path = f'/api/visual-searches/{SEARCH_ID}' + ('/cancel' if command == 'visual-cancel' else '')
            assert request.url.path == expected_path
            assert request.method == ('POST' if command == 'visual-cancel' else 'GET')
            return httpx.Response(200, json={'id': SEARCH_ID, 'status': 'cancel_requested',
                'cancel_requested': True, 'external': {'items': [{'id': 'saved'}]}})
        assert request.method == 'GET' and request.url.path == f'/api/visual-searches/{SEARCH_ID}'
        return httpx.Response(200, json={'id': SEARCH_ID, 'status': 'cancelled',
            'external': {'items': [{'id': 'saved'}]}})

    mock_service(monkeypatch, response)
    monkeypatch.setattr(reference_cli.time, 'sleep', lambda _: None)
    monkeypatch.setattr(sys, 'argv', ['reference_cli.py', command, SEARCH_ID, '--wait'])
    assert reference_cli.main() == 0 and len(calls) == 2
    output = json.loads(capsys.readouterr().out)
    assert output['status'] == 'cancelled' and output['external']['items'] == [{'id': 'saved'}]


def test_cli_cancel_without_wait_returns_pending_intent_once(monkeypatch, capsys):
    calls = []

    def response(request):
        calls.append((request.method, request.url.path))
        return httpx.Response(200, json={'id': SEARCH_ID, 'status': 'cancel_requested'})

    mock_service(monkeypatch, response)
    monkeypatch.setattr(sys, 'argv', ['reference_cli.py', 'visual-cancel', SEARCH_ID])
    assert reference_cli.main() == 0
    assert json.loads(capsys.readouterr().out)['status'] == 'cancel_requested'
    assert calls == [('POST', f'/api/visual-searches/{SEARCH_ID}/cancel')]


def test_cli_cancel_rejects_path_injection_without_http(monkeypatch):
    mock_service(monkeypatch, lambda request: pytest.fail('invalid ID must not request HTTP'))
    monkeypatch.setattr(sys, 'argv', ['reference_cli.py', 'visual-cancel', '../settings'])
    with pytest.raises(SystemExit) as error:
        reference_cli.main()
    assert error.value.code == 2
