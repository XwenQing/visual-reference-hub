"""A deliberate import click confirms only the displayed saved images."""
import hashlib
import json
from pathlib import Path
from unittest.mock import Mock

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

import app


@pytest.fixture
def manual_api(tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'DATA', tmp_path)
    monkeypatch.setattr(app, 'CANCEL', {})
    queue = Mock()
    monkeypatch.setattr(app, 'EAGLE_QUEUE', queue)
    body = app.NewJob(brief='明日方舟令', ai_mode='codex', eagle_import=False, precision={'enabled': True})
    job = app.make_job(body)
    directory = app.job_dir(job['id']) / 'images'; directory.mkdir()
    job.update(status='partial', warnings=['精准筛选未完成：模型 API 请求超时'], items=[])
    for index in range(3):
        path = directory / f'fixture-{index}.png'; path.write_bytes(f'saved-image-{index}'.encode())
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        job['items'].append({'id': digest[:16], 'sha256': digest, 'local_path': str(path),
            'filename': path.name, 'title': f'图片{index}', 'source': 'pinterest',
            'source_url': f'https://www.pinterest.com/pin/{index+1}/',
            'category': '待分类', 'tags': ['参考'], 'starred': index < 2, 'analysis_status': 'pending'})
    job['items'][1]['precision_review'] = {'score': 30, 'verdict': 'reject', 'violations': ['人物'], 'reason': '原模型结论'}
    app._select_job_items(job); app.write_job(job)
    with TestClient(app.app) as client:
        yield client, job, queue


def submit(client, job, **body):
    return client.post(f"/api/jobs/{job['id']}/eagle", json=body)


def test_manual_click_confirms_selected_pending_and_rejected_images_only(manual_api):
    client, job, queue = manual_api
    selected = [item['id'] for item in job['items'] if item['starred']]
    response = submit(client, job, result_ids=selected, confirm_selection=True)
    assert response.status_code == 200, response.text
    assert response.json()['total'] == 2 and response.json()['result_ids'] == selected
    saved = app.read_job(job['id'])
    assert len(saved['items']) == 3 and saved['warnings'] == job['warnings']
    assert [item['selection_status'] for item in saved['items']] == ['accepted', 'accepted', 'pending']
    assert saved['items'][1]['precision_review'] == job['items'][1]['precision_review']
    assert all(item['feedback']['vote'] == 'like' for item in saved['items'][:2])
    assert 'feedback' not in saved['items'][2]
    assert queue.submit.call_args.args == (app.run_eagle, job['id'], '', 'partial', selected)


@pytest.mark.parametrize('payload,status', [
    ({'result_ids': ['foreign'], 'confirm_selection': True}, 400),
    ({'result_ids': [], 'confirm_selection': True}, 422),
    ({'confirm_selection': True}, 400),
    ({'result_ids': ['x'] * 601, 'confirm_selection': True}, 422),
    ({'result_ids': ['x'], 'confirm_selection': 'yes'}, 422),
])
def test_bad_selection_never_changes_job_or_queues_writes(manual_api, payload, status):
    client, job, queue = manual_api
    before = (app.job_dir(job['id']) / 'job.json').read_bytes()
    response = submit(client, job, **payload)
    assert response.status_code == status
    assert (app.job_dir(job['id']) / 'job.json').read_bytes() == before
    queue.submit.assert_not_called()


def test_partial_foreign_selection_is_atomic(manual_api):
    client, job, queue = manual_api
    before = app.read_job(job['id'])
    response = submit(client, job, result_ids=[job['items'][0]['id'], 'foreign'], confirm_selection=True)
    assert response.status_code == 400 and app.read_job(job['id']) == before
    queue.submit.assert_not_called()


def test_pending_images_need_explicit_confirmation(manual_api):
    client, job, queue = manual_api
    response = submit(client, job, result_ids=[job['items'][0]['id']])
    assert response.status_code == 400
    assert 'feedback' not in app.read_job(job['id'])['items'][0]
    queue.submit.assert_not_called()


def test_duplicate_ids_become_one_explicit_selection(manual_api):
    client, job, queue = manual_api
    identifier = job['items'][0]['id']
    response = submit(client, job, result_ids=[identifier, identifier], confirm_selection=True)
    assert response.status_code == 200 and response.json()['total'] == 1
    assert queue.submit.call_args.args[-1] == [identifier]


@pytest.mark.parametrize('status', ['queued', 'classifying', 'syncing'])
def test_active_jobs_cannot_be_manually_imported(manual_api, status):
    client, job, queue = manual_api
    job['status'] = status; app.write_job(job)
    response = submit(client, job, result_ids=[job['items'][0]['id']], confirm_selection=True)
    assert response.status_code == 409 and 'feedback' not in app.read_job(job['id'])['items'][0]
    queue.submit.assert_not_called()


def test_library_validation_precedes_confirmation(manual_api, monkeypatch):
    client, job, queue = manual_api
    def switched(*args):
        raise HTTPException(409, '素材库已切换')
    monkeypatch.setattr(app, 'resolve_eagle_target', switched)
    before = app.read_job(job['id'])
    response = submit(client, job, result_ids=[job['items'][0]['id']], confirm_selection=True, library_key='old')
    assert response.status_code == 409 and app.read_job(job['id']) == before
    queue.submit.assert_not_called()


def test_current_task_target_is_inherited_when_only_library_key_is_sent(manual_api, monkeypatch):
    client, job, queue = manual_api
    job.update(eagle_folder_id='root', eagle_subfolder_id='sub')
    app.write_job(job)
    calls = []
    monkeypatch.setattr(app, 'resolve_eagle_target', lambda *args: calls.append(args) or {'library_path': '/fake/Original.library'})
    response = submit(client, job, result_ids=[job['items'][0]['id']], confirm_selection=True, library_key='current')
    assert response.status_code == 200 and calls == [('root', 'sub', 'current')]
    saved = app.read_job(job['id'])
    assert saved['eagle_folder_id'] == 'root' and saved['eagle_subfolder_id'] == 'sub'


def test_explicit_ids_without_override_still_limit_import_to_matches(manual_api):
    client, job, queue = manual_api
    for item in (job['items'][0], job['items'][2]):
        item['precision_review'] = {'score': 95, 'verdict': 'match', 'violations': []}
    app._select_job_items(job); app.write_job(job)
    selected = [job['items'][0]['id']]
    response = submit(client, job, result_ids=selected)
    assert response.status_code == 200 and response.json()['total'] == 1
    assert queue.submit.call_args.args[-1] == selected
    assert all('feedback' not in item for item in app.read_job(job['id'])['items'])


def test_real_eagle_bridge_imports_exact_selection_and_reuses_on_repeat(manual_api, monkeypatch):
    # Reuse the existing Eagle protocol fixture, exercising the real bridge/state.
    from test_eagle_bridge import FakeEagle
    import eagle_bridge
    client, job, queue = manual_api
    fake = FakeEagle()
    monkeypatch.setattr(eagle_bridge, 'EagleClient', fake.client)
    selected = [item['id'] for item in job['items'][:2]]
    for index in range(2):
        response = submit(client, job, result_ids=selected, confirm_selection=True)
        assert response.status_code == 200, response.text
        args = queue.submit.call_args.args
        result = args[0](*args[1:])
        assert result['status'] == 'complete' and result['confirmed'] == 2
        assert result['newly_submitted'] == (2 if index == 0 else 0)
        assert len(fake.submissions) == 2
    saved = app.read_job(job['id'])
    assert len(saved['items']) == 3 and saved['items'][2]['selection_status'] == 'pending'
    assert saved['eagle']['result_ids'] == selected
    assert {Path(p['path']).name for p in fake.submissions} == {'fixture-0.png', 'fixture-1.png'}


def test_existing_job_library_binding_cannot_change_before_first_sync(manual_api, monkeypatch):
    client, job, queue = manual_api
    job['eagle_library_path'] = '/fake/Original.library'; app.write_job(job)
    monkeypatch.setattr(app, 'resolve_eagle_target', lambda *a: {'library_path': '/fake/Other.library'})
    before = app.read_job(job['id'])
    response = submit(client, job, result_ids=[job['items'][0]['id']], confirm_selection=True, library_key='other')
    assert response.status_code == 409 and app.read_job(job['id']) == before
    queue.submit.assert_not_called()


def test_multi_batch_selection_can_include_more_than_sixty_images(manual_api):
    client, job, queue = manual_api
    template = job['items'][0]
    job.update(batch_count=2, result_limit=120, items=[{**template, 'id': f'batch-{i}'} for i in range(61)])
    app.write_job(job)
    selected = [item['id'] for item in job['items']]
    response = submit(client, job, result_ids=selected, confirm_selection=True)
    assert response.status_code == 200 and response.json()['total'] == 61
    assert queue.submit.call_args.args[-1] == selected


def test_manual_import_accepts_old_records_with_null_feedback(manual_api):
    client, job, queue = manual_api
    job['items'][0]['feedback'] = None; app.write_job(job)
    response = submit(client, job, result_ids=[job['items'][0]['id']], confirm_selection=True)
    assert response.status_code == 200
    assert app.read_job(job['id'])['items'][0]['feedback']['vote'] == 'like'


def test_first_manual_import_uses_original_task_folder_name(manual_api, monkeypatch):
    from test_eagle_bridge import FakeEagle
    import eagle_bridge
    client, job, queue = manual_api
    job['eagle_folder_name'] = '指定项目合集'; app.write_job(job)
    fake = FakeEagle(); monkeypatch.setattr(eagle_bridge, 'EagleClient', fake.client)
    response = submit(client, job, result_ids=[job['items'][0]['id']], confirm_selection=True)
    assert response.status_code == 200
    args = queue.submit.call_args.args; result = args[0](*args[1:])
    assert result['status'] == 'complete' and fake.folders[0]['name'] == '指定项目合集'


def test_one_click_route_requires_explicit_selection(manual_api):
    client, job, queue = manual_api
    path = f"/api/jobs/{job['id']}/eagle/selection"
    response = client.post(path, json={})
    assert response.status_code == 400
    queue.submit.assert_not_called()
    response = client.post(path, json={'result_ids': [job['items'][0]['id']], 'confirm_selection': True})
    assert response.status_code == 200 and response.json()['total'] == 1
