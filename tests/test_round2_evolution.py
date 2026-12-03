"""v0.18 Round 2 backend contracts: XHS 18060 probe, discovery hints, curation feedback, and recommended queries."""
from __future__ import annotations

import builtins
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

import app as hub
import eagle_collections
from art_collector import auto_discovery as discovery
from art_collector import platform_auth as auth
from art_collector.config import Config
from art_collector.eagle_client import EagleClient
from art_collector.evolution_engine import EvolutionEngine
from art_collector.storage import Storage, atomic_json

ROOT = Path(__file__).resolve().parents[1]
PREFIX = '/api/art-collector'


@pytest.fixture
def env(tmp_path, monkeypatch):
    jobs_dir = tmp_path / 'jobs'
    jobs_dir.mkdir()
    daily_dir = tmp_path / 'daily'
    monkeypatch.setattr(hub, 'DATA', jobs_dir)
    monkeypatch.setattr(hub, 'VISUAL_RESULTS', {})
    monkeypatch.setattr(hub, 'VISUAL_CONTEXT', {})
    monkeypatch.setenv('ART_COLLECTOR_DATA_DIR', str(daily_dir))
    monkeypatch.setenv('ART_COLLECTOR_ROOT', str(ROOT / 'art_collector_bundle'))
    monkeypatch.delenv('REFERENCE_HUB_DATA', raising=False)
    monkeypatch.delenv('REFERENCE_HUB_XHS_URL', raising=False)
    monkeypatch.delenv('REFERENCE_HUB_XHS_TOKEN', raising=False)
    monkeypatch.setattr(auth, '_active', {})
    monkeypatch.setattr(EagleClient, 'healthcheck', lambda self: {'online': True})
    monkeypatch.setattr(EagleClient, 'init_eagle_folders', lambda self, template, dry_run=False: {
        'root_folder_id': 'daily-root', 'folders': {}, 'operations': []})
    monkeypatch.setattr(EagleClient, 'counts', lambda self: {})
    monkeypatch.setattr(EagleClient, 'list_items', lambda self, folder_ids=None: [])
    cfg = Config(root=ROOT / 'art_collector_bundle', data_dir=daily_dir)
    with TestClient(hub.app) as client:
        yield client, cfg, jobs_dir, daily_dir


def test_xhs_auth_status_probe_states_and_origin_ssrf_guard(env, monkeypatch):
    client, _, _, _ = env
    monkeypatch.setattr(auth, '_browser', Mock(side_effect=AssertionError('must not touch CDP')))
    monkeypatch.setattr(auth.subprocess, 'Popen', Mock(side_effect=AssertionError('must not launch browser')))

    # 1. Online & logged in (with bearer token never echoed)
    monkeypatch.setenv('REFERENCE_HUB_XHS_TOKEN', 'xhs-super-secret-token')
    orig_client = httpx.Client

    def ok_transport(request):
        assert str(request.url) == 'http://127.0.0.1:18060/api/v1/login/status'
        assert request.headers['authorization'] == 'Bearer xhs-super-secret-token'
        return httpx.Response(200, json={'success': True, 'data': {'is_logged_in': True}})

    monkeypatch.setattr(auth.httpx, 'Client', lambda **kw: orig_client(transport=httpx.MockTransport(ok_transport), **kw))
    res = client.get(PREFIX + '/auth/status')
    assert res.status_code == 200
    xhs = res.json()['xiaohongshu']
    assert xhs['online'] is True and xhs['logged_in'] is True and xhs['state'] == 'logged_in'
    assert 'xhs-super-secret-token' not in res.text

    # 2. Online & not logged in
    monkeypatch.setattr(auth.httpx, 'Client', lambda **kw: orig_client(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={'success': True, 'data': {'is_logged_in': False}})),
        **kw,
    ))
    xhs_not_logged = client.get(PREFIX + '/auth/status').json()['xiaohongshu']
    assert xhs_not_logged['online'] is True and xhs_not_logged['logged_in'] is False and xhs_not_logged['state'] == 'not_logged_in'

    # 3. Offline / HTTP error / oversized response -> fail-closed
    monkeypatch.setattr(auth.httpx, 'Client', lambda **kw: orig_client(
        transport=httpx.MockTransport(lambda r: httpx.Response(503, text='down')),
        **kw,
    ))
    xhs_err = client.get(PREFIX + '/auth/status').json()['xiaohongshu']
    assert xhs_err == {'online': False, 'logged_in': False, 'state': 'offline', 'detail': '小红书本地服务(18060)未启动'}

    # 4. Invalid SSRF origins rejected before any HTTP call
    bad_client = Mock(side_effect=AssertionError('must reject non-localhost origin before HTTP call'))
    monkeypatch.setattr(auth.httpx, 'Client', bad_client)
    for bad_origin in (
        'https://127.0.0.1:18060',
        'http://169.254.169.254:18060',
        'http://evil.example:18060',
        'http://user:pass@127.0.0.1:18060',
        'http://127.0.0.1:80',
        'http://127.0.0.1:18060/extra',
    ):
        monkeypatch.setenv('REFERENCE_HUB_XHS_URL', bad_origin)
        st = auth._xiaohongshu_status()
        assert st['online'] is False and st['logged_in'] is False and st['state'] == 'offline'
    bad_client.assert_not_called()


def test_weibo_poll_status_sets_qr_expired_flag_and_hint(env, monkeypatch):
    _, cfg, _, _ = env
    auth._save_status(cfg, 'weibo', 'waiting_scan')
    cdp = Mock()
    cdp.call.return_value = {'result': {'value': {'expired': True, 'scanned': False}}}
    cdp.close = Mock()
    monkeypatch.setattr(auth, '_browser', lambda *a, **kw: SimpleNamespace(tab=lambda _: cdp))
    polled = auth.poll_status(cfg, 'weibo')
    assert polled['state'] == 'qr_expired'
    assert polled['qr_expired'] is True
    assert '过期' in polled['detail']


def test_discovery_structured_actionable_errors_and_partial_preservation(env, monkeypatch):
    _, cfg, _, _ = env

    # XHS SSRF invalid origin -> service_offline
    monkeypatch.setenv('REFERENCE_HUB_XHS_URL', 'http://evil.example:18060')
    entries, info, _ = discovery._discover_xiaohongshu([(None, '插画')], 5, set(), set())
    assert entries == []
    assert info['service_offline'] is True and info['error_code'] == 'service_offline' and info['action_hint']

    # XHS valid origin, note_id validation + xsec quoting + success=False auth_required
    monkeypatch.setenv('REFERENCE_HUB_XHS_URL', 'http://127.0.0.1:18060')
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={'success': False}))) as http:
        _, xhs_auth, _ = discovery._discover_xiaohongshu([(None, '插画')], 5, set(), set(), client=http)
    assert xhs_auth['auth_required'] is True and xhs_auth['error_code'] == 'auth_required'

    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={
        'success': True,
        'data': {'feeds': [
            {'id': '../bad', 'xsecToken': 'a&b', 'noteCard': {'cover': {'urlDefault': 'https://sns-img-bd.xhscdn.com/ok.jpg'}}},
            {'id': '65abcdef0123456789abcdef', 'xsecToken': 'a&b=1', 'noteCard': {'displayTitle': 'Good', 'cover': {'urlDefault': 'https://sns-img-bd.xhscdn.com/good.jpg'}}},
        ]},
    }))) as http:
        xhs_entries, xhs_ok, _ = discovery._discover_xiaohongshu([(None, '插画')], 5, set(), set(), client=http)
    assert len(xhs_entries) == 1
    assert 'xsec_token=a%26b%3D1' in xhs_entries[0]['source_url']
    assert xhs_ok['status'] == 'ok' and xhs_ok['error_code'] == ''

    # Pixiv preserves partial entries on page 2 HTTP 429
    auth._save_status(cfg, 'pixiv', 'logged_in')
    p_jar = cfg.data_dir / 'auth/pixiv_cookies.txt'
    p_jar.parent.mkdir(parents=True, exist_ok=True)
    p_jar.write_text('# Netscape HTTP Cookie File\n.pixiv.net\tTRUE\t/\tTRUE\t0\tPHPSESSID\tsess-pixiv\n')

    def pixiv_resp(request):
        if 'search' in request.url.path:
            if request.url.params.get('p') == '1':
                return httpx.Response(200, json={'body': {'illustManga': {'data': [{'id': '101', 'title': 'Art 1', 'userId': '1', 'userName': 'A'}]}}})
            return httpx.Response(429, text='rate limit')
        return httpx.Response(200, json={'body': [{'urls': {'original': 'https://i.pximg.net/img-original/101.png'}}]})

    with httpx.Client(transport=httpx.MockTransport(pixiv_resp)) as http:
        p_entries, p_info, _ = discovery._discover_pixiv([(None, 'concept')], 10, set(), set(), discovery.PlatformCircuitBreaker(), client=http, config=cfg)
    assert len(p_entries) == 1
    assert p_info['status'] == 'warning' and p_info['error_code'] == 'rate_limited' and p_info['action_hint']

    # Pinterest URL security hardening & ImportError service_offline
    bad_pins = [
        {'id': '1', 'src': 'http://i.pinimg.com/originals/1.jpg', 'origin': 'https://www.pinterest.com/pin/1/'},
        {'id': '2', 'src': 'https://user@i.pinimg.com/originals/2.jpg', 'origin': 'https://www.pinterest.com/pin/2/'},
        {'id': '3', 'src': 'https://i.pinimg.com/originals/3.jpg', 'origin': 'http://www.pinterest.com/pin/3/'},
        {'id': '4', 'src': 'https://i.pinimg.com/originals/4.jpg', 'origin': 'https://www.pinterest.com:8443/pin/4/'},
        {'id': '5', 'src': 'https://i.pinimg.com/originals/5.jpg', 'origin': 'https://www.pinterest.com/pin/5/'},
    ]
    pin_entries, pin_info, _ = discovery._discover_pinterest(
        [(None, 'concept')], 10, set(), set(),
        client=SimpleNamespace(search=lambda *a, **kw: bad_pins), config=cfg,
    )
    assert len(pin_entries) == 1 and pin_entries[0]['source_url'] == 'https://www.pinterest.com/pin/5/'
    assert pin_info['status'] == 'ok'

    orig_import = builtins.__import__

    def fail_pin_import(name, *args, **kwargs):
        if name == 'pinterest_dl':
            raise ImportError('missing')
        return orig_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', fail_pin_import)
    _, pin_offline, _ = discovery._discover_pinterest([(None, 'concept')], 5, set(), set(), client=None, config=cfg)
    assert pin_offline['service_offline'] is True and pin_offline['error_code'] == 'service_offline'


def test_curation_feedback_and_recommended_queries_loop(env, monkeypatch):
    client, cfg, jobs_dir, _ = env

    # 1. Job item curation (star + category) feeds EvolutionEngine safely
    job_id = 'c' * 32
    atomic_json(jobs_dir / job_id / 'job.json', {
        'id': job_id,
        'status': 'complete',
        'created_at': '2026-12-03T10:00:00+08:00',
        'items': [{
            'id': 'item1',
            'source': 'artstation',
            'category': '待分类',
            'tags': ['ac_run:123', '厚涂光影', '机械结构'],
            'title': 'Mech Concept /Users/alice/secret.png token=leaked',
            'local_path': str(jobs_dir / job_id / 'images/item1.png'),
            'starred': False,
        }],
    })
    patch_job = client.patch(f'/api/jobs/{job_id}/items/item1', json={'starred': True, 'category': '概念角色'})
    assert patch_job.status_code == 200
    assert 'local_path' not in patch_job.json()
    assert patch_job.json()['starred'] is True and patch_job.json()['category'] == '概念角色'

    # 2. Eagle item star feeds EvolutionEngine without altering PATCH /api/eagle/items response
    fake_eagle = Mock()
    fake_eagle.__enter__ = Mock(return_value=fake_eagle)
    fake_eagle.__exit__ = Mock(return_value=False)
    fake_eagle.star.return_value = {'id': 'e1', 'eagle_item_id': 'e1', 'starred': True}
    fake_eagle._last_starred_meta = {'title': '赛博废墟', 'tags': ['ac_queue:9', '赛博朋克', '强逆光']}
    monkeypatch.setattr(eagle_collections, 'EagleCollections', Mock(return_value=fake_eagle))
    patch_eagle = client.patch('/api/eagle/items/e1', json={'starred': True, 'library_key': 'lib1'})
    assert patch_eagle.status_code == 200
    assert patch_eagle.json() == {'id': 'e1', 'eagle_item_id': 'e1', 'starred': True}

    # 3. Preferences endpoint exposes recommended_queries + sanitized cues (no ac_*, paths, or secrets)
    prefs = client.get('/api/evolution/preferences').json()
    assert prefs['total_feedback'] == 2
    cues = [c['cue'] for c in prefs['liked_cues']]
    assert '概念角色' in cues and '厚涂光影' in cues and '赛博朋克' in cues
    assert all(not c.startswith('ac_') for c in cues)
    assert 'leaked' not in json.dumps(prefs) and '/Users/alice' not in json.dumps(prefs)
    recs = prefs['recommended_queries']
    assert 1 <= len(recs) <= 6
    assert any(r['source'] == 'preference' for r in recs)
    assert any(r['source'] == 'seed' for r in recs)
    for r in recs:
        assert 2 <= len(r['query']) <= 80
        assert 'filter:' not in r['query'] and 'min_faves:' not in r['query']

    # 4. Observatory & /status & /evolve all carry recommended_queries and keep observatory.preferences 4-key invariant
    obs = client.get(PREFIX + '/evolution/observatory').json()
    assert len(obs['recommended_queries']) >= 1
    assert set(obs['preferences'].keys()) == {'total_feedback', 'liked_cues', 'disliked_cues', 'platform_affinity'}
    status_obs = client.get(PREFIX + '/status').json()['observatory']
    assert status_obs['recommended_queries'] == obs['recommended_queries']

    # 5. Direct recommend_queries limit clamping
    storage = Storage(cfg.data_dir)
    try:
        engine = EvolutionEngine(cfg)
        assert len(engine.recommend_queries(storage, limit=50)) <= 12
        assert len(engine.recommend_queries(storage, limit=0)) == 1
    finally:
        storage.close()
