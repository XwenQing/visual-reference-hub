"""Precision search integration: fail closed, retain evidence, learn feedback."""
import time
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

import app


@pytest.fixture
def precision_api(tmp_path, monkeypatch):
    monkeypatch.setattr(app, 'DATA', tmp_path)
    monkeypatch.setattr(app, 'VISUAL_ROOT', tmp_path / 'visual-searches')
    monkeypatch.setattr(app, 'VISUAL_RESULTS', {})
    monkeypatch.setattr(app, 'VISUAL_CONTEXT', {})
    monkeypatch.setattr(app, 'CANCEL', {})
    monkeypatch.setattr(app, 'VISUAL_QUEUE', Mock())
    monkeypatch.setattr(app, 'QUEUE', Mock())
    monkeypatch.setattr(app, 'EAGLE_QUEUE', Mock())
    with TestClient(app.app) as client:
        yield client


def query(client, **extra):
    response = client.post('/api/visual-searches', json={
        'text': '纸张海报', 'targets': ['external'], 'sources': ['behance'],
        'keywords': ['paper poster'], 'ai_mode': 'codex',
        'precision': {'enabled': True}, **extra,
    })
    assert response.status_code == 200, response.text
    return response.json()


def completed(client):
    record = query(client)
    job = app.make_job(app.NewJob(brief='纸张海报', ai_mode='codex',
        eagle_import=False, precision={'enabled': True}))
    job.update(status='complete', items=[
        {'id': 'a', 'title': '匹配', 'source_url': 'https://www.behance.net/gallery/1/a',
         'precision_review': {'id': 'a', 'score': 90, 'reason': '版式吻合',
                             'verdict': 'match', 'violations': []}, 'analysis_status': 'complete'},
        {'id': 'b', 'title': '偏题', 'source_url': 'https://www.behance.net/gallery/2/b',
         'precision_review': {'id': 'b', 'score': 30, 'reason': '包含排除元素',
                             'verdict': 'reject', 'violations': ['人物']}, 'analysis_status': 'complete'},
        {'id': 'c', 'title': '待确认', 'analysis_status': 'pending'},
    ])
    app.write_job(job)
    record.update(status='complete', external_job_id=job['id'],
                  external={'status': 'complete', 'items': [], 'total': 0})
    app.VISUAL_RESULTS[record['id']] = (time.time(), record)
    return record, job


def test_precision_cannot_claim_review_without_a_model(precision_api):
    response = precision_api.post('/api/visual-searches', json={
        'text': '海报', 'targets': ['external'], 'ai_mode': 'none',
        'precision': {'enabled': True},
    })
    assert response.status_code == 422
    assert not app.VISUAL_RESULTS


def test_negative_only_image_cannot_be_a_positive_query(precision_api):
    response = precision_api.post('/api/visual-searches', json={
        'images': [{'image_id': 'a' * 32, 'role': 'negative'}],
        'targets': ['external'], 'precision': {'enabled': True},
    })
    assert response.status_code == 422


def test_poll_keeps_rejected_and_unreviewed_out_of_accepted_results(precision_api):
    record, _ = completed(precision_api)
    result = precision_api.get(f"/api/visual-searches/{record['id']}").json()
    assert [item['id'] for item in result['external_results']] == ['a']
    assert {item['id'] for item in result['review_results']} == {'b', 'c'}
    assert result['precision']['pending_count'] == 1


def test_feedback_is_persistent_and_manual_acceptance_is_explicit(precision_api):
    record, job = completed(precision_api)
    response = precision_api.post(f"/api/visual-searches/{record['id']}/feedback", json={
        'result_id': 'b', 'vote': 'like', 'reason': '这次允许人物，只参考排版',
    })
    assert response.status_code == 200, response.text
    assert {item['id'] for item in response.json()['external_results']} == {'a', 'b'}
    stored = next(item for item in app.read_job(job['id'])['items'] if item['id'] == 'b')
    assert stored['feedback']['vote'] == 'like'
    assert stored['feedback']['reason'] == '这次允许人物，只参考排版'
    assert stored['precision_review']['verdict'] == 'reject'
    response = precision_api.post(f"/api/visual-searches/{record['id']}/feedback", json={
        'result_id': 'b', 'vote': 'none',
    })
    assert [item['id'] for item in response.json()['external_results']] == ['a']


def test_feedback_cannot_modify_an_unrelated_or_running_job(precision_api):
    record, job = completed(precision_api)
    response = precision_api.post(f"/api/visual-searches/{record['id']}/feedback", json={
        'result_id': 'unrelated', 'vote': 'dislike',
    })
    assert response.status_code == 404
    job['status'] = 'classifying'
    app.write_job(job)
    response = precision_api.post(f"/api/visual-searches/{record['id']}/feedback", json={
        'result_id': 'a', 'vote': 'dislike',
    })
    assert response.status_code == 409


def test_rejected_items_cannot_enter_eagle_via_visual_or_regular_import(precision_api, monkeypatch):
    record, job = completed(precision_api)
    response = precision_api.post(f"/api/visual-searches/{record['id']}/import-eagle", json={
        'result_ids': ['b'],
    })
    assert response.status_code == 400
    import eagle_bridge
    bridge = Mock()
    bridge.__enter__ = Mock(return_value=bridge)
    bridge.__exit__ = Mock(return_value=False)
    bridge.sync_job.return_value = {'status': 'complete', 'confirmed': 1, 'newly_submitted': 1, 'total': 1}
    monkeypatch.setattr(eagle_bridge, 'EagleClient', Mock(return_value=bridge))
    app.run_eagle(job['id'])
    imported = bridge.sync_job.call_args.args[0]['items']
    assert [item['id'] for item in imported] == ['a']


def install_candidates(monkeypatch, tmp_path):
    import collectors
    import ai_engine
    from PIL import Image
    candidates = [collectors.Candidate('behance', f'候选{i}', f'https://example.com/{i}.jpg',
                   f'https://www.behance.net/gallery/{i+1}/poster') for i in range(4)]
    monkeypatch.setattr(collectors, 'search_source', lambda *args, **kwargs: candidates)
    monkeypatch.setattr(ai_engine, 'plan_brief', lambda *args, **kwargs: {'keywords': ['poster'], 'categories': ['海报']})
    def download(candidate, directory, *args):
        identifier = candidate.title[-1]
        path = tmp_path / f'candidate-{identifier}.png'
        Image.new('RGB', (48, 48), (int(identifier)*40, 20, 100)).save(path)
        return {'id': identifier, 'title': candidate.title, 'source': candidate.source,
                'source_url': candidate.source_url, 'local_path': str(path),
                'analysis_status': 'pending', 'score': None, 'category': '待分类'}
    monkeypatch.setattr(app, 'download_image', download)
    monkeypatch.setattr(app, 'find_duplicate', lambda *args: None)


def test_pipeline_oversamples_and_reviews_real_candidate_files_before_selection(precision_api, monkeypatch, tmp_path):
    import precision_search
    from PIL import Image
    install_candidates(monkeypatch, tmp_path)
    def review(brief, items, options, workdir, **kwargs):
        assert len(items) == 4
        assert all(Image.open(item['local_path']).size == (48, 48) for item in items)
        kwargs['on_request']()
        kwargs['on_progress'](4, 4)
        return [{'id': str(i), 'score': [90, 30, 80, 95][i],
                 'verdict': ['match', 'reject', 'uncertain', 'match'][i],
                 'violations': [], 'reason': '对照参考图的结果'} for i in range(4)]
    monkeypatch.setattr(precision_search, 'review_candidates', review)
    request = app.NewJob(brief='纸张海报', sources=['behance'], ai_mode='codex', limit=2,
                         eagle_import=False, precision={'enabled': True})
    job = app.make_job(request)
    result = app.execute_job(job['id'], request)
    assert len(result['items']) == 4
    assert {item['id'] for item in app._importable_items(result)} == {'0', '3'}
    assert result['precision']['pending_count'] == 1
    assert result['ai_request_count'] == 1


@pytest.mark.parametrize('cancelled', [False, True])
def test_failed_or_cancelled_review_preserves_completed_batches_and_never_imports_pending(precision_api, monkeypatch, tmp_path, cancelled):
    import precision_search
    from ai_engine import AIError
    install_candidates(monkeypatch, tmp_path)
    def review(*args, **kwargs):
        if cancelled:
            kwargs['cancel_event'].set()
        raise AIError('接口暂不可用', partial_items=[{'id': '0', 'score': 90,
            'verdict': 'match', 'violations': [], 'reason': '已完成的一张'}])
    monkeypatch.setattr(precision_search, 'review_candidates', review)
    request = app.NewJob(brief='纸张海报', sources=['behance'], ai_mode='codex', limit=2,
                        eagle_import=False, precision={'enabled': True})
    result = app.execute_job(app.make_job(request)['id'], request)
    assert result['status'] == ('cancelled' if cancelled else 'partial')
    assert [item['id'] for item in app._importable_items(result)] == ['0']
    assert result['precision']['pending_count'] == 3
    assert next(item for item in result['items'] if item['id'] == '0')['analysis_status'] == 'complete'


def test_retry_reuses_feedback_pixels_and_does_not_publish_private_paths(precision_api, tmp_path):
    record, job = completed(precision_api)
    from PIL import Image
    path = tmp_path / 'private-feedback.png'
    Image.new('RGB', (20, 20), 'red').save(path)
    job['items'][1]['local_path'] = str(path)
    app.write_job(job)
    precision_api.post(f"/api/visual-searches/{record['id']}/feedback", json={
        'result_id': 'b', 'vote': 'dislike', 'reason': '不要人物',
    })
    response = precision_api.post(f"/api/visual-searches/{record['id']}/external", json={'keywords': ['print poster']})
    assert response.status_code == 200
    context = app.VISUAL_CONTEXT[record['id']]
    assert context['feedback_examples'][0]['path'] == str(path)
    assert context['feedback_examples'][0]['role'] == 'negative'
    assert context['prior_feedback']['b']['vote'] == 'dislike'
    assert str(path) not in response.text


def test_links_only_with_both_targets_still_starts_external_search(precision_api, monkeypatch):
    def local_query(action):
        pytest.fail('A URL-only request has no local image or text to query')
    monkeypatch.setattr(app, 'collection_action', local_query)
    result = query(precision_api, text='', keywords=[], targets=['eagle', 'external'],
                   source_urls=['https://www.behance.net/pentagram'])
    assert result['status'] == 'queued'
    assert result['eagle']['status'] == 'skipped'


def test_negative_reference_is_not_used_as_local_positive_image(precision_api, monkeypatch, tmp_path):
    from PIL import Image
    path = tmp_path / 'negative.png'
    Image.new('RGB', (10, 10), 'blue').save(path)
    monkeypatch.setattr(app, '_uploaded_image_or_400', lambda _: {'path': str(path)})
    def local_query(action):
        class Local:
            def visual_search(self, **kwargs):
                assert not kwargs.get('image_paths')
                assert kwargs.get('image_path') is None
                assert kwargs['text'] == '纸张海报'
                return {'items': [], 'total': 0}
        return action(Local())
    monkeypatch.setattr(app, 'collection_action', local_query)
    result = query(precision_api, targets=['eagle', 'external'],
                   images=[{'image_id': 'b' * 32, 'role': 'negative'}])
    assert result['eagle']['status'] == 'complete'
