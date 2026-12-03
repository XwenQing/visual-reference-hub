"""Ideas remain previews; generation is cancellable and never creates searches."""
import importlib.util
from unittest.mock import Mock
import threading
import time

import pytest
from fastapi.testclient import TestClient
import app

PLAN = {'optimized_text': '纸箱与宠物相关的设计参考，包含纸箱猫窝、宠物包装与猫咪互动场景',
        'keywords': ['纸箱 猫窝 设计', 'cardboard pet packaging'],
        'sources': ['pinterest', 'behance'], 'must_have': '', 'exclude': '',
        'focus': ['subject', 'composition'], 'explanation': '分开检索结构设计、包装与场景。',
        'assumptions': ['尚未限定宠物种类，优先给出猫狗相关方向。']}

@pytest.fixture
def client(monkeypatch, tmp_path):
    if importlib.util.find_spec('idea_routes'):
        import idea_routes as ideas
        monkeypatch.setattr(ideas, 'TASKS', {})
        monkeypatch.setattr(ideas, 'CONTROLS', {})
        monkeypatch.setattr(ideas, 'EXECUTOR', Mock())
        monkeypatch.setattr(ideas, 'optimize_idea', Mock(return_value=PLAN.copy()))
        monkeypatch.setattr(ideas, '_check_provider', lambda mode: None)
        monkeypatch.setattr(ideas, '_api_config', lambda: {'api_key': 'test-secret', 'model': 'test', 'base_url': 'http://127.0.0.1:1'})
    monkeypatch.setattr(app, 'DATA', tmp_path)
    monkeypatch.setattr(app, 'QUEUE', Mock())
    monkeypatch.setattr(app, 'VISUAL_QUEUE', Mock())
    monkeypatch.setattr(app, 'EAGLE_QUEUE', Mock())
    with TestClient(app.app) as value:
        yield value


def create(client, **extra):
    res=client.post('/api/idea-optimizations', json={'text':'纸箱和宠物', 'ai_mode':'codex', **extra})
    assert res.status_code == 200, res.text
    return res.json()

@pytest.mark.parametrize('patch', [{'text':'  '}, {'ai_mode':'none'}, {'sources':['unsupported']}, {'instruction':'x'*1001}, {'previous_plan':{'optimized_text':'bad'}}])
def test_invalid_idea_is_rejected_before_generation(client, patch):
    response=client.post('/api/idea-optimizations',json={'text':'纸箱和宠物',**patch})
    assert response.status_code==422


def test_generation_is_queued_preview_without_search_or_job_writes(client):
    import idea_routes as ideas
    result=create(client)
    assert result['status']=='queued' and result['result'] is None
    assert result['ai_mode']=='codex'
    assert ideas.EXECUTOR.submit.call_count==1
    assert not app.QUEUE.submit.called and not app.VISUAL_QUEUE.submit.called and not app.EAGLE_QUEUE.submit.called
    assert not list(app.DATA.glob('*/job.json'))
    assert client.get('/api/idea-optimizations/'+result['id']).json()==result


def test_worker_returns_valid_plan_and_preserves_link_platform(client):
    import idea_routes as ideas
    result=create(client, source_urls=['https://www.artstation.com/jama'], previous_plan=PLAN, instruction='只看猫咪', ai_mode='api')
    fn,*args=ideas.EXECUTOR.submit.call_args.args
    fn(*args)
    response=client.get('/api/idea-optimizations/'+result['id']).json()
    assert response['status']=='complete' and response['result']['optimized_text']==PLAN['optimized_text']
    assert 'artstation' in response['result']['sources']
    kw=ideas.optimize_idea.call_args.kwargs
    assert kw['previous_plan']==PLAN and kw['instruction']=='只看猫咪'
    assert kw['api_config']['api_key']=='test-secret'
    assert 'test-secret' not in str(response)
    assert not list(app.DATA.glob('*/job.json'))


def test_cancel_queued_prevents_model_and_is_idempotent(client):
    import idea_routes as ideas
    result=create(client)
    response=client.post('/api/idea-optimizations/'+result['id']+'/cancel')
    assert response.json()['status']=='cancelled'
    fn,*args=ideas.EXECUTOR.submit.call_args.args;fn(*args)
    assert not ideas.optimize_idea.called
    assert client.post('/api/idea-optimizations/'+result['id']+'/cancel').json()['status']=='cancelled'


def test_cancel_running_never_publishes_late_result(client):
    import idea_routes as ideas
    ready=threading.Event(); release=threading.Event()
    def slow(*a,**kw):
        ready.set();release.wait(3);return PLAN.copy()
    ideas.optimize_idea.side_effect=slow
    result=create(client);fn,*args=ideas.EXECUTOR.submit.call_args.args
    thread=threading.Thread(target=fn,args=args);thread.start()
    assert ready.wait(1)
    assert client.get('/api/idea-optimizations/'+result['id']).json()['status']=='running'
    client.post('/api/idea-optimizations/'+result['id']+'/cancel');release.set();thread.join(2)
    response=client.get('/api/idea-optimizations/'+result['id']).json()
    assert response['status']=='cancelled' and response['result'] is None


def test_failure_is_safe_and_does_not_fallback(client):
    import idea_routes as ideas
    ideas.optimize_idea.side_effect=RuntimeError('secret provider crash test-secret')
    result=create(client,ai_mode='api');fn,*args=ideas.EXECUTOR.submit.call_args.args;fn(*args)
    response=client.get('/api/idea-optimizations/'+result['id']).json()
    assert response['status']=='failed' and response['error'] and response['result'] is None
    assert 'test-secret' not in str(response) and ideas.optimize_idea.call_count==1


def test_queue_is_bounded_and_expired_previews_are_removed(client):
    import idea_routes as ideas
    for _ in range(4):create(client)
    assert client.post('/api/idea-optimizations',json={'text':'纸箱和宠物'}).status_code==429
    old=next(iter(ideas.TASKS));ideas.TASKS[old].update(status='complete',updated_at=time.time()-3700)
    ideas.CONTROLS.pop(old)
    assert client.get('/api/idea-optimizations/'+old).status_code==404
    create(client)


def test_unknown_id_and_cross_origin_requests_are_rejected(client):
    assert client.get('/api/idea-optimizations/'+'a'*32).status_code==404
    assert client.post('/api/idea-optimizations/'+'a'*32+'/cancel').status_code==404
    assert client.post('/api/idea-optimizations',json={'text':'纸箱'},headers={'Origin':'https://example.com'}).status_code==403


def test_unavailable_provider_returns_actionable_error_without_queue(client, monkeypatch):
    import idea_routes as ideas
    from fastapi import HTTPException
    def unavailable(mode):
        raise HTTPException(400, '请先登录本机 Codex')
    monkeypatch.setattr(ideas, '_check_provider', unavailable)
    response = client.post('/api/idea-optimizations', json={'text':'宠物纸箱', 'ai_mode':'codex'})
    assert response.status_code == 400 and 'Codex' in response.json()['detail']
    assert not ideas.EXECUTOR.submit.called


def test_executor_failure_leaves_no_dangling_task(client):
    import idea_routes as ideas
    ideas.EXECUTOR.submit.side_effect = RuntimeError('internal secret')
    response = client.post('/api/idea-optimizations', json={'text':'宠物纸箱'})
    assert response.status_code == 503 and 'internal secret' not in response.text
    assert not ideas.TASKS and not ideas.CONTROLS


def test_invalid_output_is_not_published_and_key_is_not_leaked(client):
    import idea_routes as ideas
    from ai_engine import AIError
    for invalid in ({**PLAN, 'sources':['unsupported']}, {**PLAN, 'optimized_text':'x'*201}):
        ideas.optimize_idea.return_value = invalid
        result=create(client);fn,*args=ideas.EXECUTOR.submit.call_args.args;fn(*args)
        record=client.get('/api/idea-optimizations/'+result['id']).json()
        assert record['status']=='failed' and record['result'] is None
    ideas.optimize_idea.side_effect=AIError('safe wrapper test-secret')
    result=create(client,ai_mode='api');fn,*args=ideas.EXECUTOR.submit.call_args.args;fn(*args)
    assert 'test-secret' not in client.get('/api/idea-optimizations/'+result['id']).text


@pytest.mark.parametrize('mode', ['api', 'codex'])
def test_http_default_inputs_reach_real_engine_transport(client, monkeypatch, mode):
    import idea_routes as ideas
    import idea_optimizer
    import model_api
    import ai_engine
    monkeypatch.setattr(ideas, 'optimize_idea', idea_optimizer.optimize_idea)
    def api_transport(config, prompt, images, schema, name, validator, cancel, count):
        assert '纸箱和宠物' in prompt and images == []
        assert name == 'reference_idea_optimization'
        count()
        return validator(PLAN.copy())
    def codex_transport(prompt, schema, validator, images, directory, cancel, timeout):
        assert '纸箱和宠物' in prompt and images == []
        assert directory.is_dir()
        return validator(PLAN.copy())
    monkeypatch.setattr(model_api, '_structured_request', api_transport)
    monkeypatch.setattr(ai_engine, '_structured_request', codex_transport)
    monkeypatch.setattr(ai_engine, '_ensure_available', lambda: '/mock/codex')
    result=create(client,ai_mode=mode,sources=[],focus=[])
    fn,*args=ideas.EXECUTOR.submit.call_args.args;fn(*args)
    response=client.get('/api/idea-optimizations/'+result['id']).json()
    assert response['status']=='complete', response
    assert response['result']==PLAN
    assert response['ai_request_count']==1


def test_broken_saved_config_is_a_safe_provider_error(monkeypatch):
    import idea_routes as ideas
    from fastapi import HTTPException
    monkeypatch.setattr(ideas, '_api_config', Mock(side_effect=ValueError('private config contents')))
    with pytest.raises(HTTPException) as caught:
        ideas._check_provider('api')
    assert caught.value.status_code == 400
    assert 'private config contents' not in caught.value.detail
