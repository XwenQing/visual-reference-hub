from __future__ import annotations

import ipaddress
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from art_collector import auto_discovery, platform_auth
from art_collector.cli import auto_run_exit_code
from art_collector.config import Config
from art_collector.downloader import MediaSecurityError, _validate_media_url
from art_collector.reporter import _outcome


def addr(ip):
    value = ipaddress.ip_address(ip)
    return [(2 if value.version == 4 else 10, 1, 6, '', (str(value), 0))]


def test_s7_fake_ip_exception_is_platform_bound_and_strict(monkeypatch):
    fake_resolver = lambda host, port: addr('198.18.0.4')
    monkeypatch.setenv('REFERENCE_HUB_FAKE_IP_POLICY', 'allowlist')
    assert _validate_media_url('https://i.pximg.net/a.jpg', resolver=fake_resolver,
                               platform='pixiv').hostname == 'i.pximg.net'
    rejected = [
        ('https://unlisted.example/a', fake_resolver, 'pixiv', 'download_fake_ip_blocked', 'allowlist'),
        ('https://i.pximg.net/a', fake_resolver, 'pinterest', 'download_fake_ip_blocked', 'allowlist'),
        ('https://i.pximg.net/a', lambda h,p: addr('198.18.1.1') + addr('10.0.0.4'), 'pixiv', 'download_fake_ip_blocked', 'allowlist'),
        ('https://198.18.0.1/a', fake_resolver, 'pixiv', 'media_host_non_public', 'allowlist'),
        ('https://evil-pximg.net/a', fake_resolver, 'pixiv', 'download_fake_ip_blocked', 'allowlist'),
        ('https://i.pximg.net.evil.com/a', fake_resolver, 'pixiv', 'download_fake_ip_blocked', 'allowlist'),
        ('https://i.pximg.net/a', fake_resolver, 'pixiv', 'download_fake_ip_blocked', 'off'),
        ('https://i.pximg.net/a', lambda h,p: addr('::1'), 'pixiv', 'media_host_non_public', 'allowlist'),
        ('https://i.pximg.net/a', lambda h,p: addr('fd00::1'), 'pixiv', 'media_host_non_public', 'allowlist'),
    ]
    for url, resolver, platform, code, policy in rejected:
        with pytest.raises(MediaSecurityError) as exc:
            _validate_media_url(url, resolver=resolver, platform=platform, fake_ip_policy=policy)
        assert isinstance(exc.value, ValueError) and exc.value.code == code


def test_preflight_request_rejects_arbitrary_urls_and_invalid_platform():
    from pydantic import ValidationError
    from art_collector_routes import DownloadPreflightRequest
    with pytest.raises(ValidationError):
        DownloadPreflightRequest(platforms=['pixiv'], url='https://attacker.example')
    with pytest.raises(ValidationError):
        DownloadPreflightRequest(platforms=['unknown'])


def test_balanced_discovery_lists_all_platforms_and_redistributes(tmp_path, monkeypatch):
    monkeypatch.setattr(auto_discovery, 'EvolutionEngine', lambda config: SimpleNamespace(status=lambda: {'overrides': {}}))
    selected = list(auto_discovery.SUPPORTED_PLATFORMS)
    for budget in (3, 12, 50):
        calls = {p: 0 for p in selected}
        def make_discover(platform):
            def discover(queries, needed, *args, **kwargs):
                calls[platform] += 1
                # First pass returns empty for ArtStation; pass two can backfill it.
                count = 0 if platform == 'artstation' and calls[platform] == 1 else needed
                entries = [{'platform': platform, 'source_url': f'https://{platform}.example/{calls[platform]}-{i}',
                            'image_url': f'https://{platform}.example/{calls[platform]}-{i}.jpg'} for i in range(count)]
                return entries, {'platform': platform, 'status': 'ok', 'found': count}, {}
            return discover
        names = {'artstation':'_discover_artstation','pinterest':'_discover_pinterest','x_twitter':'_discover_x_twitter',
                 'pixiv':'_discover_pixiv','weibo':'_discover_weibo','xiaohongshu':'_discover_xiaohongshu'}
        for p,name in names.items():
            monkeypatch.setattr(auto_discovery, name, make_discover(p))
        config = SimpleNamespace(data_dir=tmp_path / str(budget), sources={})
        config.data_dir.mkdir(parents=True, exist_ok=True)
        result = auto_discovery.discover_from_sources(config, platforms=selected, query='x', limit=budget,
                                                      candidate_budget=budget, strategy='balanced')
        rows = result['platform_statuses']
        assert [r['platform'] for r in rows] == selected
        assert len({r['platform'] for r in rows}) == len(selected)
        assert all('attempt_state' in r and 'quota' in r for r in rows)
        assert sum(result['allocation'].values()) == budget
        assert len(result['entries']) <= budget
        assert calls['artstation'] >= 1


@pytest.mark.parametrize('outcome,code', [('halted_compliance',3),('import_verification_failed',4),('cancelled',10),
    ('access_failed',7),('download_failed',8),('screening_failed',9),('pending_import',2),
    ('partial_success',6),('success',0),('no_new_items',0)])
def test_cli_exit_table_and_legacy_fallback(outcome, code):
    assert auto_run_exit_code({'outcome': outcome}) == code
    assert auto_run_exit_code({'status':'completed','compliance_status':{'captcha_or_ban_detected':False}}) == 0
    assert auto_run_exit_code({'status':'completed_with_pending'}) == 2
    assert auto_run_exit_code({'status':'aborted_error','compliance_status':{'captcha_or_ban_detected':True}}) == 3


def test_outcome_windows_precedence_and_later_stages():
    def total(**kw):
        values = dict(discovered=0, downloaded=0, full_res_inspected=0, passed=0, imported=0, queued_pending=0)
        values.update(kw)
        return values
    statuses=[{'platform':'pinterest','status':'network_error','attempted':True,'attempt_state':'attempted_failed'}]
    assert _outcome(total(), statuses, [], {}, {}) == ('access_failed', None)
    assert _outcome(total(discovered=50), [{'status':'ok','attempted':True,'attempt_state':'attempted_ok'}], [], {}, {}) == ('download_failed', None)
    assert _outcome(total(discovered=1,downloaded=1), [{'status':'ok','attempted':True,'attempt_state':'attempted_ok'}], [], {}, {}) == ('screening_failed', None)
    assert _outcome(total(discovered=1,downloaded=1,full_res_inspected=1,passed=1,imported=1),
                     [{'status':'ok','attempted':True,'attempt_state':'attempted_ok'}], [], {}, {},
                     {'verified_item_ids':['x']}) == ('success', None)


def test_xhs_timeout_states_cache_and_status_endpoint_agreement(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import app as hub
    from art_collector.eagle_client import EagleClient
    monkeypatch.setenv('ART_COLLECTOR_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('ART_COLLECTOR_ROOT', str(Path(__file__).resolve().parents[1] / 'art_collector_bundle'))
    monkeypatch.setenv('REFERENCE_HUB_XHS_TOKEN', 'step2-unique')
    monkeypatch.setattr(EagleClient, 'healthcheck', lambda self: {'online': False, 'folders_complete': False})
    monkeypatch.setattr(hub, 'eagle_status', lambda: {'available': False})
    orig = platform_auth._xiaohongshu_status
    monkeypatch.setattr(platform_auth, '_xiaohongshu_status', lambda client=None: {
        'online': True, 'logged_in': True, 'state': 'logged_in', 'detail': '已连接并登录'})
    with TestClient(hub.app) as client:
        canonical = client.get('/api/art-collector/platforms/status?refresh=1').json()
        auth = client.get('/api/art-collector/auth/status').json()
        status = client.get('/api/status').json()
    assert canonical['platforms']['xiaohongshu']['state'] == 'logged_in'
    for platform in canonical['platforms']:
        assert auth['platforms'][platform]['state'] == canonical['platforms'][platform]['state']
        assert status['platforms'][platform]['state'] == canonical['platforms'][platform]['state']
    monkeypatch.setattr(platform_auth, '_xiaohongshu_status', orig)
    def error_client(exc):
        return httpx.Client(transport=httpx.MockTransport(lambda request: (_ for _ in ()).throw(exc)))
    with error_client(httpx.ConnectError('offline')) as client:
        assert platform_auth._xiaohongshu_status(client)['state'] == 'offline'
    with error_client(httpx.ReadTimeout('slow')) as client:
        assert platform_auth._xiaohongshu_status(client)['state'] == 'timeout_unknown'


def test_outcome_precedence_rows_1_to_10():
    base = dict(discovered=1, downloaded=1, full_res_inspected=1, passed=1, imported=1, queued_pending=0)
    good = [{'attempted': True, 'status':'ok', 'attempt_state':'attempted_ok'}]
    assert _outcome(base, good, [], {'captcha_or_ban_detected':True}, {}, {'count_mismatch_detected':True}, True)[0] == 'halted_compliance'
    assert _outcome(base, good, [], {}, {}, {'count_mismatch_detected':True}, True)[0] == 'import_verification_failed'
    assert _outcome(base, good, [], {}, {}, {}, True)[0] == 'cancelled'
    assert _outcome(dict(base, discovered=0), [{'attempted':True,'status':'network_error','attempt_state':'attempted_failed'}], [], {}, {})[0] == 'access_failed'
    assert _outcome(dict(base, downloaded=0), good, [], {}, {})[0] == 'download_failed'
    assert _outcome(dict(base, full_res_inspected=0), good, [], {}, {})[0] == 'screening_failed'
    assert _outcome(dict(base, imported=0, queued_pending=1), good, [], {}, {})[0] == 'pending_import'
    assert _outcome(base, good + [{'attempted':True,'status':'network_error','attempt_state':'attempted_failed'}], [], {}, {}, {'verified_item_ids':['x']})[0] == 'partial_success'
    assert _outcome(base, good, [], {}, {}, {'verified_item_ids':['x']})[0] == 'success'
    assert _outcome(dict(base, discovered=0, downloaded=0, full_res_inspected=0, passed=0, imported=0),
                     [{'attempted':True,'status':'empty','attempt_state':'attempted_empty'}], [], {}, {}) == ('no_new_items','no_match')


def _candidate(platform, url):
    return {'platform': platform, 'image_url': url, 'candidate_id': 'cand_test_12345678',
            'run_id': 'run_test_12345678', 'download': {'is_original_res': True}}


def test_downloader_preserves_media_security_error_codes(tmp_path, monkeypatch):
    from art_collector import downloader as module
    from art_collector.downloader import Downloader, DownloadFailure
    monkeypatch.setenv('REFERENCE_HUB_FAKE_IP_POLICY', 'off')
    monkeypatch.setattr(module.socket, 'getaddrinfo', lambda *a, **k: addr('198.18.0.9'))
    dl = Downloader(tmp_path, client=Mock())
    dl._own_client = True
    candidate = _candidate('pixiv', 'https://i.pximg.net/a.jpg')
    with pytest.raises(DownloadFailure) as exc:
        dl.download(candidate)
    assert exc.value.error['error_code'] == 'download_fake_ip_blocked'
    monkeypatch.setattr(module.socket, 'getaddrinfo', lambda *a, **k: addr('10.0.0.5'))
    candidate = _candidate('pixiv', 'https://i.pximg.net/a.jpg')
    with pytest.raises(DownloadFailure) as exc:
        dl.download(candidate)
    assert exc.value.error['error_code'] == 'media_host_non_public'


def test_downloader_never_routes_through_ambient_proxy(tmp_path, monkeypatch):
    from art_collector import downloader as module
    captured = {}
    class FakeClient:
        def __init__(self, **kwargs):
            captured.update(kwargs)
        def close(self):
            pass
    monkeypatch.setattr(module.httpx, 'Client', FakeClient)
    monkeypatch.setenv('HTTPS_PROXY', 'http://user:pass@proxy.example:8080')
    dl = module.Downloader(tmp_path)
    assert captured['trust_env'] is False and captured['follow_redirects'] is False
    assert 'proxy' not in captured


def test_platform_snapshot_frozen_states_and_access_modes(tmp_path, monkeypatch):
    config = Config(root=Path(__file__).resolve().parents[1] / 'art_collector_bundle', data_dir=tmp_path)
    monkeypatch.setattr(platform_auth, 'get_xhs_status', lambda refresh=False: {
        'online': True, 'logged_in': False, 'state': 'not_logged_in', 'detail': '请登录'})
    snapshot = platform_auth._build_platform_status_snapshot(config)
    rows = snapshot['platforms']
    assert rows['xiaohongshu']['state'] == 'needs_login'
    assert rows['artstation']['state'] == 'online' and rows['artstation']['logged_in'] is None
    assert rows['pinterest']['state'] == 'online' and rows['x_twitter']['state'] == 'online'
    assert rows['pixiv']['access_mode'] == 'dedicated_chrome'
    assert rows['pixiv']['state'] == 'needs_login'
    assert rows['weibo']['access_mode'] == 'qr_login'


def test_known_error_aggregation_keeps_platform_and_counts():
    from art_collector.reporter import _safe_errors, _structured_errors
    values = [{'error_code':'network_error','failed_stage':'discovery','platform':'pinterest',
               'user_message':'来源暂时无法访问。','recoverable':True,'next_action':'检查网络后重试。',
               'run_id':'run_1','technical_detail':'ConnectError'} for _ in range(3)]
    safe = _safe_errors(values, 'run_1')
    assert all(row['platform'] == 'pinterest' for row in safe)
    structured = _structured_errors(values, 'run_1')
    assert len(structured) == 1 and structured[0]['count'] == 3
    assert structured[0]['platform'] == 'pinterest'
    assert structured[0]['next_action']['zone'] == 'D'


def test_priority_fill_cascades_and_post_truncation_ledger_matches(tmp_path, monkeypatch):
    monkeypatch.setattr(auto_discovery, 'EvolutionEngine', lambda config: SimpleNamespace(status=lambda: {'overrides': {}}))
    selected = list(auto_discovery.SUPPORTED_PLATFORMS)
    calls = []
    def mock_discover(platform):
        def fn(queries, needed, *args, **kwargs):
            calls.append((platform, needed))
            count = 0 if platform == selected[0] else needed + 2
            entries = [{'platform':platform,'source_url':f'https://{platform}.example/{i}',
                        'image_url':f'https://{platform}.example/{i}.jpg'} for i in range(count)]
            return entries, {'platform':platform,'status':'ok','found':count}, {}
        return fn
    for p, name in {'artstation':'_discover_artstation','pinterest':'_discover_pinterest','x_twitter':'_discover_x_twitter',
                    'pixiv':'_discover_pixiv','weibo':'_discover_weibo','xiaohongshu':'_discover_xiaohongshu'}.items():
        monkeypatch.setattr(auto_discovery, name, mock_discover(p))
    config=SimpleNamespace(data_dir=tmp_path, sources={})
    result=auto_discovery.discover_from_sources(config, platforms=selected, query='x', limit=3,
                                                candidate_budget=3, strategy='priority_fill')
    assert calls[0][0] == selected[0] and calls[1][0] == selected[1]
    assert len(result['entries']) == 3
    rows=result['platform_statuses']
    kept={p:sum(e['platform']==p for e in result['entries']) for p in selected}
    assert all(row['found']==kept[row['platform']] for row in rows)
    assert all('attempt_state' in row and 'quota' in row for row in rows)


def test_preflight_uses_canary_hosts_public_mode_and_bounded_dns(monkeypatch):
    import art_collector_routes as routes
    monkeypatch.setattr(routes, '_resolve_addresses', lambda host, port: addr('8.8.8.8'))
    result=routes._download_preflight_locked(routes.DownloadPreflightRequest(platforms=['artstation','pixiv','weibo','pinterest','x_twitter','xiaohongshu']))
    assert result['network_mode'] == 'direct'
    assert {row['host'] for row in result['hosts']} == set(routes._PREFLIGHT_CANARIES.values())
    assert all(row['resolved_class']=='public' for row in result['hosts'])
    monkeypatch.setattr(routes, '_resolve_addresses', lambda host, port: addr('127.0.0.1'))
    result=routes._download_preflight_locked(routes.DownloadPreflightRequest(platforms=['pixiv']))
    assert result['hosts'][0]['resolved_class']=='loopback'
