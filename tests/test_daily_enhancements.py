"""v0.16 backend contracts, using only isolated synthetic sessions/media and fake services."""
import base64
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

import app as hub
import art_collector_routes as routes
import collectors
from art_collector import auto_discovery as discovery
from art_collector import platform_auth as auth
from art_collector.config import Config
from art_collector.contracts import validate
from art_collector.eagle_client import EagleClient
from art_collector.scorer import DIMENSIONS
from art_collector.service import Application
from art_collector.storage import atomic_json

ROOT = Path(__file__).resolve().parents[1]
PREFIX = '/api/art-collector'
QR = 'data:image/png;base64,' + base64.b64encode(b'synthetic-qr').decode()


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setenv('ART_COLLECTOR_DATA_DIR', str(tmp_path / 'state'))
    for key in ('PIXIV_COOKIES', 'WEIBO_COOKIES', 'PINTEREST_COOKIES', 'ART_COLLECTOR_ROOT'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(auth, '_active', {})
    return Config(root=ROOT / 'art_collector_bundle', data_dir=tmp_path / 'state')


@pytest.fixture
def client(config):
    with TestClient(hub.app) as value:
        yield value


def jar_file(config, platform, expiry=0, extra='', path=None):
    path = path or config.data_dir / 'auth' / (platform + '_cookies.txt')
    path.parent.mkdir(parents=True, exist_ok=True)
    domain, name = ('pixiv.net', 'PHPSESSID') if platform == 'pixiv' else ('weibo.cn', 'SUB') if platform == 'weibo' else ('pinterest.com', '_pinterest_sess')
    path.write_text(f'# Netscape HTTP Cookie File\n.{domain}\tTRUE\t/\tTRUE\t{expiry}\t{name}\tfixture-session-{platform}\n' + extra)
    return path


@pytest.mark.parametrize('limit', [1, 80, 100])
def test_auto_run_accepts_higher_limits_and_target(client, monkeypatch, limit):
    run = Mock(return_value={'status': 'completed'})
    monkeypatch.setattr(Application, 'auto_run', run)
    response = client.post(PREFIX + '/auto-run', json={'limit': limit, 'target_folder_id': 'custom-folder'})
    assert response.status_code == 200
    assert run.call_args.kwargs['limit'] == limit
    assert run.call_args.kwargs['target_folder_id'] == 'custom-folder'
    assert run.call_args.kwargs['platforms'] == ['artstation', 'pinterest', 'x_twitter', 'pixiv', 'weibo', 'xiaohongshu']


@pytest.mark.parametrize('body', [{'limit': 101}, {'limit': 0}, {'target_folder_id': 'a' * 101}])
def test_auto_run_rejects_invalid_bounds(client, monkeypatch, body):
    run = Mock()
    monkeypatch.setattr(Application, 'auto_run', run)
    assert client.post(PREFIX + '/auto-run', json=body).status_code == 422
    run.assert_not_called()


def test_auth_status_is_fast_filesystem_only_and_version_matches(config, client, monkeypatch):
    monkeypatch.setattr(auth, '_browser', Mock(side_effect=AssertionError('must not connect')))
    monkeypatch.setattr(auth.subprocess, 'Popen', Mock(side_effect=AssertionError('must not launch')))
    assert hub.VERSION == '0.19.1'
    assert '?v=0.19.1' in (ROOT / 'static/index.html').read_text()
    result = client.get(PREFIX + '/auth/status')
    assert result.status_code == 200
    assert isinstance(result.json()['chrome_available'], bool)
    assert not result.json()['pixiv']['logged_in']
    assert not result.json()['weibo']['logged_in']
    assert result.json()['xiaohongshu']['state'] in ('offline', 'not_logged_in', 'logged_in')


@pytest.mark.parametrize('platform', ['pixiv', 'weibo'])
@pytest.mark.parametrize('expiry,logged', [(0, True), (4102444800, True), (1, False)])
def test_cookie_presence_and_expiry(config, platform, expiry, logged):
    jar_file(config, platform, expiry)
    result = auth.get_all_status(config)[platform]
    assert result['logged_in'] is logged
    assert 'fixture-session' not in json.dumps(result)


@pytest.mark.parametrize('platform', ['pixiv', 'weibo'])
def test_import_scopes_sessions_restart_and_logout(config, client, monkeypatch, tmp_path, platform):
    imported = jar_file(config, platform, path=tmp_path / 'import.txt',
                        extra='.evil.test\tTRUE\t/\tFALSE\t0\tprivate\tforeign-secret\n')
    response = client.post(PREFIX + f'/auth/{platform}/cookies', json={'cookie_path': str(imported)})
    assert response.status_code == 200 and response.json()['logged_in']
    saved = config.data_dir / 'auth' / (platform + '_cookies.txt')
    assert 'foreign-secret' not in saved.read_text()
    assert saved.stat().st_mode & 0o777 == 0o600
    assert 'fixture-session' not in response.text
    assert str(imported) not in response.text
    assert 'fixture-session' not in (config.data_dir / 'auth/sessions.json').read_text()
    monkeypatch.setattr(auth, '_browser', lambda *a, **kw: None)
    reloaded = Config(root=config.root, data_dir=config.data_dir)
    assert auth.poll_status(reloaded, platform)['logged_in']
    assert client.get(PREFIX + f'/auth/{platform}/status').json()['logged_in']
    response = client.post(PREFIX + f'/auth/{platform}/logout')
    assert response.status_code == 200 and not response.json()['logged_in']
    assert not saved.exists() and imported.exists()
    assert not auth.poll_status(reloaded, platform)['logged_in']


def test_environment_cookie_file_and_expired_import(config, monkeypatch, tmp_path):
    external = jar_file(config, 'pixiv', path=tmp_path / 'env.txt')
    monkeypatch.setenv('PIXIV_COOKIES', str(external))
    assert auth.get_all_status(config)['pixiv']['logged_in']
    monkeypatch.setattr(auth, '_browser', lambda *a, **kw: None)
    assert not auth.logout(config, 'pixiv')['logged_in']
    assert external.exists()  # Never delete user-supplied exports.
    import pixiv_collector
    assert not list(pixiv_collector._cookies({}))
    assert list(pixiv_collector._cookies({'pixiv_cookies': str(external)}))  # Explicit user override.
    external = jar_file(config, 'pixiv', expiry=1, path=external)
    with pytest.raises(ValueError):
        auth.save_cookie_file(config, 'pixiv', external)


@pytest.mark.parametrize('method,path,body', [('get', '/status', None), ('post', '/start', {}),
                                           ('post', '/logout', {}), ('post', '/cookies', {'cookie_path': '/synthetic'}),
                                           ('post', '/cookies', None)])
def test_auth_rejects_unknown_platform(client, method, path, body):
    response = client.request(method.upper(), PREFIX + '/auth/unknown' + path, json=body)
    assert response.status_code in (400, 404)


def test_auth_errors_and_validation_never_echo_credentials(client, monkeypatch):
    monkeypatch.setattr(auth, 'start_login', Mock(side_effect=RuntimeError('SUB=fixture-secret token=private')))
    response = client.post(PREFIX + '/auth/weibo/start')
    assert response.status_code == 400 and 'fixture-secret' not in response.text and 'private' not in response.text
    response = client.post(PREFIX + '/auth/weibo/cookies', json={'cookie_path': {'secret': 'private'}})
    assert response.status_code == 422 and 'private' not in response.text
    response = client.post(PREFIX + '/auth/pixiv/cookies', json={'cookie_path': '/does-not-exist/secret-session'})
    assert response.status_code == 400 and 'secret-session' not in response.text


def test_public_response_redacts_nested_credentials(client, monkeypatch):
    monkeypatch.setattr(auth, 'get_all_status', lambda _: {'cookie': 'hidden-cookie', 'nested': [
        {'token': 'hidden-token', 'password': 'hidden-password', 'authorization': 'hidden-auth',
         'detail': 'SUB=hidden-sub PHPSESSID=hidden-pixiv'}]})
    response = client.get(PREFIX + '/auth/status')
    for value in ('hidden-cookie', 'hidden-token', 'hidden-password', 'hidden-auth', 'hidden-sub', 'hidden-pixiv'):
        assert value not in response.text


@pytest.mark.parametrize('value', ['Cookie: a=private-one; b=private-two',
    'Authorization: Bearer private-one', 'Authorization=Basic private-one',
    'https://user:private-one@example.org/', 'https://example.org/?token=private-one&xsec_token=private-two'])
def test_public_strings_redact_credential_formats(value):
    clean = routes._public({'detail': value})
    assert 'private-one' not in clean['detail'] and 'private-two' not in clean['detail']


class FakeCDP:
    def __init__(self, cookies=None):
        self.cookies = cookies or []
        self.calls = []

    def call(self, method, params=None):
        self.calls.append((method, params))
        if method == 'Network.getCookies':
            return {'cookies': self.cookies}
        if method == 'Runtime.evaluate':
            return {'result': {'value': {'clip': {'x': 10, 'y': 20, 'width': 180, 'height': 180, 'scale': 1}}}}
        if method == 'Page.captureScreenshot':
            return {'data': QR.split(',', 1)[1]}
        return {}

    def close(self):
        pass


@pytest.mark.parametrize('platform,option', [('weibo', 'background'), ('pixiv', 'newWindow')])
def test_login_target_uses_only_the_platform_window_option(config, monkeypatch, platform, option):
    browser = auth._Browser(config, 9336)
    monkeypatch.setattr(browser, 'verify', lambda: {'webSocketDebuggerUrl': 'ws://127.0.0.1:9336/browser'})
    cdp = Mock()
    cdp.call.return_value = {'targetId': 'login-tab'}
    monkeypatch.setattr(auth, '_CDP', lambda *a: cdp)
    browser.open(platform)
    cdp.call.assert_called_once_with('Target.createTarget', {'url': auth.LOGIN_URLS[platform], option: True})
    assert browser.tabs[platform] == 'login-tab'
    cdp.close.assert_called_once_with()


@pytest.mark.parametrize('field', ['src', 'canvasDataUrl'])
def test_qr_uses_embedded_image_without_painted_bounds(monkeypatch, field):
    cdp = Mock()
    cdp.call.return_value = {'result': {'value': {field: QR, 'clip': None}}}
    http = Mock(side_effect=AssertionError('embedded images need no HTTP request'))
    monkeypatch.setattr(auth.httpx, 'Client', http)
    assert auth._qr(cdp) == (QR, 'waiting_scan')
    assert cdp.call.call_args.args[0] == 'Runtime.evaluate'
    assert cdp.call.call_count == 1
    http.assert_not_called()


@pytest.mark.parametrize('host', ['v2.qr.weibo.cn', 'qr.weibo.cn', 'login.sina.com.cn', 'passport.weibo.com'])
def test_qr_fetches_official_image_without_painted_bounds(monkeypatch, host):
    source = f'https://{host}/inf/gen?api_key=synthetic-signed-qr'
    cdp = Mock()
    cdp.call.return_value = {'result': {'value': {'src': source, 'clip': None}}}
    original_client = httpx.Client
    def respond(request):
        assert request.method == 'GET' and str(request.url) == source
        assert request.headers['referer'] == 'https://passport.weibo.com/'
        assert 'cookie' not in request.headers
        return httpx.Response(200, headers={'Content-Type': 'image/png; charset=binary'}, content=b'synthetic-qr')
    make_client = Mock(side_effect=lambda **kw: original_client(transport=httpx.MockTransport(respond), **kw))
    monkeypatch.setattr(auth.httpx, 'Client', make_client)
    assert auth._qr(cdp) == (QR, 'waiting_scan')
    make_client.assert_called_once_with(timeout=4, trust_env=False, follow_redirects=False)
    assert cdp.call.call_count == 1  # No screenshot is possible in this unpainted tab.


@pytest.mark.parametrize('source', ['http://v2.qr.weibo.cn/qr', 'https://evil.test/qr',
    'https://v2.qr.weibo.cn.evil.test/qr', 'https://user:private@v2.qr.weibo.cn/qr'])
def test_qr_does_not_fetch_untrusted_sources(monkeypatch, source):
    cdp = Mock()
    cdp.call.return_value = {'result': {'value': {'src': source, 'clip': None}}}
    http = Mock(side_effect=AssertionError('untrusted QR source'))
    monkeypatch.setattr(auth.httpx, 'Client', http)
    assert auth._qr(cdp) == (None, 'waiting_scan')
    http.assert_not_called()
    assert cdp.call.call_count == 1


@pytest.mark.parametrize('failure', ['html', 'oversized', 'empty', 'redirect', 'connection'])
def test_qr_rejects_invalid_fetches_and_falls_back_to_screenshot(monkeypatch, failure):
    cdp = FakeCDP()
    original_call = cdp.call
    clip = {'x': 10, 'y': 20, 'width': 180, 'height': 180, 'scale': 1}
    def call(method, params=None):
        if method == 'Runtime.evaluate':
            return {'result': {'value': {'src': 'https://v2.qr.weibo.cn/inf/gen?api_key=private', 'clip': clip}}}
        return original_call(method, params)
    cdp.call = call
    requests = []
    def respond(request):
        requests.append(request)
        if failure == 'connection':
            raise httpx.ConnectError('token=private', request=request)
        if failure == 'redirect':
            return httpx.Response(302, headers={'Location': 'https://evil.test/private'})
        content_type = 'text/html' if failure == 'html' else 'image/png'
        content = b'x' * (1024 * 1024 + 1) if failure == 'oversized' else b'' if failure == 'empty' else b'private'
        return httpx.Response(200, headers={'Content-Type': content_type}, content=content)
    original_client = httpx.Client
    monkeypatch.setattr(auth.httpx, 'Client', lambda **kw: original_client(transport=httpx.MockTransport(respond), **kw))
    assert auth._qr(cdp) == (QR, 'waiting_scan')
    assert len(requests) == 1
    assert cdp.calls == [('Page.captureScreenshot', {'format': 'png', 'clip': clip, 'captureBeyondViewport': True})]


@pytest.mark.parametrize('ready', [True, False])
def test_weibo_start_waits_for_delayed_qr_with_bounded_retries(config, monkeypatch, ready):
    browser = Mock()
    browser.tab.return_value = FakeCDP()
    monkeypatch.setattr(auth, '_browser', lambda *a, **kw: browser)
    qr = Mock(side_effect=[(None, 'waiting_scan')] * 19 + [(QR if ready else None, 'waiting_scan')])
    monkeypatch.setattr(auth, '_qr', qr)
    sleep = Mock()
    monkeypatch.setattr(auth.time, 'sleep', sleep)
    result = auth.start_login(config, 'weibo')
    assert result['qr_image_data_url'] == (QR if ready else None)
    assert qr.call_count == 20 and sleep.call_count == 19
    assert sum(call.args[0] for call in sleep.call_args_list) <= 4


@pytest.mark.parametrize('platform,state', [('weibo', 'waiting_scan'), ('pixiv', 'waiting_login')])
def test_login_start_qr_poll_persistence_and_refresh(config, client, monkeypatch, platform, state):
    cdp = FakeCDP()
    browser = Mock()
    browser.tab.return_value = cdp
    monkeypatch.setattr(auth, '_browser', lambda *a, **kw: browser)
    monkeypatch.setattr(auth.time, 'sleep', lambda _: None)
    response = client.post(PREFIX + f'/auth/{platform}/start')
    assert response.status_code == 200
    assert response.json()['state'] == state
    assert response.json()['qr_image_data_url'] == (QR if platform == 'weibo' else None)
    browser.open.assert_called_once_with(platform)
    if platform == 'weibo':
        assert next(p for m, p in cdp.calls if m == 'Page.captureScreenshot')['clip']['width'] == 180
    domain, name = ('.pixiv.net', 'PHPSESSID') if platform == 'pixiv' else ('.weibo.com', 'SUB')
    cdp.cookies = [{'name': name, 'value': 'private-live-session', 'domain': domain, 'path': '/', 'expires': -1},
                   {'name': 'secret', 'value': 'foreign-live-session', 'domain': '.evil.test', 'path': '/'}]
    response = client.get(PREFIX + f'/auth/{platform}/status')
    assert response.json()['logged_in'] and response.json()['state'] == 'logged_in'
    assert 'private-live-session' not in response.text
    assert 'foreign-live-session' not in (config.data_dir / 'auth' / (platform + '_cookies.txt')).read_text()
    assert client.post(PREFIX + f'/auth/{platform}/start').json()['logged_in']
    assert browser.open.call_count == 1
    assert not client.post(PREFIX + f'/auth/{platform}/start', json={'refresh': True}).json()['logged_in']
    browser.clear.assert_called_once_with(platform)
    assert browser.open.call_count == 2
    assert not client.post(PREFIX + f'/auth/{platform}/logout').json()['logged_in']
    assert browser.clear.call_count == 2


@pytest.mark.parametrize('cookies', [[], [{'name': 'SUB', 'value': '', 'domain': '.weibo.com'}],
    [{'name': 'SUB', 'value': 'private', 'domain': '.evil.test'}],
    [{'name': 'SUB', 'value': 'private', 'domain': '.weibo.com', 'expires': 1}]])
def test_poll_does_not_save_empty_expired_or_foreign_cookies(config, monkeypatch, cookies):
    auth._save_status(config, 'weibo', 'waiting_scan')
    cdp = FakeCDP(cookies)
    monkeypatch.setattr(auth, '_browser', lambda *a, **kw: SimpleNamespace(tab=lambda _: cdp))
    assert not auth.poll_status(config, 'weibo')['logged_in']
    assert not (config.data_dir / 'auth/weibo_cookies.txt').exists()


def test_cdp_rejects_daily_browser_before_reading_cookies(config, monkeypatch):
    browser = auth._Browser(config, 9336)
    monkeypatch.setattr(browser, '_json', lambda _: {'webSocketDebuggerUrl': 'ws://127.0.0.1:9336/devtools/browser/test'})
    cdp = FakeCDP()
    cdp.call = Mock(return_value={'arguments': ['--user-data-dir=/synthetic/daily-chrome']})
    monkeypatch.setattr(auth, '_CDP', lambda *a: cdp)
    with pytest.raises(RuntimeError, match='专用浏览器'):
        browser.verify()
    assert [c[0][0] for c in cdp.call.call_args_list] == ['Browser.getBrowserCommandLine']


def test_login_provider_can_replace_dedicated_tab(config, monkeypatch):
    browser = auth._Browser(config, 9336)
    browser.tabs['pixiv'] = 'old-tab'
    monkeypatch.setattr(browser, 'verify', lambda: {})
    monkeypatch.setattr(browser, '_json', lambda _: [{'id': 'new-tab', 'type': 'page', 'url': 'https://www.pixiv.net/',
                                                     'webSocketDebuggerUrl': 'ws://127.0.0.1:9336/new-tab'}])
    cdp = FakeCDP()
    monkeypatch.setattr(auth, '_CDP', lambda *a: cdp)
    assert browser.tab('pixiv') is cdp and browser.tabs['pixiv'] == 'new-tab'


def test_malformed_session_metadata_has_clean_status(config):
    atomic_json(config.data_dir / 'auth/sessions.json', {'pixiv': None, 'weibo': 'corrupt'})
    assert not auth.get_all_status(config)['pixiv']['logged_in']


@pytest.mark.parametrize('platform', ['pixiv', 'weibo'])
def test_live_user_label_is_read_without_returning_page_data(platform):
    cdp = FakeCDP()
    cdp.call = Mock(return_value={'result': {'value': 'Artist\x00'}})
    assert auth._user_label(cdp, platform) == 'Artist'
    assert 'localStorage' not in cdp.call.call_args.args[1]['expression']


def test_chrome_launch_uses_only_app_owned_profile(config, monkeypatch):
    verify = Mock(side_effect=[httpx.ConnectError('offline'), {}])
    monkeypatch.setattr(auth._Browser, 'verify', verify)
    monkeypatch.setattr(auth, 'CHROME', Path(sys.executable))
    launch = Mock()
    monkeypatch.setattr(auth.subprocess, 'Popen', launch)
    monkeypatch.setenv('REFERENCE_HUB_AUTH_CDP_PORT', '19336')
    auth._browser(config, launch=True)
    args = launch.call_args.args[0]
    assert '--user-data-dir=' + str(config.data_dir / 'chrome-profile') in args
    assert '--remote-debugging-address=127.0.0.1' in args and '--remote-debugging-port=19336' in args
    assert '--enable-automation' in args and '--no-startup-window' in args


def test_profile_symlink_cannot_point_at_another_browser(config, tmp_path):
    config.data_dir.mkdir(parents=True)
    daily = tmp_path / 'synthetic-daily-browser'
    daily.mkdir()
    (config.data_dir / 'chrome-profile').symlink_to(daily, target_is_directory=True)
    with pytest.raises(RuntimeError, match='目录无效'):
        auth._Browser(config, 9336)


def test_logout_still_removes_saved_credentials_when_browser_cleanup_fails(config, monkeypatch):
    jar_file(config, 'weibo')
    monkeypatch.setattr(auth, '_browser', Mock(side_effect=RuntimeError('port occupied')))
    with pytest.raises(RuntimeError):
        auth.logout(config, 'weibo')
    assert not (config.data_dir / 'auth/weibo_cookies.txt').exists()
    assert auth.get_all_status(config)['weibo']['state'] == 'logged_out'


@pytest.mark.parametrize('expired,scanned,state', [(True, False, 'qr_expired'), (False, True, 'scanned')])
def test_qr_expiry_and_phone_confirmation_states(config, monkeypatch, expired, scanned, state):
    auth._save_status(config, 'weibo', 'waiting_scan')
    cdp = FakeCDP()
    cdp.call = Mock(return_value={'result': {'value': {'expired': expired, 'scanned': scanned}}})
    monkeypatch.setattr(auth, '_browser', lambda *a, **kw: SimpleNamespace(tab=lambda _: cdp))
    assert auth.poll_status(config, 'weibo')['state'] == state


def test_chrome_cleanup_removes_only_platform_cookies_and_tabs(config, monkeypatch):
    browser = auth._Browser(config, 9336)
    monkeypatch.setattr(browser, 'verify', lambda: {'webSocketDebuggerUrl': 'ws://127.0.0.1:9336/browser'})
    monkeypatch.setattr(browser, '_json', lambda _: [
        {'id': 'temp', 'webSocketDebuggerUrl': 'ws://127.0.0.1:9336/temp', 'type': 'page', 'url': 'about:blank'},
        {'id': 'weibo', 'type': 'page', 'url': 'https://passport.weibo.com/'},
        {'id': 'pixiv', 'type': 'page', 'url': 'https://accounts.pixiv.net/'}])
    cdp = FakeCDP()
    def call(method, params=None):
        cdp.calls.append((method, params))
        if method == 'Target.createTarget':
            return {'targetId': 'temp'}
        if method == 'Network.getAllCookies':
            return {'cookies': [{'name': 'SUB', 'domain': '.weibo.com'}, {'name': 'SSO', 'domain': '.login.sina.com.cn'},
                                {'name': 'PHPSESSID', 'domain': '.pixiv.net'}]}
        return {}
    cdp.call = call
    monkeypatch.setattr(auth, '_CDP', lambda *a: cdp)
    browser.clear('weibo')
    deleted = [p['name'] for m, p in cdp.calls if m == 'Network.deleteCookies']
    closed = [p['targetId'] for m, p in cdp.calls if m == 'Target.closeTarget']
    assert deleted == ['SUB', 'SSO']
    assert set(closed) == {'temp', 'weibo'}


def test_pinterest_discovery_limits_dedup_and_verified_attribution(config):
    pins = [{'id': str(i), 'src': f'https://i.pinimg.com/originals/{i}.jpg', 'alt': f'Artwork {i}',
             'creator': {'name': 'Artist', 'verified_from_source': i == 2}} for i in range(1, 103)]
    pins.insert(0, {'id': '999', 'src': 'https://pinimg.com.evil.test/no.jpg'})
    search = Mock(return_value=pins)
    client = SimpleNamespace(search=search)
    known = {('https://www.pinterest.com/pin/1/', 'https://i.pinimg.com/originals/1.jpg')}
    result = discovery.discover_from_sources(config, platforms=['pinterest'], query='poster', limit=100,
                                            known_url_pairs=known, clients={'pinterest': client})
    assert len(result['entries']) == 100
    assert result['entries'][0]['title'] == 'Artwork 2'
    assert result['entries'][0]['author']['name'] == 'Artist'
    assert result['entries'][1]['author']['name'] == ''
    assert search.call_args.kwargs['bookmarksCount'] == 5
    for entry in result['entries']:
        validate(discovery_entry(entry), config.schemas['candidate'])
    result2 = discovery.discover_from_sources(config, platforms=['pinterest'], query='poster', limit=1,
             known_candidate_ids={discovery._candidate_fingerprint('pinterest', e['source_url'], e['image_url']) for e in result['entries']},
             clients={'pinterest': client})
    assert len(result2['entries']) == 1
    assert result2['entries'][0]['source_url'] == 'https://www.pinterest.com/pin/1/'


def discovery_entry(entry):
    from art_collector.collectors.browser_bridge import normalize_capture
    return normalize_capture(entry, 'run_synthetic')


def test_pinterest_optional_cookie_file_is_scoped(config):
    jar_file(config, 'pinterest', extra='.evil.test\tTRUE\t/\tFALSE\t0\tsecret\tforeign-secret\n')
    client = SimpleNamespace(search=Mock(return_value=[]), with_cookies=Mock())
    discovery.discover_from_sources(config, platforms=['pinterest'], query='poster', clients={'pinterest': client})
    cookies = client.with_cookies.call_args.args[0]
    assert len(cookies) == 1 and cookies[0]['domain'] == '.pinterest.com'


@pytest.mark.parametrize('platform', ['pixiv', 'weibo'])
@pytest.mark.parametrize('expired', [True, False])
def test_missing_or_expired_discovery_session_requires_auth(config, platform, expired):
    if expired:
        jar_file(config, platform, expiry=1)
    result = discovery.discover_from_sources(config, platforms=[platform], query='illustration')
    status = result['platform_statuses'][0]
    assert status['status'] == 'skipped' and status['auth_required'] is True and '登录' in status['note']


@pytest.mark.parametrize('platform', ['artstation', 'pixiv'])
@pytest.mark.parametrize('limit', [80, 100])
def test_artstation_and_pixiv_paginate_to_higher_count(config, platform, limit):
    if platform == 'pixiv':
        jar_file(config, platform)
    pages, requests = [], []
    def respond(request):
        requests.append(request)
        if 'search' in request.url.path:
            page = int(request.url.params.get('page') or request.url.params.get('p'))
            pages.append(page)
            values = range((page - 1) * 50 + 1, page * 50 + 1)
            if platform == 'artstation':
                return httpx.Response(200, json={'data': [{'hash_id': str(i), 'cover_url': f'https://cdn.artstation.com/{i}.jpg'} for i in values]})
            assert 'fixture-session-pixiv' in request.headers['cookie']
            return httpx.Response(200, json={'body': {'illustManga': {'data': [{'id': str(i), 'title': 'Artwork', 'userId': '77', 'userName': 'Artist'} for i in values]}}})
        if platform == 'artstation':
            return httpx.Response(200, json={})
        identifier = request.url.path.split('/')[-2]
        return httpx.Response(200, json={'body': [{'urls': {'original': f'https://i.pximg.net/{identifier}.png'}}]})
    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        result = discovery.discover_from_sources(config, platforms=[platform], query='illustration', limit=limit, clients={platform: http})
    assert len(result['entries']) == limit and pages == [1, 2]
    assert len(set(e['image_url'] for e in result['entries'])) == limit


def weibo_payload(start=1, count=10):
    return {'ok': 1, 'data': {'cards': [{'card_group': [{'mblog': {'id': str(i), 'bid': f'Ab{i}',
            'text': '<b>Illustration</b>', 'user': {'id': '77', 'screen_name': 'Artist'},
            'pics': [{'large': {'url': f'https://wx1.sinaimg.cn/large/{i}.jpg'}},
                     {'large': {'url': 'https://evil.test/private.jpg'}}]}} for i in range(start, start + count)]}]}}


@pytest.mark.parametrize('query,expected', [('插画', '100103type=1&q=插画'),
                                          ('https://weibo.com/u/77', '10760377')])
def test_persisted_weibo_search_paginates_and_scopes_cookies(config, query, expected):
    jar_file(config, 'weibo', extra='.evil.test\tTRUE\t/\tFALSE\t0\tprivate\tforeign-secret\n')
    requests = []
    def respond(request):
        requests.append(request)
        assert request.url.params['containerid'] == expected
        assert request.headers['referer'] == 'https://weibo.com/'
        assert 'fixture-session-weibo' in request.headers['cookie']
        assert 'foreign-secret' not in request.headers['cookie']
        return httpx.Response(200, json=weibo_payload((int(request.url.params['page']) - 1) * 10 + 1))
    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        result = discovery.discover_from_sources(config, platforms=['weibo'], query=query, limit=80, clients={'weibo': http})
    assert len(result['entries']) == 80 and len(requests) == 8
    assert result['entries'][0]['author']['name'] == 'Artist'
    assert 'fixture-session' not in json.dumps(result)


@pytest.mark.parametrize('author', [True, False])
def test_weibo_com_only_session_uses_official_web_endpoints(config, author):
    path = jar_file(config, 'weibo')
    path.write_text(path.read_text().replace('.weibo.cn', '.weibo.com'))
    requests = []
    def respond(request):
        requests.append(request)
        assert request.headers['cookie'] == 'SUB=fixture-session-weibo'
        if author:
            assert request.url.path == '/ajax/statuses/mymblog'
            assert request.url.params['uid'] == '77'
            return httpx.Response(200, json={'ok': 1, 'data': {'list': [{'id': '123', 'user': {'id': '77', 'screen_name': 'Artist'},
                'pic_infos': {'abc': {'largest': {'url': 'https://wx1.sinaimg.cn/large/abc.jpg'}}}}]}})
        assert request.url.host == 's.weibo.com'
        return httpx.Response(200, text='''<div class="card-wrap" mid="123"><a class="name" href="//weibo.com/u/77" nick-name="Artist">Artist</a>
            <p class="txt">Editorial illustration</p><img src="//wx1.sinaimg.cn/orj360/abc.jpg"></div>''')
    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        result = discovery.discover_from_sources(config, platforms=['weibo'], query='https://weibo.com/u/77' if author else '插画',
                                                limit=1, clients={'weibo': http})
    assert len(requests) == 1 and len(result['entries']) == 1
    assert result['entries'][0]['image_url'] == 'https://wx1.sinaimg.cn/large/abc.jpg'
    assert result['entries'][0]['author']['name'] == 'Artist'


@pytest.mark.parametrize('platform', ['pixiv', 'weibo'])
def test_rejected_session_has_safe_auth_prompt(config, platform):
    jar_file(config, platform)
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(403, text='token=hidden-secret'))) as http:
        result = discovery.discover_from_sources(config, platforms=[platform], query='art', clients={platform: http})
    assert result['platform_statuses'][0]['auth_required']
    assert 'hidden-secret' not in json.dumps(result)


@pytest.mark.parametrize('author', [False, True])
def test_workbench_weibo_uses_saved_session_only_when_present(config, monkeypatch, author):
    jar_file(config, 'weibo')
    original = httpx.Client
    def respond(request):
        assert 'fixture-session-weibo' in request.headers['cookie']
        return httpx.Response(200, json=weibo_payload(count=1))
    monkeypatch.setattr(httpx, 'Client', lambda **kw: original(transport=httpx.MockTransport(respond), **kw))
    items = collectors.search_source('weibo', ['插画'], 1,
                                     {'source_urls': ['https://weibo.com/u/77']} if author else {})
    assert len(items) == 1 and items[0].author == 'Artist'
    assert items[0].image_url == 'https://wx1.sinaimg.cn/large/1.jpg'


@pytest.mark.parametrize('explicit', ['', '/synthetic/explicit-export.txt'])
def test_main_search_loads_saved_pixiv_unless_explicit(config, monkeypatch, tmp_path, explicit):
    saved = jar_file(config, 'pixiv')
    monkeypatch.setattr(hub, 'DATA', tmp_path / 'jobs')
    seen = []
    monkeypatch.setattr(collectors, 'search_source', lambda source, words, limit, settings: seen.append(settings.copy()) or [])
    body = hub.NewJob(brief='插画', sources=['pixiv'], ai_mode='none', eagle_import=False, pixiv_cookies=explicit)
    job = hub.execute_job(hub.make_job(body)['id'], body)
    assert seen and seen[0]['pixiv_cookies'] == (explicit or str(saved))
    assert 'fixture-session' not in json.dumps(job) and str(saved) not in json.dumps(job)


class MemoryEagle(EagleClient):
    """Real verification algorithm, fake Eagle transport and inventory."""
    def __init__(self, online=True):
        super().__init__(verify_timeout=.1)
        self.online, self.items, self.writes = online, [], []

    def healthcheck(self):
        return {'online': self.online}

    def list_folders(self):
        return [{'id': 'parent', 'name': 'Parent', 'children': [{'id': 'custom', 'name': '我的参考'}]}]

    def counts(self):
        return {'custom': len(self.items), 'mapped-default': 0}

    def list_items(self, folder_ids=None):
        return [i for i in self.items if not folder_ids or set(i['folders']) & set(folder_ids)]

    def add_from_paths(self, values):
        self.writes.extend(values)
        for i, value in enumerate(values):
            self.items.append(dict(value, id=str(i), folders=[value['folderId']], url=value['website']))


@pytest.mark.parametrize('online,dry_run', [(True, False), (False, False), (True, True)])
def test_custom_folder_survives_scoring_mapping_queue_restart_and_verification(config, monkeypatch, online, dry_run):
    eagle = MemoryEagle(online)
    application = Application(config, eagle=eagle)
    image = io.BytesIO()
    Image.new('RGB', (1000, 900), 'blue').save(image, 'PNG')
    entry = {'platform': 'pinterest', 'source_url': 'https://www.pinterest.com/pin/123/',
             'image_url': 'https://i.pinimg.com/originals/123.png', 'title': 'Artwork', 'is_original_res': True}
    monkeypatch.setattr('art_collector.service.discover_from_sources', lambda *a, **kw: {
        'entries': [entry], 'meta_by_id': {}, 'platform_statuses': [], 'inbox_consumed': False})
    monkeypatch.setattr('art_collector.service.auto_screen_candidate', lambda c, *a, **kw: {
        'candidate_id': c['candidate_id'], 'dimensions': dict.fromkeys(DIMENSIONS, 4),
        'inspected_full_res': True, 'reviewer': 'synthetic-human', 'mode': 'human', 'folder_code': '01'})
    atomic_json(config.data_dir / 'eagle_mapping.json', {'folders': {'00': 'mapped-default', '01': 'mapped-other'}})
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=image.getvalue()))) as http:
        result = application.auto_run(platforms=['pinterest'], limit=80, target_folder_id=' custom ',
                                      dry_run=dry_run, downloader_client=http)
    assert result['target_folder_id'] == 'custom'
    assert result['target_folder_name'] == ('我的参考' if online else 'custom')
    candidate = application.storage.candidates(result['run_id'])[0]
    assert candidate['target_folder']['folder_code'] == '00'
    assert candidate['target_folder']['folder_id'] == 'custom'
    card = json.loads(application.storage.db.execute('SELECT payload FROM scorecards').fetchone()[0])
    assert card['classification']['primary_folder_id'] == 'custom'
    if not dry_run:
        assert application.queue.entries()[0]['folder_id'] == 'custom'
        if online:
            assert eagle.writes[0]['folderId'] == 'custom'
            assert result['import_verification']['actual_delta_by_folder'] == {'custom': 1}
            assert not result['import_verification']['count_mismatch_detected']
        else:
            assert not eagle.writes and result['totals']['queued_pending'] == 1
    else:
        assert not eagle.writes and not application.queue.entries()
    run = result['run_id']
    application.close()
    # Re-open storage and import_run: the per-run custom destination must still win over mapping.
    eagle.online = True
    application = Application(Config(root=config.root, data_dir=config.data_dir), eagle=eagle)
    try:
        application.import_run(run)
        assert len(eagle.writes) == 1 and eagle.writes[0]['folderId'] == 'custom'
        assert application.storage.candidates(run)[0]['state'] == 'verified'
    finally:
        application.close()
        eagle.client.close()


def test_unknown_custom_folder_is_rejected_before_discovery(config, monkeypatch):
    eagle = MemoryEagle()
    application = Application(config, eagle=eagle)
    discover = Mock()
    monkeypatch.setattr('art_collector.service.discover_from_sources', discover)
    try:
        with pytest.raises(ValueError):
            application.auto_run(target_folder_id='missing')
        discover.assert_not_called()
        assert not application.queue.entries() and not eagle.writes
    finally:
        application.close()
        eagle.client.close()


def test_unknown_folder_api_is_safe_400(client, monkeypatch):
    def invalid(*a, **kw):
        raise ValueError('unknown folder secret=fixture-secret')
    monkeypatch.setattr(Application, 'auto_run', invalid)
    response = client.post(PREFIX + '/auto-run', json={'target_folder_id': 'missing'})
    assert response.status_code == 400 and 'fixture-secret' not in response.text
