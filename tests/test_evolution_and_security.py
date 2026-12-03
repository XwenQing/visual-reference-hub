"""v0.17 self-evolution observatory, preference memory, and security hardening contracts."""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

import app as hub
import art_collector_routes as routes
import collectors
import pixiv_collector
from art_collector import auto_discovery as discovery
from art_collector import platform_auth as auth
from art_collector.config import Config
from art_collector.contracts import validate
from art_collector.downloader import Downloader
from art_collector.eagle_client import EagleClient
from art_collector.evolution_engine import EvolutionEngine
from art_collector.service import Application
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
    monkeypatch.setattr(auth, '_active', {})
    monkeypatch.setattr(EagleClient, 'healthcheck', lambda self: {'online': True})
    monkeypatch.setattr(EagleClient, 'init_eagle_folders', lambda self, template, dry_run=False: {
        'root_folder_id': 'daily-root', 'folders': {}, 'operations': []})
    monkeypatch.setattr(EagleClient, 'counts', lambda self: {})
    monkeypatch.setattr(EagleClient, 'list_items', lambda self, folder_ids=None: [])
    cfg = Config(root=ROOT / 'art_collector_bundle', data_dir=daily_dir)
    with TestClient(hub.app) as client:
        yield client, cfg, jobs_dir, daily_dir


def _seed_candidate(storage: Storage, cid: str, run_id: str, platform: str, query_id: str, passed: bool, score: int = 24):
    cand = {
        'schema_version': '1.0.0',
        'candidate_id': cid,
        'run_id': run_id,
        'platform': platform,
        'discovery_source': {'discovery_mode': 'search', 'query_id': query_id, 'query_text': 'concept art'},
        'source_url': f'https://www.artstation.com/artwork/{cid}',
        'image_url': f'https://cdna.artstation.com/{cid}.jpg',
        'author': {'name': 'Artist', 'handle': 'artist', 'profile_url': 'https://www.artstation.com/artist', 'verified_from_source': True},
        'title': 'Concept',
        'collected_at': '2026-12-03T01:00:00+08:00',
        'state': 'candidate',
        'download': {'status': 'downloaded', 'is_original_res': True, 'local_path': '/tmp/x.jpg'},
        'dedupe_and_variant': {'is_duplicate_url': False, 'variant_role': 'primary'},
        'tags': [],
        'annotation': '',
        'score_id': 'score_' + cid,
    }
    storage.save_candidate(cand)
    cand['state'] = 'downloaded'
    storage.save_candidate(cand)
    cand['state'] = 'scored'
    storage.save_candidate(cand)
    cand['state'] = 'variant_resolved' if passed else 'rejected'
    storage.save_candidate(cand)
    storage.save_record('scorecards', 'score_' + cid, {
        'schema_version': '1.0.0',
        'score_id': 'score_' + cid,
        'candidate_id': cid,
        'run_id': run_id,
        'decision': 'pass' if passed else 'reject',
        'total_score': score,
        'hard_reject_flags': [] if passed else ['low_res'],
    })


def test_observatory_read_only_and_status_enrichment(env):
    client, cfg, _, _ = env
    storage = Storage(cfg.data_dir)
    try:
        _seed_candidate(storage, 'cand_artstation_00000001', 'run_1', 'artstation', 'as_q_environment_trending', True, 26)
        _seed_candidate(storage, 'cand_artstation_00000002', 'run_1', 'artstation', 'as_q_environment_trending', False, 12)
    finally:
        storage.close()

    res = client.get(PREFIX + '/evolution/observatory')
    assert res.status_code == 200
    obs = res.json()
    assert set(obs) >= {'platform_yield', 'seed_leaderboard', 'drift', 'preferences', 'recent_events', 'overrides'}
    art_row = next(r for r in obs['platform_yield'] if r['platform'] == 'artstation')
    assert art_row['discovered'] == 2
    assert art_row['passed'] == 1
    assert art_row['rejected'] == 1
    assert art_row['pass_rate'] == 0.5
    assert art_row['avg_score'] == 19.0
    seed_row = next(r for r in obs['seed_leaderboard'] if r['seed_id'] == 'as_q_environment_trending')
    assert seed_row['candidates_found'] == 2
    assert seed_row['pass_rate'] == 0.5
    assert not (cfg.data_dir / 'evolution/events.jsonl').exists()

    status_res = client.get(PREFIX + '/status')
    assert status_res.status_code == 200
    assert status_res.json()['observatory']['platform_yield'] == obs['platform_yield']


def test_seed_controls_mutate_overrides_and_log_schema_valid_events(env):
    client, cfg, _, _ = env
    seed_id = 'as_q_environment_trending'

    boost = client.post(PREFIX + '/evolution/seed', json={'seed_id': seed_id, 'action': 'boost'})
    assert boost.status_code == 200
    data = boost.json()
    assert data['seed_id'] == seed_id
    assert data['weight'] == pytest.approx(1.55)  # base 1.4 + 0.15

    cooldown = client.post(PREFIX + '/evolution/seed', json={'seed_id': seed_id, 'action': 'cooldown'})
    assert cooldown.status_code == 200
    assert cooldown.json()['status'] == 'cooldown'

    activate = client.post(PREFIX + '/evolution/seed', json={'seed_id': seed_id, 'action': 'activate'})
    assert activate.status_code == 200
    assert activate.json()['status'] == 'active'

    reset = client.post(PREFIX + '/evolution/seed', json={'seed_id': seed_id, 'action': 'reset'})
    assert reset.status_code == 200
    assert reset.json()['weight'] == pytest.approx(1.4)
    assert reset.json()['status'] == 'active'

    events_lines = (cfg.data_dir / 'evolution/events.jsonl').read_text(encoding='utf-8').splitlines()
    assert len(events_lines) == 4
    for line in events_lines:
        ev = json.loads(line)
        assert ev['actor'] == 'human_reviewer'
        validate(ev, cfg.schemas['evolution_event'])

    assert client.post(PREFIX + '/evolution/seed', json={'seed_id': '../bad', 'action': 'boost'}).status_code == 422
    assert client.post(PREFIX + '/evolution/seed', json={'seed_id': 'unknown_seed', 'action': 'boost'}).status_code == 400
    assert client.post(PREFIX + '/evolution/seed', json={'seed_id': seed_id, 'action': 'nuke'}).status_code == 422


def test_evolve_uses_real_query_stats_and_guardrails(env):
    client, cfg, _, _ = env
    storage = Storage(cfg.data_dir)
    try:
        for i in range(22):
            _seed_candidate(storage, f'cand_artstation_{i:08x}', 'run_big', 'artstation', 'as_q_environment_trending', True, 25)
    finally:
        storage.close()

    res = client.post(PREFIX + '/evolve', json={'mode': 'post-run', 'dry_run': False, 'apply_safe_updates': True})
    assert res.status_code == 200
    body = res.json()
    assert 'observatory' in body
    assert 'seed.as_q_environment_trending.weight' in body['overrides']
    new_weight = body['overrides']['seed.as_q_environment_trending.weight']
    assert 1.4 < new_weight <= 1.55


def test_visual_feedback_records_and_clears_preferences_safely(env):
    client, cfg, jobs_dir, _ = env
    job_id = 'a' * 32
    search_id = 'b' * 32
    atomic_json(jobs_dir / job_id / 'job.json', {
        'id': job_id,
        'status': 'complete',
        'created_at': '2026-12-03T01:00:00+08:00',
        'items': [{'id': 'res1', 'source': 'artstation', 'category': '氛围光影', 'title': 'Glow'}],
        'precision_options': {'enabled': False},
    })
    hub.VISUAL_RESULTS[search_id] = (1e12, {'id': search_id, 'status': 'complete', 'external_job_id': job_id, 'external': {'status': 'complete', 'items': []}, 'local': {'items': []}})

    res = client.post(f'/api/visual-searches/{search_id}/feedback', json={
        'result_id': 'res1',
        'vote': 'like',
        'reason': '暖色逆光，构图清晰 token=secret-leak /Users/alice/secret.txt',
    })
    assert res.status_code == 200

    prefs_res = client.get('/api/evolution/preferences')
    assert prefs_res.status_code == 200
    prefs = prefs_res.json()
    assert prefs['total_feedback'] == 1
    cues = [c['cue'] for c in prefs['liked_cues']]
    assert '暖色逆光' in cues and '构图清晰' in cues
    assert 'secret-leak' not in json.dumps(prefs)
    assert '/Users/alice' not in json.dumps(prefs)
    pref_file = cfg.data_dir / 'evolution/preferences.json'
    assert pref_file.stat().st_mode & 0o777 == 0o600

    cleared = client.post(PREFIX + '/evolution/preferences/clear')
    assert cleared.status_code == 200
    assert cleared.json()['cleared'] is True
    assert cleared.json()['preferences']['total_feedback'] == 0


def test_cookie_path_rejects_symlinks_null_bytes_and_oversized_files(env, tmp_path):
    client, cfg, _, _ = env
    real_cookie = tmp_path / 'real.txt'
    real_cookie.write_text('# Netscape HTTP Cookie File\n.pixiv.net\tTRUE\t/\tTRUE\t0\tPHPSESSID\tsess-val\n')
    symlink_cookie = tmp_path / 'link.txt'
    symlink_cookie.symlink_to(real_cookie)

    assert client.post(PREFIX + '/auth/pixiv/cookies', json={'cookie_path': str(symlink_cookie)}).status_code == 400
    assert client.post(PREFIX + '/auth/pixiv/cookies', json={'cookie_path': str(real_cookie) + '\x00.txt'}).status_code == 422

    big_cookie = tmp_path / 'big.txt'
    big_cookie.write_bytes(b'x' * 2_000_005)
    assert client.post(PREFIX + '/auth/pixiv/cookies', json={'cookie_path': str(big_cookie)}).status_code == 400

    with pytest.raises(collectors.SourceError):
        collectors._read_pinterest_cookies(str(symlink_cookie))
    with pytest.raises(collectors.SourceError):
        pixiv_collector._cookies({'pixiv_cookies': str(symlink_cookie)})

    assert client.post('/api/jobs', json={'brief': 'test brief', 'ai_mode': 'none', 'pinterest_cookies': str(symlink_cookie)}).status_code == 400


def test_downloader_blocks_ssrf_and_qr_rejects_svg(env, tmp_path, monkeypatch):
    _, cfg, _, _ = env
    dl = Downloader(tmp_path / 'staging')
    for bad_url in ('http://127.0.0.1/a.png', 'http://169.254.169.254/latest', 'http://10.0.0.1/a.png', 'http://localhost:8766/a.png'):
        with pytest.raises(ValueError):
            dl.download({'platform': 'artstation', 'image_url': bad_url, 'candidate_id': 'cand_1', 'download': {'is_original_res': True}})

    cdp = Mock()
    cdp.call.return_value = {'result': {'value': {'src': 'https://v2.qr.weibo.cn/inf/gen', 'clip': None}}}
    orig_client = httpx.Client
    monkeypatch.setattr(auth.httpx, 'Client', lambda **kw: orig_client(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, headers={'Content-Type': 'image/svg+xml'}, content=b'<svg></svg>')),
        **kw,
    ))
    img, state = auth._qr(cdp)
    assert img is None and state == 'waiting_scan'


def test_middleware_csrf_ipv6_security_headers_and_redaction(env):
    client, _, _, _ = env
    res_ipv6 = client.get('/api/workbench/summary', headers={'host': '[::1]:8766'})
    assert res_ipv6.status_code == 200
    assert res_ipv6.headers.get('X-Frame-Options') == 'DENY'
    assert res_ipv6.headers.get('Content-Security-Policy') == "frame-ancestors 'none'"

    assert client.post(PREFIX + '/evolve', json={}, headers={'sec-fetch-site': 'cross-site'}).status_code == 403
    assert client.post(PREFIX + '/evolve', json={}, headers={'referer': 'https://evil.example/attack'}).status_code == 403

    redacted = routes._public({'detail': 'csrftoken=abc xsrf_token=def SESSDATA=ghi\n.pixiv.net\tTRUE\t/\tTRUE\t0\tPHPSESSID\tsecret123'})
    for leak in ('abc', 'def', 'ghi', 'secret123'):
        assert leak not in redacted['detail']

    assert client.post(PREFIX + '/auto-run', json={'limit': True}).status_code == 422
    assert client.post(PREFIX + '/auto-run', json={'target_folder_id': '../bad'}).status_code == 422
