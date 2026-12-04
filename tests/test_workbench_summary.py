"""Workbench HTTP contracts with isolated jobs/state and mocked local Eagle."""
from copy import deepcopy
import time
from unittest.mock import Mock

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import app as hub
import art_collector_routes as daily_routes
import eagle_collections
from art_collector.eagle_client import EagleClient, EagleError as DailyEagleError
from art_collector.storage import atomic_json
from eagle_bridge import EagleError


SECRET = 'workbench-sensitive-token'
EMPTY_EAGLE = {'available': False, 'library_name': '', 'collection_count': 0, 'total_items': 0}
EMPTY_JOBS = {'total': 0, 'active': 0, 'latest_status': ''}
EMPTY_DAILY = {'available': False, 'pending_count': 0, 'schedule_times': [],
               'latest_imported': None, 'daily_folder_total': None}


@pytest.fixture
def workbench(monkeypatch, tmp_path):
    jobs_dir = tmp_path / 'jobs'
    jobs_dir.mkdir()
    daily_dir = tmp_path / 'daily'
    monkeypatch.setattr(hub, 'DATA', jobs_dir)
    monkeypatch.setattr(hub, 'CANCEL', {})
    monkeypatch.setattr(hub, 'VISUAL_RESULTS', {})
    monkeypatch.setattr(hub, 'VISUAL_CONTEXT', {})
    monkeypatch.setenv('ART_COLLECTOR_DATA_DIR', str(daily_dir))
    monkeypatch.setenv('ART_COLLECTOR_ROOT', str(hub.ROOT / 'art_collector_bundle'))
    monkeypatch.delenv('REFERENCE_HUB_DATA', raising=False)
    monkeypatch.setenv('EAGLE_API_TOKEN', SECRET)

    eagle = Mock()
    eagle.__enter__ = Mock(return_value=eagle)
    eagle.__exit__ = Mock(return_value=False)
    eagle.overview.side_effect = EagleError('offline')
    monkeypatch.setattr(eagle_collections, 'EagleCollections', Mock(return_value=eagle))
    monkeypatch.setattr(EagleClient, 'request', Mock(side_effect=AssertionError('Unexpected Eagle request')))
    monkeypatch.setattr(EagleClient, 'healthcheck', lambda self: {'online': True})
    monkeypatch.setattr(EagleClient, 'init_eagle_folders', lambda self, template, dry_run=False: {
        'root_folder_id': 'daily-root', 'folders': {}, 'operations': []})
    monkeypatch.setattr(EagleClient, 'counts', lambda self: {})
    with TestClient(hub.app) as client:
        yield client, eagle, jobs_dir, daily_dir


def seed_job(identifier, created_at, status, directory):
    atomic_json(directory / identifier / 'job.json', {
        'id': identifier, 'created_at': created_at, 'status': status, 'items': [],
        'eagle_library_path': '/private/library', 'warnings': [SECRET],
    })


def set_overview(eagle, **extra):
    eagle.overview.side_effect = None
    eagle.overview.return_value = {
        'library_name': '参考图库', 'library_key': 'library-key', 'collections': [], 'folders': [],
        **extra,
    }


def seed_daily(directory):
    atomic_json(directory / 'pending/pq_one.json', {'status': 'pending'})
    atomic_json(directory / 'pending/pq_done.json', {'status': 'replayed_verified'})
    atomic_json(directory / 'eagle_mapping.json', {'folders': {'00': 'inbox', '01': 'characters'}})
    atomic_json(directory / 'manifests/old.json', {
        'run_id': 'old', 'finished_at': '2026-12-01T09:00:00+08:00', 'totals': {'imported': 99},
    })
    atomic_json(directory / 'manifests/new.json', {
        'run_id': 'new', 'finished_at': '2026-12-03T09:00:00+08:00', 'totals': {'imported': 7},
        'password': SECRET,
    })
    atomic_json(directory / 'schedule_override.json', {
        'schedule': {'cron_times': [{'time_24h': '08:30'}, {'time_24h': '20:15'}]},
    })


def test_summary_combines_collections_persisted_and_memory_jobs_and_daily(workbench, monkeypatch):
    client, eagle, jobs_dir, daily_dir = workbench
    set_overview(eagle, collections=[
        {'id': 'one', 'total_count': 12, 'image_count': 2},
        {'id': 'two', 'image_count': 5},
        {'id': 'empty', 'total_count': 0, 'image_count': 100},
    ], folders=[{'id': 'one', 'total_count': 1000}])
    seed_job('a' * 32, '2026-12-01T09:00:00+08:00', 'queued', jobs_dir)
    seed_job('b' * 32, '2026-12-02T09:00:00+08:00', 'downloading', jobs_dir)
    seed_job('c' * 32, '2026-12-03T09:00:00+08:00', 'complete', jobs_dir)
    timestamp = time.time()
    hub.VISUAL_RESULTS.update({
        'duplicate': (timestamp, {'external_job_id': 'b' * 32, 'status': 'running'}),
        'memory': (timestamp, {'id': 'memory', 'status': 'waiting'}),
    })
    hub.VISUAL_CONTEXT['memory'] = {'created_at': '2026-12-03T10:00:00+08:00'}
    seed_daily(daily_dir)
    monkeypatch.setattr(EagleClient, 'counts', lambda self: {'inbox': 3, 'characters': 11})

    response = client.get('/api/workbench/summary')

    assert response.status_code == 200
    assert response.json() == {
        'version': '0.19.2',
        'eagle': {'available': True, 'library_name': '参考图库', 'collection_count': 3, 'total_items': 17},
        'jobs': {'total': 4, 'active': 3, 'latest_status': 'waiting'},
        'daily': {'available': True, 'pending_count': 1, 'schedule_times': ['08:30', '20:15'],
                  'latest_imported': 7, 'daily_folder_total': 14},
    }
    assert SECRET not in response.text
    assert '/private/library' not in response.text


def test_empty_summary_has_exact_safe_defaults(workbench):
    client, _, _, daily_dir = workbench
    response = client.get('/api/workbench/summary')
    assert response.status_code == 200
    assert response.json() == {
        'version': hub.VERSION, 'eagle': EMPTY_EAGLE, 'jobs': EMPTY_JOBS, 'daily': EMPTY_DAILY,
    }
    assert not daily_dir.exists()


@pytest.mark.parametrize('error', [
    EagleError('offline token=' + SECRET),
    DailyEagleError('offline token=' + SECRET),
    RuntimeError('unconfigured token=' + SECRET),
    HTTPException(503, 'unavailable token=' + SECRET),
    HTTPException(500, 'failed token=' + SECRET),
    httpx.ConnectError('connection failed token=' + SECRET),
    ValueError('invalid config token=' + SECRET),
])
def test_eagle_failures_are_200_and_do_not_leak_credentials(workbench, error):
    client, eagle, jobs_dir, _ = workbench
    eagle.overview.side_effect = error
    seed_job('a' * 32, '2026-12-03T09:00:00+08:00', 'searching', jobs_dir)
    response = client.get('/api/workbench/summary')
    assert response.status_code == 200
    assert response.json()['eagle'] == EMPTY_EAGLE
    assert response.json()['jobs'] == {'total': 1, 'active': 1, 'latest_status': 'searching'}
    assert SECRET not in response.text
    assert 'token=' not in response.text


def test_explicit_eagle_offline_status_uses_safe_defaults(workbench):
    client, eagle, _, _ = workbench
    set_overview(eagle, available=False, library_name=SECRET)
    response = client.get('/api/workbench/summary')
    assert response.status_code == 200
    assert response.json()['eagle'] == EMPTY_EAGLE
    assert SECRET not in response.text


@pytest.mark.parametrize('folders, expected', [
    ([], 0),
    ([{'total_count': 8, 'image_count': 2}, {'total_count': None, 'image_count': 3}], 11),
    ([{}, {'total_count': 'bad'}, {'image_count': None}], 0),
])
def test_summary_can_use_folder_counts_when_no_collections_exist(workbench, folders, expected):
    client, eagle, _, _ = workbench
    set_overview(eagle, folders=folders)
    response = client.get('/api/workbench/summary')
    assert response.status_code == 200
    assert response.json()['eagle'] == {
        'available': True, 'library_name': '参考图库', 'collection_count': 0, 'total_items': expected,
    }


@pytest.mark.parametrize('status', sorted(hub.ACTIVE | {'running', 'waiting'}))
def test_job_active_statuses_and_newest_created_job(workbench, status):
    client, _, jobs_dir, _ = workbench
    seed_job('a' * 32, '2026-12-01T09:00:00+08:00', 'complete', jobs_dir)
    seed_job('b' * 32, '2026-12-03T09:00:00+08:00', status, jobs_dir)
    assert client.get('/api/workbench/summary').json()['jobs'] == {
        'total': 2, 'active': 1, 'latest_status': status,
    }


@pytest.mark.parametrize('malformed', ['not json', '[]', 'null', '{}', '{"items": null}',
                                       '{"id": "bad", "items": [null]}',
                                       '{"id": "bad", "status": {}}'])
def test_corrupt_persisted_jobs_do_not_hide_valid_jobs(workbench, malformed):
    client, _, jobs_dir, _ = workbench
    seed_job('a' * 32, '2026-12-03T09:00:00+08:00', 'complete', jobs_dir)
    broken = jobs_dir / ('b' * 32) / 'job.json'
    broken.parent.mkdir()
    broken.write_text(malformed, encoding='utf-8')
    response = client.get('/api/workbench/summary')
    assert response.status_code == 200
    assert response.json()['jobs'] == {'total': 1, 'active': 0, 'latest_status': 'complete'}


def test_memory_job_creation_time_and_expiry_match_existing_search_lifecycle(workbench):
    client, _, jobs_dir, _ = workbench
    seed_job('a' * 32, '2026-12-03T09:00:00+08:00', 'complete', jobs_dir)
    hub.VISUAL_RESULTS.update({
        'older': (time.time(), {'status': 'running'}),
        'expired': (time.time() - 3601, {'status': 'complete'}),
        'still-active': (time.time() - 3601, {'status': 'searching'}),
    })
    hub.VISUAL_CONTEXT.update({
        'older': {'created_at': '2026-12-01T09:00:00+08:00', 'worker_running': True},
        'still-active': {'created_at': '2026-12-02T09:00:00+08:00', 'worker_running': True},
    })
    response = client.get('/api/workbench/summary')
    assert response.status_code == 200
    assert response.json()['jobs'] == {'total': 3, 'active': 2, 'latest_status': 'complete'}


@pytest.mark.parametrize('failure', ['config', 'state', 'folder', 'counts', 'offline', 'query'])
def test_daily_absence_or_query_failure_returns_exact_defaults(workbench, monkeypatch, tmp_path, failure):
    client, eagle, _, daily_dir = workbench
    set_overview(eagle)
    if failure != 'state':
        seed_daily(daily_dir)
    if failure == 'config':
        monkeypatch.setenv('ART_COLLECTOR_ROOT', str(tmp_path / 'missing-bundle'))
    elif failure == 'folder':
        monkeypatch.setattr(EagleClient, 'init_eagle_folders', lambda *a, **k: {'operations': ['create']})
    elif failure == 'counts':
        monkeypatch.setattr(EagleClient, 'counts', Mock(side_effect=DailyEagleError('token=' + SECRET)))
    elif failure == 'offline':
        monkeypatch.setattr(EagleClient, 'healthcheck', lambda self: {'online': False})
    elif failure == 'query':
        monkeypatch.setattr(hub, 'daily_status', Mock(side_effect=RuntimeError('token=' + SECRET)))
    if failure in {'config', 'state'}:
        application = Mock(side_effect=AssertionError('Missing state must not be initialized'))
        monkeypatch.setattr(daily_routes, '_get_app', application)

    response = client.get('/api/workbench/summary')
    assert response.status_code == 200
    assert response.json()['daily'] == EMPTY_DAILY
    assert response.json()['eagle']['available'] is True
    assert SECRET not in response.text
    if failure in {'config', 'state'}:
        application.assert_not_called()


@pytest.mark.parametrize('latest_imported', [None, 0])
def test_daily_without_run_history_or_with_zero_imports(workbench, latest_imported):
    client, _, _, daily_dir = workbench
    daily_dir.mkdir()
    if latest_imported is not None:
        atomic_json(daily_dir / 'manifests/latest.json', {'finished_at': '2026-12-03', 'totals': {'imported': 0}})
    response = client.get('/api/workbench/summary')
    assert response.status_code == 200
    assert response.json()['daily'] == {
        'available': True, 'pending_count': 0, 'schedule_times': ['09:00', '21:00'],
        'latest_imported': latest_imported, 'daily_folder_total': 0,
    }


def test_collections_include_four_nonempty_immediate_child_names_and_preserve_fields(workbench):
    client, eagle, _, _ = workbench
    children = [{'id': str(index), 'name': name} for index, name in enumerate([
        '', '  ', '角色', ' 场景 ', '构图', '色彩', '第五个',
    ])]
    children[2]['children'] = [{'id': 'grandchild', 'name': '孙文件夹'}]
    collection = {'id': 'root', 'name': '参考集', 'description': '说明', 'parent_id': '',
                  'image_count': 2, 'total_count': 17, 'children': children, 'cover_url': '/thumbnail'}
    set_overview(eagle, collections=[collection, {'id': 'none', 'children': None}, {'id': 'missing'}],
                 folders=[collection], truncated=False)
    original = deepcopy(eagle.overview.return_value)

    response = client.get('/api/eagle/collections')

    assert response.status_code == 200
    result = response.json()
    assert result['collections'][0] == {**collection, 'child_names': ['角色', '场景', '构图', '色彩']}
    assert result['collections'][1]['child_names'] == []
    assert result['collections'][2]['child_names'] == []
    assert {key: value for key, value in result.items() if key != 'collections'} == {
        key: value for key, value in original.items() if key != 'collections'
    }
    assert eagle.overview.return_value == original


@pytest.mark.parametrize('headers', [{'host': 'example.com'}, {'origin': 'https://example.com'}])
def test_summary_is_protected_by_local_only_middleware(workbench, headers):
    client, eagle, _, _ = workbench
    response = client.get('/api/workbench/summary', headers=headers)
    assert response.status_code == 403
    eagle.overview.assert_not_called()
