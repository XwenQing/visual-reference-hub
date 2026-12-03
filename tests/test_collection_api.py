import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

import app


@pytest.fixture
def collection_api(tmp_path, monkeypatch):
    import eagle_collections
    monkeypatch.setattr(app, 'DATA', tmp_path)
    app.CANCEL.clear()
    fake = Mock()
    fake.__enter__ = Mock(return_value=fake)
    fake.__exit__ = Mock(return_value=False)
    factory = Mock(return_value=fake)
    monkeypatch.setattr(eagle_collections, 'EagleCollections', factory)
    with TestClient(app.app) as client:
        yield client, fake, tmp_path


def test_collection_routes_read_and_mutate_eagle_with_library_identity(collection_api):
    client, eagle, _ = collection_api
    eagle.overview.return_value = {'library_key': 'lib', 'collections': []}
    assert client.get('/api/eagle/collections').json()['library_key'] == 'lib'
    eagle.detail.return_value = {'folder': {'id': 'root'}, 'items': []}
    assert client.get('/api/eagle/collections/root').json()['folder']['id'] == 'root'
    eagle.create.return_value = {'id': 'child', 'name': '构图'}
    assert client.post('/api/eagle/collections', json={
        'name': '构图', 'description': '构图参考', 'parent_id': 'root', 'library_key': 'lib'
    }).json()['id'] == 'child'
    eagle.create.assert_called_once_with(name='构图', description='构图参考', parent_id='root', library_key='lib')
    eagle.update.return_value = {'id': 'child', 'description': '新的描述'}
    assert client.patch('/api/eagle/collections/child', json={
        'description': '新的描述', 'library_key': 'lib'
    }).status_code == 200
    eagle.update.assert_called_once_with('child', description='新的描述', library_key='lib')
    eagle.star.return_value = {'id': 'image1', 'starred': True}
    assert client.patch('/api/eagle/items/image1', json={'starred': True, 'library_key': 'lib'}).json()['starred']
    eagle.star.assert_called_once_with('image1', starred=True, library_key='lib')


def test_collection_mutations_require_library_identity_and_reject_cross_origin(collection_api):
    client, eagle, _ = collection_api
    assert client.post('/api/eagle/collections', json={'name': '项目'}).status_code == 422
    assert client.patch('/api/eagle/items/image1', json={'starred': True}).status_code == 422
    assert client.post('/api/eagle/collections', json={'name': '项目', 'library_key': 'lib'},
                       headers={'Origin': 'https://external.example'}).status_code == 403
    eagle.create.assert_not_called()
    eagle.star.assert_not_called()


def test_eagle_unavailable_does_not_return_success(collection_api):
    from eagle_bridge import EagleError
    client, eagle, _ = collection_api
    eagle.overview.side_effect = EagleError('无法连接 Eagle')
    response = client.get('/api/eagle/collections')
    assert response.status_code == 400
    assert response.json()['detail'] == '无法连接 Eagle'


def test_cross_collection_search_forwards_query_library_and_pagination(collection_api):
    client, eagle, _ = collection_api
    result = {'library_name': '素材库', 'library_key': 'lib', 'query': '红色 包装',
              'items': [{'id': 'one', 'memberships': [{'id': 'child', 'name': '包装', 'path': '项目 / 包装'}]}],
              'total': 81, 'offset': 60, 'limit': 60, 'has_more': False, 'truncated': True, 'scanned_count': 2000}
    eagle.search.return_value = result
    response = client.get('/api/eagle/search', params={'q': '红色 包装', 'library_key': 'lib', 'limit': 60, 'offset': 60})
    assert response.status_code == 200
    assert response.json() == result
    eagle.search.assert_called_once_with('红色 包装', library_key='lib', limit=60, offset=60)
    eagle.create.assert_not_called()
    eagle.star.assert_not_called()


@pytest.mark.parametrize('params', [{}, {'q': ''}, {'q': 'x' * 201}, {'q': '包装', 'limit': 0},
                                     {'q': '包装', 'limit': 201}, {'q': '包装', 'offset': -1},
                                     {'q': '包装', 'offset': 10001}, {'q': '包装', 'library_key': 'x' * 101}])
def test_cross_collection_search_rejects_invalid_query_parameters(collection_api, params):
    client, eagle, _ = collection_api
    assert client.get('/api/eagle/search', params=params).status_code == 422
    eagle.search.assert_not_called()


def test_cross_collection_search_reports_eagle_failure(collection_api):
    from eagle_bridge import EagleError
    client, eagle, _ = collection_api
    eagle.search.side_effect = EagleError('Eagle 素材库已切换')
    response = client.get('/api/eagle/search', params={'q': '包装', 'library_key': 'old'})
    assert response.status_code == 400
    assert response.json()['detail'] == 'Eagle 素材库已切换'


def test_search_result_collection_jump_pins_library(collection_api):
    client, eagle, _ = collection_api
    eagle.detail.return_value = {'library_key': 'lib', 'folder': {'id': 'child'}}
    assert client.get('/api/eagle/collections/child?library_key=lib').status_code == 200
    eagle.detail.assert_called_once_with('child', library_key='lib')


def test_eagle_media_uses_validated_manager_path_and_library_key(collection_api):
    client, eagle, directory = collection_api
    image = directory / 'fixture.png'
    image.write_bytes(b'fixture-image')
    eagle.media_path.return_value = image
    response = client.get('/api/eagle/items/image1/thumbnail?library_key=lib')
    assert response.content == b'fixture-image'
    eagle.media_path.assert_called_once_with('image1', thumbnail=True, library_key='lib')


def test_new_job_pins_selected_eagle_collection_before_queue(collection_api, monkeypatch):
    client, eagle, directory = collection_api
    eagle.resolve_target.return_value = {'library_path': '/fixture/eagle.library', 'library_key': 'lib',
                                         'folder_id': 'root', 'subfolder_id': 'child'}
    queue = Mock()
    monkeypatch.setattr(app, 'QUEUE', queue)
    response = client.post('/api/jobs', json={'brief': '包装参考', 'ai_mode': 'none',
        'eagle_folder_id': 'root', 'eagle_subfolder_id': 'child', 'eagle_library_key': 'lib'})
    assert response.status_code == 200
    public = response.json()
    assert public['eagle_folder_id'] == 'root' and 'eagle_library_path' not in public
    assert app.read_job(public['id'])['eagle_library_path'] == '/fixture/eagle.library'
    eagle.resolve_target.assert_called_once_with('root', 'child', 'lib')
    queue.submit.assert_called_once()


def test_invalid_target_cannot_start_collection(collection_api, monkeypatch):
    from eagle_bridge import EagleError
    client, eagle, _ = collection_api
    queue = Mock()
    monkeypatch.setattr(app, 'QUEUE', queue)
    eagle.resolve_target.side_effect = EagleError('当前素材库已切换')
    response = client.post('/api/jobs', json={'brief': '包装参考', 'ai_mode': 'none',
        'eagle_folder_id': 'root', 'eagle_library_key': 'stale-library'})
    assert response.status_code == 400
    queue.submit.assert_not_called()
    assert app.jobs() == []


def test_subcollection_requires_collection_before_job_is_created(collection_api, monkeypatch):
    client, eagle, _ = collection_api
    queue = Mock()
    monkeypatch.setattr(app, 'QUEUE', queue)
    response = client.post('/api/jobs', json={'brief': '包装参考', 'ai_mode': 'none', 'eagle_subfolder_id': 'child'})
    assert response.status_code == 400
    queue.submit.assert_not_called()


def test_retry_cannot_retarget_already_bound_job(collection_api, monkeypatch):
    client, eagle, _ = collection_api
    job = app.make_job(app.NewJob(brief='包装参考', ai_mode='none', eagle_import=False))
    job.update(status='complete', items=[{'id': 'one'}], eagle={'status': 'complete', 'folder_id': 'original'})
    app.write_job(job)
    state_dir = app.job_dir(job['id']) / 'eagle'
    state_dir.mkdir()
    (state_dir / 'state.json').write_text(json.dumps({'root_folder': {'id': 'original'},
                                                    'library_path': '/fixture/eagle.library'}))
    original_bytes = (app.job_dir(job['id']) / 'job.json').read_bytes()
    eagle.resolve_target.return_value = {'library_path': '/fixture/eagle.library'}
    queue = Mock()
    monkeypatch.setattr(app, 'EAGLE_QUEUE', queue)
    response = client.post(f"/api/jobs/{job['id']}/eagle", json={'folder_id': 'another', 'library_key': 'lib'})
    assert response.status_code == 409
    assert (app.job_dir(job['id']) / 'job.json').read_bytes() == original_bytes
    queue.submit.assert_not_called()


def test_run_eagle_passes_selected_collection_and_library_to_bridge(collection_api, monkeypatch):
    import eagle_bridge
    _, _, _ = collection_api
    job = app.make_job(app.NewJob(brief='包装参考', ai_mode='none', eagle_import=False))
    job.update(status='complete', items=[{'id': 'one'}], eagle_folder_id='root',
               eagle_subfolder_id='child', eagle_library_path='/fixture/eagle.library')
    app.write_job(job)
    fake = Mock()
    fake.__enter__ = Mock(return_value=fake)
    fake.__exit__ = Mock(return_value=False)
    fake.sync_job.return_value = {'status': 'complete', 'total': 1, 'confirmed': 1, 'newly_submitted': 0}
    monkeypatch.setattr(eagle_bridge, 'EagleClient', Mock(return_value=fake))
    assert app.run_eagle(job['id'])['status'] == 'complete'
    kwargs = fake.sync_job.call_args.kwargs
    assert kwargs['folder_id'] == 'root' and kwargs['subfolder_id'] == 'child'
    assert kwargs['library_path'] == '/fixture/eagle.library'


def bound_job(subfolder=''):
    job = app.make_job(app.NewJob(brief='包装参考', ai_mode='none', eagle_import=False))
    job.update(status='complete', items=[{'id': 'one'}], eagle={'status': 'complete', 'folder_id': 'root'})
    app.write_job(job)
    state_dir = app.job_dir(job['id']) / 'eagle'
    state_dir.mkdir()
    (state_dir / 'state.json').write_text(json.dumps({
        'root_folder': {'id': 'root', 'name': '原合集'}, 'subfolder_id': subfolder,
        'library_path': '/fixture/eagle.library', 'target_mode': 'new'}))
    return job


def test_omitted_subfolder_in_retry_inherits_saved_target(collection_api, monkeypatch):
    client, eagle, _ = collection_api
    job = bound_job('nested')
    eagle.resolve_target.return_value = {'library_path': '/fixture/eagle.library'}
    queue = Mock()
    monkeypatch.setattr(app, 'EAGLE_QUEUE', queue)
    response = client.post(f"/api/jobs/{job['id']}/eagle", json={'folder_id': 'root', 'library_key': 'lib'})
    assert response.status_code == 200
    eagle.resolve_target.assert_called_once_with('root', 'nested', 'lib')
    assert app.read_job(job['id'])['eagle_subfolder_id'] == 'nested'
    queue.submit.assert_called_once()


@pytest.mark.parametrize('body', [{'subfolder_id': ''}, {'folder_name': '换一个合集'}])
def test_changed_legacy_name_or_explicitly_cleared_subfolder_keeps_success_summary(collection_api, monkeypatch, body):
    client, eagle, _ = collection_api
    job = bound_job('nested')
    original = (app.job_dir(job['id']) / 'job.json').read_bytes()
    queue = Mock()
    monkeypatch.setattr(app, 'EAGLE_QUEUE', queue)
    response = client.post(f"/api/jobs/{job['id']}/eagle", json=body)
    assert response.status_code == 409
    assert (app.job_dir(job['id']) / 'job.json').read_bytes() == original
    queue.submit.assert_not_called()
