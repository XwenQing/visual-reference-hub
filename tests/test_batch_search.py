"""Automatic search rounds preserve incremental evidence and cancellation."""
import hashlib
import time
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

import app
import collectors


@pytest.fixture
def batch_env(tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'DATA', tmp_path)
    monkeypatch.setattr(app, 'VISUAL_ROOT', tmp_path / 'visual')
    monkeypatch.setattr(app, 'VISUAL_RESULTS', {})
    monkeypatch.setattr(app, 'VISUAL_CONTEXT', {})
    monkeypatch.setattr(app, 'CANCEL', {})
    monkeypatch.setattr(app, 'QUEUE', Mock())
    monkeypatch.setattr(app, 'VISUAL_QUEUE', Mock())
    monkeypatch.delenv('HUABAN_BROWSER_CDP_PORT', raising=False)
    downloads = []

    def download(candidate, directory, *args):
        key = candidate.title
        downloads.append(key)
        identifier = hashlib.sha256(key.encode()).hexdigest()
        path = directory / f'{identifier}.png'
        path.write_bytes(b'fixture')
        return {'id': identifier, 'source': candidate.source, 'title': key,
                'source_url': candidate.source_url, 'image_url': candidate.image_url,
                'local_path': str(path), 'local_url': f'/api/jobs/{directory.name}/files/{path.name}',
                'duplicate_sources': [], 'analysis_status': 'pending', 'score': None,
                'category': '待分类', 'sha256': identifier}

    monkeypatch.setattr(app, 'download_image', download)
    monkeypatch.setattr(app, 'find_duplicate', lambda item, items: next(
        (old for old in items if old['sha256'] == item['sha256']), None))
    return downloads


def candidate(key, source='artstation'):
    return collectors.Candidate(source, str(key), f'https://example.com/{key}.png',
                                f'https://www.artstation.com/artwork/{key}')


def run_request(**kwargs):
    return app.NewJob(brief='海报参考', sources=['artstation'], keywords=['poster'],
                      ai_mode='none', eagle_import=False, **kwargs)


@pytest.mark.parametrize('value', [0, 11, True, '2', 1.5])
@pytest.mark.parametrize('model', [app.NewJob, app.VisualSearchRequest, app.VisualExternalRetry])
def test_batch_count_is_a_bounded_strict_integer(model, value):
    with pytest.raises(ValidationError):
        model(**({'brief': '海报'} if model is app.NewJob else
                 {'text': '海报'} if model is app.VisualSearchRequest else {}), batch_count=value)


def test_three_rounds_drain_unconsumed_candidates_without_refetching(batch_env, monkeypatch):
    def search(source, words, limit, settings):
        settings['continuation']['exhausted'] = True
        return [candidate(index) for index in range(6)]
    provider = Mock(side_effect=search)
    monkeypatch.setattr(collectors, 'search_source', provider)
    request = run_request(limit=2, batch_count=3)
    job = app.execute_job(app.make_job(request)['id'], request)
    assert job['status'] == 'complete'
    assert len(job['items']) == 6
    assert provider.call_count == 1
    assert batch_env == list(map(str, range(6)))
    assert job['result_limit'] == 6 and job['limit'] == 2
    assert job['batches']['completed'] == 3
    assert job['batches']['stop_reason'] == 'completed'
    assert [row['saved'] for row in job['batches']['history']] == [2, 2, 2]


def test_cross_round_urls_are_skipped_before_download(batch_env, monkeypatch):
    def search(source, words, limit, settings):
        state = settings['continuation']
        page = state.get('page', 0)
        state['page'] = page + 1
        state['exhausted'] = page == 1
        return [candidate('a'), candidate('b')] if not page else [candidate('a'), candidate('c')]
    monkeypatch.setattr(collectors, 'search_source', search)
    request = run_request(limit=2, batch_count=2)
    job = app.execute_job(app.make_job(request)['id'], request)
    assert len(job['items']) == 3
    assert batch_env == ['a', 'b', 'c']
    assert job['duplicate_count'] == 1


def test_repeating_source_stops_when_it_adds_no_new_images(batch_env, monkeypatch):
    provider = Mock(return_value=[candidate('same')])
    monkeypatch.setattr(collectors, 'search_source', provider)
    request = run_request(limit=1, batch_count=10)
    job = app.execute_job(app.make_job(request)['id'], request)
    assert provider.call_count == 2
    assert batch_env == ['same']
    assert job['batches']['stop_reason'] == 'no_new_results'
    assert len(job['items']) == 1


def test_new_images_only_are_reviewed_and_selection_uses_the_total_target(batch_env, monkeypatch):
    import ai_engine
    import precision_search
    planner = Mock(return_value={'keywords': ['poster'], 'categories': ['海报']})
    monkeypatch.setattr(ai_engine, 'plan_brief', planner)
    def search(source, words, limit, settings):
        state = settings['continuation']
        page = state.get('page', 0)
        state['page'] = page + 1
        return [candidate(f'{page}-a'), candidate(f'{page}-b')]
    monkeypatch.setattr(collectors, 'search_source', search)
    calls = []
    def review(brief, items, options, directory, **kwargs):
        calls.append([item['title'] for item in items])
        kwargs['on_request']()
        return [{'id': item['id'], 'score': 90, 'verdict': 'match',
                 'violations': [], 'reason': '符合', 'category': '海报'} for item in items]
    monkeypatch.setattr(precision_search, 'review_candidates', review)
    request = app.NewJob(brief='海报参考', sources=['artstation'], ai_mode='codex',
                         eagle_import=False, limit=1, batch_count=2,
                         precision={'enabled': True, 'max_per_author': 60, 'max_per_project': 60})
    job = app.execute_job(app.make_job(request)['id'], request)
    assert planner.call_count == 1
    assert calls == [['0-a', '0-b'], ['1-a', '1-b']]
    assert job['ai_request_count'] == 2
    assert len(app._importable_items(job)) == 2


def test_cancellation_during_first_round_prevents_more_rounds_and_eagle(batch_env, monkeypatch):
    monkeypatch.setattr(collectors, 'search_source', lambda *args: [candidate('a'), candidate('b')])
    original = app.download_image
    def stop(candidate, directory, *args):
        item = original(candidate, directory, *args)
        app.CANCEL[directory.name].set()
        return item
    monkeypatch.setattr(app, 'download_image', stop)
    eagle = Mock()
    monkeypatch.setattr(app, 'run_eagle', eagle)
    request = run_request(limit=2, batch_count=3)
    request.eagle_import = True
    job = app.execute_job(app.make_job(request)['id'], request)
    assert job['status'] == 'cancelled'
    assert len(job['items']) == 1
    assert batch_env == ['a']
    assert job['batches']['stop_reason'] == 'cancelled'
    eagle.assert_not_called()


def test_later_source_failure_retains_prior_results(batch_env, monkeypatch):
    provider = Mock(side_effect=[[candidate('a')], collectors.SourceError('来源访问受限')])
    monkeypatch.setattr(collectors, 'search_source', provider)
    request = run_request(limit=1, batch_count=3)
    job = app.execute_job(app.make_job(request)['id'], request)
    assert job['status'] == 'partial'
    assert [item['title'] for item in job['items']] == ['a']
    assert any('来源访问受限' in message for message in job['warnings'])
    assert provider.call_count == 2


def test_visual_cancel_before_worker_never_creates_a_job(batch_env, monkeypatch):
    create = Mock(wraps=app.make_job)
    monkeypatch.setattr(app, 'make_job', create)
    with TestClient(app.app) as client:
        response = client.post('/api/visual-searches', json={
            'text': '海报', 'targets': ['external'], 'keywords': ['poster'],
            'sources': ['artstation'], 'ai_mode': 'none', 'batch_count': 3})
        search = response.json()
        stopped = client.post(f"/api/visual-searches/{search['id']}/cancel", json={})
        assert stopped.status_code == 200
        app._run_external_visual_search(search['id'])
        result = client.get(f"/api/visual-searches/{search['id']}").json()
    assert result['status'] == 'cancelled'
    create.assert_not_called()


def test_visual_cancel_during_planning_reaches_the_planner_and_blocks_job_creation(batch_env, monkeypatch):
    import ai_engine
    create = Mock(wraps=app.make_job)
    monkeypatch.setattr(app, 'make_job', create)
    with TestClient(app.app) as client:
        response = client.post('/api/visual-searches', json={
            'text': '海报', 'targets': ['external'], 'sources': ['artstation'],
            'ai_mode': 'codex', 'batch_count': 2})
        search = response.json()
        def plan(*args, **kwargs):
            assert not kwargs['cancel_event'].is_set()
            stopped = client.post(f"/api/visual-searches/{search['id']}/cancel", json={})
            assert stopped.status_code == 200
            assert kwargs['cancel_event'].is_set()
            return {'keywords': ['poster'], 'categories': ['海报']}
        monkeypatch.setattr(ai_engine, 'plan_brief', plan)
        app._run_external_visual_search(search['id'])
        result = client.get(f"/api/visual-searches/{search['id']}").json()
    assert result['status'] == 'cancelled'
    create.assert_not_called()


def test_visual_batch_count_reaches_external_job_while_local_limit_stays_200(batch_env, monkeypatch):
    local_calls = []
    class Local:
        def visual_search(self, **kwargs):
            local_calls.append(kwargs)
            return {'items': [], 'total': 0}
    monkeypatch.setattr(app, 'collection_action', lambda action: action(Local()))
    requests = []
    def execute(job_id, request):
        requests.append(request)
        job = app.read_job(job_id)
        job['status'] = 'complete'
        app.write_job(job)
        return job
    monkeypatch.setattr(app, 'execute_job', execute)
    with TestClient(app.app) as client:
        response = client.post('/api/visual-searches', json={
            'text': '海报', 'targets': ['eagle', 'external'], 'keywords': ['poster'],
            'sources': ['artstation'], 'ai_mode': 'none', 'limit': 200, 'batch_count': 3})
        assert response.status_code == 200
        search = response.json()
        app._run_external_visual_search(search['id'])
    assert local_calls[0]['limit'] == 200 and len(local_calls) == 1
    assert requests[0].limit == 60 and requests[0].batch_count == 3


def test_failed_planning_does_not_start_another_paid_analysis_in_batch_mode(batch_env, monkeypatch):
    import ai_engine
    import precision_search
    monkeypatch.setattr(ai_engine, 'plan_brief', Mock(side_effect=ai_engine.AIError('模型暂不可用')))
    monkeypatch.setattr(collectors, 'search_source', Mock(return_value=[candidate('saved')]))
    review = Mock(return_value=[])
    monkeypatch.setattr(precision_search, 'review_candidates', review)
    request = app.NewJob(brief='海报参考', keywords=['poster'], sources=['artstation'],
                         limit=1, batch_count=3, ai_mode='codex', eagle_import=False,
                         precision={'enabled': True})
    job = app.execute_job(app.make_job(request)['id'], request)
    assert job['batches']['stop_reason'] == 'model_error'
    assert len(job['items']) == 1
    review.assert_not_called()


def test_cancel_after_a_download_never_starts_a_new_review(batch_env, monkeypatch):
    import ai_engine
    import precision_search
    monkeypatch.setattr(ai_engine, 'plan_brief', Mock(return_value={'keywords': ['poster']}))
    monkeypatch.setattr(collectors, 'search_source', Mock(return_value=[candidate('saved')]))
    original = app.download_image
    def download(candidate, directory, *args):
        item = original(candidate, directory, *args)
        app.CANCEL[directory.name].set()
        return item
    monkeypatch.setattr(app, 'download_image', download)
    review = Mock(return_value=[])
    monkeypatch.setattr(precision_search, 'review_candidates', review)
    request = app.NewJob(brief='海报参考', sources=['artstation'], limit=1, batch_count=3,
                         ai_mode='codex', eagle_import=False, precision={'enabled': True})
    job = app.execute_job(app.make_job(request)['id'], request)
    assert job['status'] == 'cancelled' and len(job['items']) == 1
    review.assert_not_called()


def test_a_long_running_batch_search_remains_pollable_and_cancellable(batch_env):
    with TestClient(app.app) as client:
        search = client.post('/api/visual-searches', json={
            'text': '海报', 'targets': ['external'], 'keywords': ['poster'],
            'sources': ['artstation'], 'ai_mode': 'none', 'batch_count': 10}).json()
        app.VISUAL_CONTEXT[search['id']]['worker_running'] = True
        app.VISUAL_RESULTS[search['id']] = (time.time() - 3601, search)
        assert client.get(f"/api/visual-searches/{search['id']}").status_code == 200
        assert client.post(f"/api/visual-searches/{search['id']}/cancel", json={}).status_code == 200


def test_multiple_rounds_keep_a_private_reference_snapshot_until_work_finishes(batch_env, monkeypatch, tmp_path):
    from PIL import Image
    original = tmp_path / 'query.png'
    Image.new('RGB', (12, 12), 'red').save(original)
    monkeypatch.setattr(app, '_uploaded_image_or_400', lambda _: {'path': str(original)})
    snapshots = []
    def execute(job_id, request):
        snapshots.append(request._reference_images[0]['path'])
        original.unlink()
        assert __import__('pathlib').Path(snapshots[0]).is_file()
        job = app.read_job(job_id)
        job['status'] = 'complete'
        app.write_job(job)
        return job
    monkeypatch.setattr(app, 'execute_job', execute)
    with TestClient(app.app) as client:
        search = client.post('/api/visual-searches', json={
            'text': '海报', 'image_id': 'a' * 32, 'targets': ['external'], 'keywords': ['poster'],
            'sources': ['artstation'], 'ai_mode': 'codex', 'batch_count': 2,
            'precision': {'enabled': True}}).json()
        app._run_external_visual_search(search['id'])
        result = client.get(f"/api/visual-searches/{search['id']}")
    assert result.json()['status'] == 'complete'
    assert snapshots[0] != str(original)
    assert snapshots[0] not in result.text
    assert not __import__('pathlib').Path(snapshots[0]).exists()


@pytest.mark.parametrize('count', [201, 600])
def test_all_accumulated_visual_results_can_be_selected_for_import(batch_env, monkeypatch, count):
    queue = Mock()
    monkeypatch.setattr(app, 'EAGLE_QUEUE', queue)
    request = run_request(limit=60, batch_count=10)
    job = app.make_job(request)
    job.update(status='complete', items=[{'id': f'item-{index}', 'title': '海报'} for index in range(count)])
    app.write_job(job)
    with TestClient(app.app) as client:
        record = client.post('/api/visual-searches', json={
            'text': '海报', 'targets': ['external'], 'keywords': ['poster'],
            'sources': ['artstation'], 'ai_mode': 'none', 'batch_count': 10}).json()
        record.update(status='complete', external_job_id=job['id'],
                      external={'status': 'complete', 'items': [], 'total': count})
        app.VISUAL_RESULTS[record['id']] = (time.time(), record)
        selected = [item['id'] for item in job['items']]
        response = client.post(f"/api/visual-searches/{record['id']}/import-eagle", json={'result_ids': selected})
    assert response.status_code == 200, response.text
    assert queue.submit.call_args.args[-1] == selected


def test_visual_import_remains_bounded_to_six_hundred_images():
    with pytest.raises(ValidationError):
        app.VisualEagleImport(result_ids=[str(index) for index in range(601)])


def test_metadata_block_only_stops_requests_and_still_drains_all_known_covers(batch_env, monkeypatch):
    def search(source, words, limit, settings):
        settings['continuation']['blocked'] = True
        return [candidate(index) for index in range(6)]
    provider = Mock(side_effect=search)
    monkeypatch.setattr(collectors, 'search_source', provider)
    request = run_request(limit=2, batch_count=3)
    result = app.execute_job(app.make_job(request)['id'], request)
    assert len(result['items']) == 6
    assert provider.call_count == 1
    assert result['batches']['completed'] == 3


def test_queued_search_outlives_envelope_ttl_and_can_still_be_cancelled(batch_env, monkeypatch):
    execute = Mock()
    monkeypatch.setattr(app, 'execute_job', execute)
    with TestClient(app.app) as client:
        search = client.post('/api/visual-searches', json={
            'text': '海报', 'targets': ['external'], 'keywords': ['poster'],
            'sources': ['artstation'], 'ai_mode': 'none', 'batch_count': 3}).json()
        app.VISUAL_RESULTS[search['id']] = (time.time() - 3601, search)
        assert client.get(f"/api/visual-searches/{search['id']}").status_code == 200
        assert client.post(f"/api/visual-searches/{search['id']}/cancel", json={}).status_code == 200
        app._run_external_visual_search(search['id'])
        assert client.get(f"/api/visual-searches/{search['id']}").json()['status'] == 'cancelled'
    execute.assert_not_called()


def test_required_images_are_frozen_before_waiting_in_the_queue(batch_env, monkeypatch, tmp_path):
    from pathlib import Path
    from PIL import Image
    original = tmp_path / 'queued-query.png'
    Image.new('RGB', (12, 12), 'blue').save(original)
    monkeypatch.setattr(app, '_uploaded_image_or_400', lambda _: {'path': str(original)})
    def execute(job_id, request):
        assert Path(request._reference_images[0]['path']).is_file()
        job = app.read_job(job_id)
        job['status'] = 'complete'
        return job
    worker = Mock(side_effect=execute)
    monkeypatch.setattr(app, 'execute_job', worker)
    with TestClient(app.app) as client:
        search = client.post('/api/visual-searches', json={
            'text': '海报', 'image_id': 'a' * 32, 'targets': ['external'], 'keywords': ['poster'],
            'sources': ['artstation'], 'ai_mode': 'codex', 'batch_count': 2,
            'precision': {'enabled': True}}).json()
        original.unlink()
        app._run_external_visual_search(search['id'])
        result = client.get(f"/api/visual-searches/{search['id']}").json()
    assert result['status'] == 'complete'
    worker.assert_called_once()


def test_keyword_only_retry_ignores_expired_reference_when_review_is_off(batch_env, monkeypatch, tmp_path):
    from PIL import Image
    original = tmp_path / 'expired-query.png'
    Image.new('RGB', (12, 12), 'blue').save(original)
    monkeypatch.setattr(app, '_uploaded_image_or_400', lambda _: {'path': str(original)})
    def execute(job_id, request):
        job = app.read_job(job_id)
        job['status'] = 'complete'
        app.write_job(job)
        return job
    worker = Mock(side_effect=execute)
    monkeypatch.setattr(app, 'execute_job', worker)
    with TestClient(app.app) as client:
        search = client.post('/api/visual-searches', json={
            'text': '海报', 'image_id': 'a' * 32, 'targets': ['external'], 'keywords': ['poster'],
            'sources': ['artstation'], 'ai_mode': 'none', 'batch_count': 2}).json()
        app._run_external_visual_search(search['id'])
        assert worker.call_count == 1
        original.unlink()
        retry = client.post(f"/api/visual-searches/{search['id']}/external", json={'keywords': ['paper poster']})
        assert retry.status_code == 200
        app._run_external_visual_search(search['id'])
        result = client.get(f"/api/visual-searches/{search['id']}").json()
    assert result['status'] == 'complete'
    assert worker.call_count == 2
