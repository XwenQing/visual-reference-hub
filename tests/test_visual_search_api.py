"""Visual search contracts: local availability, editable external terms and selection."""
import time
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

import app


@pytest.fixture
def visual_api(tmp_path, monkeypatch):
    import eagle_collections
    monkeypatch.setattr(app, 'DATA', tmp_path)
    monkeypatch.setattr(app, 'VISUAL_ROOT', tmp_path / 'visual-searches')
    monkeypatch.setattr(app, 'VISUAL_RESULTS', {})
    monkeypatch.setattr(app, 'VISUAL_CONTEXT', {})
    monkeypatch.setattr(app, 'CANCEL', {})
    queue = Mock()
    monkeypatch.setattr(app, 'VISUAL_QUEUE', queue)
    eagle = Mock()
    eagle.__enter__ = Mock(return_value=eagle)
    eagle.__exit__ = Mock(return_value=False)
    eagle.visual_search.return_value = {
        'items': [{'id': 'eagle-one', 'title': '本地包装', 'visual_score': 0.8}],
        'total': 1, 'scanned_count': 150, 'truncated': False,
        'library_key': 'lib',
    }
    eagle.resolve_target.return_value = {'library_path': '/fixture/eagle.library'}
    monkeypatch.setattr(eagle_collections, 'EagleCollections', Mock(return_value=eagle))
    with TestClient(app.app) as client:
        yield client, eagle, queue


def search(client, **kwargs):
    response = client.post('/api/visual-searches', json={'text': '咖啡包装', 'targets': ['eagle', 'external'], **kwargs})
    assert response.status_code == 200, response.text
    return response.json()


def install_collector(monkeypatch, calls):
    def collect(job_id, request):
        calls.append(request)
        job = app.read_job(job_id)
        job.update(status='complete', items=[{'id': 'external-one', 'title': '外部包装',
            'local_path': '/private/reference.png', 'starred': False}])
        app.write_job(job)
        return job
    monkeypatch.setattr(app, 'execute_job', collect)


def finished_search(client):
    record = search(client)
    job = app.make_job(app.NewJob(brief='咖啡包装', ai_mode='none', eagle_import=False))
    job.update(status='complete', items=[{'id': 'external-one', 'title': '外部包装'},
                                       {'id': 'external-two', 'title': '另一包装'}])
    app.write_job(job)
    record.update(status='complete', external_job_id=job['id'],
                  external_results=app.public_job(job)['items'],
                  external={'status': 'complete', 'items': app.public_job(job)['items'], 'total': 2})
    app.VISUAL_RESULTS[record['id']] = (time.time(), record)
    return record, job


def test_local_results_are_returned_before_external_worker(visual_api):
    client, eagle, queue = visual_api
    result = search(client)
    assert result['status'] == 'queued'
    assert result['eagle']['status'] == 'complete'
    assert result['local_results'][0]['id'] == 'eagle-one'
    assert result['scanned_count'] == 150
    assert result['external']['status'] == 'queued'
    queue.submit.assert_called_once_with(app._run_external_visual_search, result['id'])
    assert client.get(f"/api/visual-searches/{result['id']}").json() == result
    eagle.visual_search.assert_called_once_with(image_path=None, text='咖啡包装', library_key='', limit=60, offset=0)


@pytest.mark.parametrize('mode', ['api', 'codex'])
def test_model_failure_keeps_local_results_and_never_exposes_raw_errors(visual_api, monkeypatch, mode):
    import ai_engine
    import api_settings
    import model_api
    client, _, _ = visual_api
    model = Mock(side_effect=RuntimeError('/Users/private/query.png Authorization: sk-private-secret'))
    monkeypatch.setattr(ai_engine, 'plan_brief', model)
    monkeypatch.setattr(model_api, 'plan_brief', model)
    monkeypatch.setattr(api_settings, 'resolved_config', lambda: {'api_key': 'sk-private-secret'})
    result = search(client, ai_mode=mode)
    app._run_external_visual_search(result['id'])
    response = client.get(f"/api/visual-searches/{result['id']}")
    result = response.json()
    assert result['status'] == 'partial' and result['external']['status'] == 'failed'
    assert result['local_results'][0]['id'] == 'eagle-one'
    assert '补充描述' in result['warnings'][0]
    assert 'sk-private-secret' not in response.text
    assert '/Users/private' not in response.text


def test_api_configuration_failure_does_not_switch_to_codex(visual_api, monkeypatch):
    import ai_engine
    import api_settings
    client, _, _ = visual_api
    monkeypatch.setattr(api_settings, 'resolved_config', Mock(side_effect=ValueError('模型 API 配置无法读取，请重新保存设置')))
    planner = Mock()
    monkeypatch.setattr(ai_engine, 'plan_brief', planner)
    result = search(client, ai_mode='api')
    app._run_external_visual_search(result['id'])
    record = client.get(f"/api/visual-searches/{result['id']}").json()
    assert record['local_results'] == result['local_results']
    assert '配置无法读取' in record['warnings'][0]
    planner.assert_not_called()


@pytest.mark.parametrize('mode', ['api', 'codex'])
def test_external_model_plan_reuses_collectors_and_strips_local_paths(visual_api, monkeypatch, mode):
    import ai_engine
    import api_settings
    import model_api
    client, _, _ = visual_api
    calls = []
    install_collector(monkeypatch, calls)
    planner = Mock(return_value={'keywords': ['复古咖啡包装', 'vintage coffee packaging'],
                                'categories': ['包装'], 'intent': '咖啡包装'})
    monkeypatch.setattr(ai_engine, 'plan_brief', planner)
    monkeypatch.setattr(model_api, 'plan_brief', planner)
    monkeypatch.setattr(api_settings, 'resolved_config', lambda: {'api_key': 'fixture-secret'})
    result = search(client, ai_mode=mode, sources=['behance', 'x'])
    app._run_external_visual_search(result['id'])
    response = client.get(f"/api/visual-searches/{result['id']}")
    record = response.json()
    assert record['status'] == 'complete' and record['external']['total'] == 1
    assert record['keywords'] == ['复古咖啡包装', 'vintage coffee packaging']
    assert calls[0].sources == ['behance', 'x'] and calls[0].ai_mode == 'none'
    assert not calls[0].eagle_import
    assert calls[0].keywords == record['keywords']
    assert planner.call_args.kwargs['image_paths'] == []
    assert 'local_path' not in response.text and 'fixture-secret' not in response.text


@pytest.mark.parametrize('mode, query_kind', [('api', 'text'), ('codex', 'image'), ('api', 'hybrid')])
def test_huaban_visual_query_reaches_existing_collector_job(visual_api, monkeypatch, tmp_path, mode, query_kind):
    import ai_engine
    import api_settings
    import collectors
    import model_api

    client, _, _ = visual_api
    monkeypatch.delenv('HUABAN_BROWSER_CDP_PORT', raising=False)
    query_path = tmp_path / 'query.png'
    monkeypatch.setattr(app, '_uploaded_image_or_400', lambda _: {'path': str(query_path)})
    planner = Mock(return_value={'keywords': ['花瓣包装', 'packaging design'], 'intent': '包装参考'})
    monkeypatch.setattr(ai_engine, 'plan_brief', planner)
    monkeypatch.setattr(model_api, 'plan_brief', planner)
    monkeypatch.setattr(api_settings, 'resolved_config', lambda: {'api_key': 'fixture-secret'})
    collector = Mock(return_value=[collectors.Candidate('huaban', '花瓣包装参考',
        'https://hbimg.huaban.com/fixture.png', 'https://huaban.com/pins/123/')])
    monkeypatch.setattr(collectors, 'search_source', collector)
    monkeypatch.setattr(app, 'download_image', lambda candidate, *args: {
        'id': 'huaban-fixture', 'source': candidate.source, 'title': candidate.title,
        'source_url': candidate.source_url, 'local_path': '/private/fixture.png',
        'width': 480, 'height': 360, 'sha256': 'fixture-sha', 'dhash': '0' * 16,
        'analysis_status': 'pending', 'duplicate_sources': [],
    })

    result = search(client, sources=['huaban'], ai_mode=mode,
        text='' if query_kind == 'image' else '咖啡包装',
        image_id='a' * 32 if query_kind != 'text' else None)
    app._run_external_visual_search(result['id'])
    record = app.get_visual_search(result['id'])
    collector_job = app.read_job(record['external_job_id'])

    assert planner.call_args.args[1] == ['huaban']
    assert planner.call_args.kwargs['image_paths'] == ([] if query_kind == 'text' else [query_path])
    assert collector.call_args.args[:3] == ('huaban', ['花瓣包装', 'packaging design'], 180)
    assert collector_job['sources'] == ['huaban'] and collector_job['ai_mode'] == 'none'
    assert not collector_job['eagle_import']
    assert collector_job['source_results']['huaban']['downloaded'] == 1
    assert record['external']['status'] == 'complete' and record['external']['total'] == 1
    assert record['external']['items'][0]['source_url'] == 'https://huaban.com/pins/123/'
    assert 'local_path' not in record['external']['items'][0]
    assert record['local_results'] == result['local_results']


def test_manual_terms_skip_models_even_without_api_configuration(visual_api, monkeypatch):
    import api_settings
    client, _, _ = visual_api
    calls = []
    install_collector(monkeypatch, calls)
    config = Mock(side_effect=AssertionError('should not need model settings'))
    monkeypatch.setattr(api_settings, 'resolved_config', config)
    result = search(client, keywords=[' coffee packaging ', 'coffee packaging', '咖啡包装'])
    app._run_external_visual_search(result['id'])
    assert app.get_visual_search(result['id'])['status'] == 'complete'
    assert calls[0].keywords == ['coffee packaging', '咖啡包装']
    config.assert_not_called()


def test_model_disabled_image_search_requires_descriptive_words(visual_api, monkeypatch, tmp_path):
    client, _, _ = visual_api
    query = tmp_path / 'query.png'
    query.write_bytes(b'query-fixture')
    monkeypatch.setattr(app, '_uploaded_image_or_400', lambda image_id: {'path': str(query)})
    result = search(client, text='', image_id='a' * 32, ai_mode='none')
    app._run_external_visual_search(result['id'])
    record = app.get_visual_search(result['id'])
    assert record['external']['status'] == 'failed'
    assert '请填写文字描述' in record['warnings'][0]
    assert 'visual reference' not in str(record)


@pytest.mark.parametrize('sources', [['artstation'], ['huaban'], list(app.SOURCES)])
def test_retry_edited_words_preserves_local_recall_and_uses_new_sources(visual_api, monkeypatch, sources):
    client, eagle, _ = visual_api
    record, _ = finished_search(client)
    response = client.post(f"/api/visual-searches/{record['id']}/external", json={
        'keywords': [' 日式包装 ', 'japanese packaging'], 'sources': sources, 'ai_mode': 'codex'})
    assert response.status_code == 200
    queued = response.json()
    assert queued['status'] == 'queued' and queued['local_results'] == record['local_results']
    assert 'external_job_id' not in queued and not queued['external_results']
    calls = []
    install_collector(monkeypatch, calls)
    app._run_external_visual_search(record['id'])
    assert calls[0].keywords == ['日式包装', 'japanese packaging']
    assert calls[0].sources == sources
    eagle.visual_search.assert_called_once()


def test_retry_after_model_failure_rereads_image_with_added_text(visual_api, monkeypatch, tmp_path):
    import ai_engine
    client, _, _ = visual_api
    record, _ = finished_search(client)
    query = tmp_path / 'query.png'
    query.write_bytes(b'query-fixture')
    app.VISUAL_CONTEXT[record['id']]['query_path'] = str(query)
    planner = Mock(return_value={'keywords': ['极简包装', 'minimal packaging'], 'intent': '极简包装', 'categories': ['包装']})
    monkeypatch.setattr(ai_engine, 'plan_brief', planner)
    calls = []
    install_collector(monkeypatch, calls)
    response = client.post(f"/api/visual-searches/{record['id']}/external", json={
        'keywords': [], 'text': '保留配色，寻找极简包装', 'ai_mode': 'codex'})
    assert response.status_code == 200
    app._run_external_visual_search(record['id'])
    assert planner.call_args.args[0] == '保留配色，寻找极简包装'
    assert planner.call_args.kwargs['image_paths'] == [query]
    assert app.get_visual_search(record['id'])['local_results'] == record['local_results']


def test_retry_while_external_running_is_rejected(visual_api):
    client, _, queue = visual_api
    record = search(client)
    response = client.post(f"/api/visual-searches/{record['id']}/external", json={'keywords': ['包装']})
    assert response.status_code == 409
    assert queue.submit.call_count == 1


@pytest.mark.parametrize('body', [{'sources': []}, {'sources': ['unknown']}, {'ai_mode': 'fallback'},
                                 {'keywords': ['x' * 201]}, {'keywords': ['x'] * 13}])
def test_invalid_retry_configuration_is_rejected(visual_api, body):
    client, _, _ = visual_api
    record, _ = finished_search(client)
    assert client.post(f"/api/visual-searches/{record['id']}/external", json=body).status_code == 422


def test_visual_import_accepts_frontend_target_names_and_only_selected_external_ids(visual_api, monkeypatch):
    client, eagle, _ = visual_api
    record, job = finished_search(client)
    queue = Mock()
    monkeypatch.setattr(app, 'EAGLE_QUEUE', queue)
    response = client.post(f"/api/visual-searches/{record['id']}/import-eagle", json={
        'result_ids': ['external-two', 'external-two'], 'items': [{'id': 'external-two', 'local_path': '/forged/file'}],
        'eagle_folder_id': 'root', 'eagle_folder_name': '', 'library_key': 'lib'})
    assert response.status_code == 200
    eagle.resolve_target.assert_called_once_with('root', '', 'lib')
    queue.submit.assert_called_once_with(app.run_eagle, job['id'], '', 'complete', ['external-two'])
    saved = app.read_job(job['id'])
    assert saved['status'] == 'syncing'
    assert [item['id'] for item in saved['items']] == ['external-one', 'external-two']
    assert saved['eagle_library_path'] == '/fixture/eagle.library'
    assert saved['eagle']['total'] == 1
    assert '/forged/file' not in str(saved)
    assert client.post(f"/api/visual-searches/{record['id']}/import-eagle", json={
        'result_ids': ['external-one']}).status_code == 409


@pytest.mark.parametrize('ids, status', [([], 422), (['eagle-one'], 400), (['another-search'], 400)])
def test_visual_import_rejects_empty_local_or_forged_selection(visual_api, monkeypatch, ids, status):
    client, _, _ = visual_api
    record, _ = finished_search(client)
    queue = Mock()
    monkeypatch.setattr(app, 'EAGLE_QUEUE', queue)
    assert client.post(f"/api/visual-searches/{record['id']}/import-eagle", json={'result_ids': ids}).status_code == status
    queue.submit.assert_not_called()


def test_visual_import_cannot_retarget_bound_eagle_state(visual_api, monkeypatch):
    client, _, _ = visual_api
    record, job = finished_search(client)
    import json
    directory = app.job_dir(job['id']) / 'eagle'
    directory.mkdir()
    (directory / 'state.json').write_text(json.dumps({'root_folder': {'id': 'original', 'name': '原合集'},
        'subfolder_id': '', 'library_path': '/fixture/eagle.library', 'target_mode': 'existing'}))
    original = (app.job_dir(job['id']) / 'job.json').read_bytes()
    queue = Mock()
    monkeypatch.setattr(app, 'EAGLE_QUEUE', queue)
    response = client.post(f"/api/visual-searches/{record['id']}/import-eagle", json={
        'result_ids': ['external-one'], 'folder_id': 'other', 'library_key': 'lib'})
    assert response.status_code == 409
    assert (app.job_dir(job['id']) / 'job.json').read_bytes() == original
    queue.submit.assert_not_called()


@pytest.mark.parametrize('fails', [False, True])
def test_selected_eagle_import_never_discards_unselected_items(visual_api, monkeypatch, fails):
    import eagle_bridge
    client, _, _ = visual_api
    _, job = finished_search(client)
    eagle = Mock()
    eagle.__enter__ = Mock(return_value=eagle)
    eagle.__exit__ = Mock(return_value=False)
    if fails:
        eagle.sync_job.side_effect = RuntimeError('Eagle 未打开')
    else:
        eagle.sync_job.return_value = {'status': 'complete', 'total': 1, 'confirmed': 1, 'newly_submitted': 1}
    monkeypatch.setattr(eagle_bridge, 'EagleClient', Mock(return_value=eagle))
    result = app.run_eagle(job['id'], selected_ids=['external-two'])
    assert [item['id'] for item in eagle.sync_job.call_args.args[0]['items']] == ['external-two']
    saved = app.read_job(job['id'])
    assert [item['id'] for item in saved['items']] == ['external-one', 'external-two']
    assert result['total'] == 1
    assert saved['status'] == ('partial' if fails else 'complete')
    if not fails:
        assert result['result_ids'] == ['external-two']
        app.run_eagle(job['id'], selected_ids=['external-one'])
        assert len(app.read_job(job['id'])['items']) == 2


def test_saved_external_favorite_is_reflected_in_visual_get(visual_api):
    client, _, _ = visual_api
    record, job = finished_search(client)
    response = client.patch(f"/api/jobs/{job['id']}/items/external-one", json={'starred': True})
    assert response.status_code == 200
    result = client.get(f"/api/visual-searches/{record['id']}").json()
    assert result['external_results'][0]['starred']
    assert result['external']['items'][0]['starred']


def test_expired_visual_search_cannot_be_read_retried_or_imported(visual_api):
    client, _, _ = visual_api
    record, _ = finished_search(client)
    app.VISUAL_RESULTS[record['id']] = (time.time() - 3601, record)
    assert client.get(f"/api/visual-searches/{record['id']}").status_code == 404
    assert client.post(f"/api/visual-searches/{record['id']}/external", json={'keywords': ['包装']}).status_code == 404
    assert client.post(f"/api/visual-searches/{record['id']}/import-eagle", json={'result_ids': ['external-one']}).status_code == 404


def test_external_target_requires_at_least_one_source(visual_api):
    client, _, _ = visual_api
    response = client.post('/api/visual-searches', json={'text': '包装', 'targets': ['external'], 'sources': []})
    assert response.status_code == 422
    assert client.post('/api/visual-searches', json={'text': '包装', 'targets': ['eagle'], 'sources': []}).status_code == 200


def test_visual_poll_exposes_incremental_downloads_without_waiting_for_worker(visual_api):
    client, _, _ = visual_api
    record, job = finished_search(client)
    record.update(status='searching', external_results=[], external={'status': 'searching', 'items': [], 'total': 0})
    app.VISUAL_RESULTS[record['id']] = (time.time(), record)
    job.update(status='downloading', items=[{'id': 'external-one', 'title': '已下载参考', 'local_path': '/private/asset.png'}],
               progress={'message': '已保存 1 张图片', 'done': 1, 'total': 60},
               source_results={'pinterest': {'found': 10, 'downloaded': 1}})
    app.write_job(job)
    response = client.get(f"/api/visual-searches/{record['id']}")
    result = response.json()
    assert result['status'] == 'searching'
    assert result['external']['status'] == 'searching'
    assert result['external']['items'] == result['external_results']
    assert result['external']['progress']['done'] == 1
    assert result['external']['source_results']['pinterest']['downloaded'] == 1
    assert result['external']['total'] == 1
    assert 'local_path' not in response.text and '/private/asset.png' not in response.text
    assert record['external']['items'] == []
    job['items'].append({'id': 'external-two', 'title': '第二张'})
    job.update(status='complete', progress={'message': '已保存 2 张参考图', 'done': 2, 'total': 60})
    app.write_job(job)
    complete = client.get(f"/api/visual-searches/{record['id']}").json()
    assert complete['status'] == 'complete' and complete['external']['total'] == 2


def test_upload_context_paths_are_never_exposed_by_search_response(visual_api, monkeypatch, tmp_path):
    client, _, _ = visual_api
    path = tmp_path / 'private-query.png'
    monkeypatch.setattr(app, '_uploaded_image_or_400', lambda _: {'path': str(path)})
    record = search(client, image_id='a' * 32, targets=['eagle'])
    assert str(path) not in str(record)
    assert app.VISUAL_CONTEXT[record['id']]['query_path'] == str(path)
    # A caller mutating its response must not alter the retained result record.
    result = app.get_visual_search(record['id'])
    result['eagle']['items'].clear()
    assert len(app.get_visual_search(record['id'])['eagle']['items']) == 1


def test_keyword_only_query_reuses_terms_for_eagle_text_recall(visual_api):
    client, eagle, _ = visual_api
    record = search(client, text='', targets=['eagle'], keywords=['黑色', '咖啡包装'])
    assert record['query']['local_text'] == '黑色 咖啡包装'
    assert eagle.visual_search.call_args.kwargs['text'] == '黑色 咖啡包装'


def test_crop_without_image_is_rejected(visual_api):
    client, _, _ = visual_api
    response = client.post('/api/visual-searches', json={
        'text': '包装', 'crop': {'x': 0, 'y': 0, 'width': 0.5, 'height': 0.5}})
    assert response.status_code == 422


def test_single_character_text_can_be_used_for_external_collection(visual_api, monkeypatch):
    client, _, _ = visual_api
    calls = []
    install_collector(monkeypatch, calls)
    record = search(client, text='猫', ai_mode='none')
    app._run_external_visual_search(record['id'])
    assert app.get_visual_search(record['id'])['external']['status'] == 'complete'
    assert calls[0].keywords == ['猫']
    assert calls[0].brief == '寻找猫'


def save_query_image(color='red'):
    import io
    from PIL import Image
    from image_features import save_uploaded_image
    raw = io.BytesIO()
    Image.new('RGB', (80, 60), color).save(raw, 'PNG')
    return save_uploaded_image(raw.getvalue(), app.DATA)


@pytest.mark.parametrize('count', [1, 2, 4])
def test_multi_image_query_resolves_every_crop_and_scans_eagle_once(visual_api, count):
    from PIL import Image
    client, eagle, queue = visual_api
    uploads = [save_query_image() for _ in range(count)]
    crop = {'x': 0.25, 'y': 0, 'width': 0.5, 'height': 1}
    images = [{'image_id': upload['image_id'], 'crop': crop if index % 2 == 0 else None}
              for index, upload in enumerate(uploads)]
    record = search(client, images=images, targets=['eagle'])
    assert record['image_count'] == record['query']['image_count'] == count
    assert record['query']['images'] == images
    assert record['query']['image_id'] is None and record['query']['crop'] is None
    kwargs = eagle.visual_search.call_args.kwargs
    assert 'image_path' not in kwargs and len(kwargs['image_paths']) == count
    for index, path in enumerate(kwargs['image_paths']):
        with Image.open(path) as image:
            assert image.size == ((40, 60) if index % 2 == 0 else (80, 60))
    assert app.VISUAL_CONTEXT[record['id']]['query_paths'] == kwargs['image_paths']
    assert all(path not in str(record) for path in kwargs['image_paths'])
    eagle.visual_search.assert_called_once()
    queue.submit.assert_not_called()


def test_legacy_single_image_crop_remains_single_crop_and_single_path(visual_api):
    from PIL import Image
    client, eagle, _ = visual_api
    upload = save_query_image()
    crop = {'x': 0, 'y': 0, 'width': 0.5, 'height': 1}
    record = search(client, image_id=upload['image_id'], crop=crop, targets=['eagle'])
    kwargs = eagle.visual_search.call_args.kwargs
    assert 'image_paths' not in kwargs
    with Image.open(kwargs['image_path']) as image:
        assert image.size == (40, 60)
    assert record['query']['images'] == [{'image_id': upload['image_id'], 'crop': crop}]
    assert record['image_count'] == 1


@pytest.mark.parametrize('body', [
    {'images': []},
    {'images': [{'image_id': format(index, '032x')} for index in range(5)]},
    {'images': [{'image_id': 'a' * 32}, {'image_id': 'a' * 32}]},
    {'images': [{'image_id': 'invalid'}]},
    {'images': [{'image_id': ''}]},
    {'images': [{'image_id': 'a' * 32, 'crop': {'x': 0, 'y': 0, 'width': 1}}]},
    {'images': [{'image_id': 'a' * 32, 'crop': {'x': 0.5, 'y': 0, 'width': 1, 'height': 1}}]},
    {'images': [{'image_id': 'a' * 32}], 'image_id': 'b' * 32},
    {'images': [{'image_id': 'a' * 32}], 'crop': {'x': 0, 'y': 0, 'width': 1, 'height': 1}},
])
def test_multi_image_invalid_contract_fails_before_local_or_external_search(visual_api, body):
    client, eagle, queue = visual_api
    response = client.post('/api/visual-searches', json={'text': '包装', **body})
    assert response.status_code == 422
    eagle.visual_search.assert_not_called()
    queue.submit.assert_not_called()


@pytest.mark.parametrize('invalid', ['missing', 'expired'])
def test_any_missing_or_expired_multi_image_rejects_whole_query(visual_api, invalid):
    import json
    client, eagle, queue = visual_api
    uploads = [save_query_image(), save_query_image()]
    image_id = 'a' * 32
    if invalid == 'expired':
        image_id = uploads[1]['image_id']
        metadata_path = Path(uploads[1]['path']).parent / 'metadata.json'
        metadata = json.loads(metadata_path.read_text())
        metadata['expires_at_epoch'] = time.time() - 1
        metadata_path.write_text(json.dumps(metadata))
    response = client.post('/api/visual-searches', json={'text': '包装', 'targets': ['eagle', 'external'],
        'images': [{'image_id': uploads[0]['image_id']}, {'image_id': image_id}]})
    assert response.status_code == 400
    eagle.visual_search.assert_not_called()
    queue.submit.assert_not_called()
    assert not app.VISUAL_RESULTS and not app.VISUAL_CONTEXT


@pytest.mark.parametrize('mode', ['api', 'codex'])
def test_multi_image_external_models_receive_all_cropped_paths_in_order(visual_api, monkeypatch, mode):
    import ai_engine
    import api_settings
    import model_api
    client, eagle, _ = visual_api
    uploads = [save_query_image(color) for color in ['red', 'blue', 'green', 'yellow']]
    images = [{'image_id': upload['image_id'], 'crop': {'x': 0, 'y': 0, 'width': 0.5, 'height': 1}}
              for upload in uploads]
    planner = Mock(return_value={'keywords': ['融合版式', 'combined layout'], 'intent': '共同视觉方向'})
    monkeypatch.setattr(ai_engine, 'plan_brief', planner)
    monkeypatch.setattr(model_api, 'plan_brief', planner)
    monkeypatch.setattr(api_settings, 'resolved_config', lambda: {'api_key': 'fixture-secret'})
    calls = []
    install_collector(monkeypatch, calls)
    record = search(client, text='综合配色与构图', images=images, ai_mode=mode, sources=['huaban'])
    expected = eagle.visual_search.call_args.kwargs['image_paths']
    app._run_external_visual_search(record['id'])
    assert planner.call_args.kwargs['image_paths'] == [Path(path) for path in expected]
    assert planner.call_args.args[0] == '综合配色与构图'
    assert calls[0].sources == ['huaban'] and not calls[0].eagle_import
    result = app.get_visual_search(record['id'])
    assert result['local_results'] == record['local_results'] and result['image_count'] == 4


@pytest.mark.parametrize('mode', ['api', 'codex'])
def test_multi_image_model_failure_keeps_local_and_retry_rereads_all_images(visual_api, monkeypatch, mode):
    import ai_engine
    import api_settings
    import model_api
    client, eagle, _ = visual_api
    uploads = [save_query_image(), save_query_image('blue')]
    planner = Mock(side_effect=RuntimeError('private-provider-diagnostic'))
    monkeypatch.setattr(ai_engine, 'plan_brief', planner)
    monkeypatch.setattr(model_api, 'plan_brief', planner)
    monkeypatch.setattr(api_settings, 'resolved_config', lambda: {'api_key': 'fixture-secret'})
    images = [{'image_id': upload['image_id']} for upload in uploads]
    record = search(client, images=images, ai_mode=mode)
    paths = [Path(path) for path in app.VISUAL_CONTEXT[record['id']]['query_paths']]
    app._run_external_visual_search(record['id'])
    failed = app.get_visual_search(record['id'])
    assert failed['status'] == 'partial' and failed['local_results'] == record['local_results']
    assert 'private-provider' not in str(failed)
    response = client.post(f"/api/visual-searches/{record['id']}/external", json={'text': '共同配色，保留文字排版'})
    assert response.status_code == 200
    planner.side_effect = None
    planner.return_value = {'keywords': ['融合排版', 'combined layout'], 'intent': '共同版式'}
    calls = []
    install_collector(monkeypatch, calls)
    app._run_external_visual_search(record['id'])
    assert planner.call_count == 2
    assert planner.call_args.kwargs['image_paths'] == paths
    assert planner.call_args.args[0] == '共同配色，保留文字排版'
    assert app.get_visual_search(record['id'])['local_results'] == record['local_results']
    eagle.visual_search.assert_called_once()


@pytest.mark.parametrize('invalid', ['expired', 'missing_crop'])
def test_multi_image_retry_checks_every_image_and_terms_can_retry_without_images(visual_api, monkeypatch, invalid):
    import json
    client, eagle, _ = visual_api
    uploads = [save_query_image(), save_query_image()]
    images = [{'image_id': upload['image_id'], 'crop': {'x': 0, 'y': 0, 'width': 0.5, 'height': 1}}
              for upload in uploads]
    record = search(client, images=images, targets=['eagle'])
    if invalid == 'expired':
        metadata_path = Path(uploads[1]['path']).parent / 'metadata.json'
        metadata = json.loads(metadata_path.read_text())
        metadata['expires_at_epoch'] = time.time() - 1
        metadata_path.write_text(json.dumps(metadata))
    else:
        Path(app.VISUAL_CONTEXT[record['id']]['query_paths'][1]).unlink()
    failed = client.post(f"/api/visual-searches/{record['id']}/external", json={'text': '补充版式描述'})
    assert failed.status_code == 400
    assert app.get_visual_search(record['id']) == record
    retry = client.post(f"/api/visual-searches/{record['id']}/external", json={'keywords': ['edited layout']})
    assert retry.status_code == 200
    calls = []
    install_collector(monkeypatch, calls)
    app._run_external_visual_search(record['id'])
    result = app.get_visual_search(record['id'])
    assert result['external']['status'] == 'complete' and calls[0].keywords == ['edited layout']
    assert result['local_results'] == record['local_results']
    eagle.visual_search.assert_called_once()
