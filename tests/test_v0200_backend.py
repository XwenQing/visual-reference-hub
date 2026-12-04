"""v0.20 backend contracts; synthetic state only, no network or native installs."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tarfile
import threading
from types import SimpleNamespace
from unittest.mock import Mock
import zipfile

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from art_collector import platform_auth, xhs_service as xhs
import art_collector_routes as routes
from reference_mcp import BridgeError, ReferenceHubClient, create_server

ROOT = Path(__file__).resolve().parents[1]
OFFLINE = {'online': False, 'logged_in': False, 'state': 'offline', 'detail': '未启动'}


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setattr(platform_auth, '_xiaohongshu_status', lambda: dict(OFFLINE))
    monkeypatch.setattr(xhs, '_target', lambda: ('darwin', 'arm64'))
    monkeypatch.setattr(xhs.socket, 'getaddrinfo', lambda *a, **k: [(2, 1, 6, '', ('8.8.8.8', 443))])
    monkeypatch.setattr(xhs.sys, 'platform', 'darwin')
    monkeypatch.setenv('REFERENCE_HUB_XHS_URL', 'http://127.0.0.1:18060')
    return SimpleNamespace(data_dir=tmp_path)


@pytest.fixture
def web(config, monkeypatch):
    @contextmanager
    def application():
        yield SimpleNamespace(config=config)
    monkeypatch.setattr(routes, '_application', application)
    app = FastAPI(version='0.19.2')
    app.include_router(routes.router)
    with TestClient(app) as client:
        yield client


def test_capabilities_schema_and_honest_metadata(web):
    response = web.get('/api/art-collector/capabilities')
    assert response.status_code == 200
    body = response.json()
    assert body['version'] == '0.19.2'
    assert body['repo_url'] == platform_auth.REPO_URL
    assert set(body['platforms']) == set(platform_auth.PLATFORM_KEYS)
    assert body['platforms'] == platform_auth.PLATFORM_CAPABILITIES
    fields = {'platform', 'label', 'access_mode', 'requires_login', 'requires_local_service',
              'default_selected', 'honest_session_note', 'summary'}
    for name, row in body['platforms'].items():
        assert set(row) == fields and row['platform'] == name
        assert row['default_selected'] is True
        assert row['requires_login'] is (name in {'pixiv', 'weibo', 'xiaohongshu'})
        assert row['requires_local_service'] is (name == 'xiaohongshu')
    for tool in ('get_setup_verify', 'get_platform_status', 'manage_xhs_service',
                 'start_platform_login', 'poll_platform_login', 'run_download_preflight'):
        assert tool in body['codex_auto_login_prompt']
    text = json.dumps(body, ensure_ascii=False) + (ROOT / 'art_collector/platform_auth.py').read_text()
    for overpromise in ('一次确认即可长期保持登录', '一次登录后续免再扫', '永久保持免再登', '自动长期保存会话'):
        assert overpromise not in text
    assert '/scripts/bootstrap.ps1' in body['fast_install_commands']['windows_bootstrap']
    assert '/scripts/bootstrap.sh' in body['fast_install_commands']['macos_bootstrap']


def test_service_status_and_route_public_shape(config, web, monkeypatch):
    body = web.get('/api/art-collector/xhs/service').json()
    assert set(body) == {'installed', 'binary_path', 'running', 'online', 'logged_in', 'autostart_enabled',
        'install_state', 'progress_pct', 'bytes_downloaded', 'bytes_total', 'stage_detail', 'error', 'checked_at'}
    assert body['installed'] is False and body['install_state'] == 'idle'
    root = xhs._root(config)
    (root / 'xiaohongshu-mcp').write_bytes(b'binary')
    monkeypatch.setattr(platform_auth, '_xiaohongshu_status', lambda: {'online': True, 'logged_in': True})
    result = xhs.get_status(config)
    assert result['installed'] and result['online'] and result['logged_in']
    assert not result['running'] and not result['autostart_enabled']
    assert result['install_state'] == 'ready'
    monkeypatch.setattr(xhs, 'start_install', lambda config: {**body, 'install_state': 'downloading', 'secret': 'hidden'})
    response = web.post('/api/art-collector/xhs/service/install')
    assert response.status_code == 202 and 'secret' not in response.json()
    for action in ('start', 'stop'):
        monkeypatch.setattr(xhs, action + '_service', lambda config: body)
        assert web.post('/api/art-collector/xhs/service/' + action).status_code == 200


def make_zip(entries=None):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        for name, content in (entries or [('xiaohongshu-mcp-darwin-arm64', b'binary')]):
            archive.writestr(name, content)
    return buffer.getvalue()


def test_async_install_single_flight_and_progress(config):
    entered, release = threading.Event(), threading.Event()
    data = make_zip([('bin/xiaohongshu-mcp-darwin-arm64', b'b' * 200000)])
    seen = []
    class Stream(httpx.SyncByteStream):
        def __iter__(self):
            yield data[:65536]
            entered.set()
            assert release.wait(5)
            yield data[65536:]
    asset_url = 'https://github.com/xpzouying/xiaohongshu-mcp/releases/download/v1/xiaohongshu-mcp-darwin-arm64.zip'
    def response(request):
        seen.append(str(request.url))
        if str(request.url) == xhs.RELEASE_API:
            return httpx.Response(200, json={'assets': [{'name': asset_url.rsplit('/',1)[1],
                'browser_download_url': asset_url, 'digest': 'sha256:' + hashlib.sha256(data).hexdigest()}]})
        return httpx.Response(200, headers={'content-length': str(len(data))}, stream=Stream())
    with httpx.Client(transport=httpx.MockTransport(response)) as http:
        xhs.start_install(config, mirrors=[], http_client=http)
        assert entered.wait(5)
        pending = xhs.get_status(config)
        assert pending['install_state'] == 'downloading'
        assert pending['bytes_downloaded'] == 65536 and pending['bytes_total'] == len(data)
        assert 0 < pending['progress_pct'] < 100
        xhs.start_install(config, mirrors=[], http_client=http)
        assert len(seen) == 2
        release.set()
        xhs._THREADS[str(xhs._root(config))].join(5)
    done = xhs.get_status(config)
    assert done['installed'] and done['install_state'] == 'ready' and done['progress_pct'] == 100
    assert Path(done['binary_path']).read_bytes() == b'b' * 200000
    assert Path(done['binary_path']).stat().st_mode & 0o100


def test_install_mirror_fallback_and_digest_failure(config):
    data = make_zip()
    asset = 'https://github.com/xpzouying/xiaohongshu-mcp/releases/download/v1/xiaohongshu-mcp-darwin-arm64.zip'
    calls = []
    def response(request):
        url = str(request.url)
        calls.append(url)
        if url == xhs.RELEASE_API:
            return httpx.Response(200, json={'assets': [{'name': asset.rsplit('/', 1)[1],
                'browser_download_url': asset, 'digest': 'sha256:' + '0' * 64}]})
        if url == asset:
            return httpx.Response(503)
        return httpx.Response(200, content=data)
    with httpx.Client(transport=httpx.MockTransport(response)) as http:
        xhs.start_install(config, mirrors=['https://mirror.example/'], http_client=http)
        xhs._THREADS[str(xhs._root(config))].join(5)
    assert 'https://mirror.example/' + asset in calls
    status = xhs.get_status(config)
    assert status['install_state'] == 'failed' and not status['installed']
    assert 'https://' not in status['error']


@pytest.mark.parametrize('name', ['../escaped', '/absolute', 'C:/escape', 'a/../../escape', r'a\..\escape'])
@pytest.mark.parametrize('kind', ['zip', 'tar'])
def test_archive_traversal_rejected_before_writes(tmp_path, name, kind):
    archive_path = tmp_path / 'archive'
    if kind == 'zip':
        archive_path.write_bytes(make_zip([('safe', b'first'), (name, b'bad')]))
    else:
        with tarfile.open(archive_path, 'w:gz') as archive:
            for entry_name in ('safe', name):
                entry = tarfile.TarInfo(entry_name)
                entry.size = 1
                archive.addfile(entry, io.BytesIO(b'x'))
    target = tmp_path / 'extract'
    target.mkdir()
    with pytest.raises(ValueError):
        xhs._extract_archive(archive_path, target)
    assert not list(target.iterdir()) and not (tmp_path / 'escaped').exists()


@pytest.mark.parametrize('kind', ['zip', 'tar'])
def test_archive_links_and_size_cap(tmp_path, monkeypatch, kind):
    archive_path = tmp_path / 'archive'
    if kind == 'zip':
        with zipfile.ZipFile(archive_path, 'w') as archive:
            entry = zipfile.ZipInfo('link')
            entry.external_attr = 0o120777 << 16
            archive.writestr(entry, '../outside')
    else:
        with tarfile.open(archive_path, 'w') as archive:
            entry = tarfile.TarInfo('link')
            entry.type = tarfile.SYMTYPE
            entry.linkname = '../outside'
            archive.addfile(entry)
    with pytest.raises(ValueError):
        xhs._extract_archive(archive_path, tmp_path / 'out')
    archive_path.write_bytes(make_zip([('binary', b'abc')]))
    monkeypatch.setattr(xhs, 'MAX_EXTRACT_BYTES', 2)
    with pytest.raises(ValueError, match='大小'):
        xhs._extract_archive(archive_path, tmp_path / 'out')


def test_service_lifecycle_only_owns_its_popen(config, monkeypatch):
    root = xhs._root(config)
    binary = root / 'xiaohongshu-mcp'
    binary.write_bytes(b'binary')
    process = Mock(pid=12345)
    process.poll.return_value = None
    def terminate():
        process.poll.return_value = 0
    process.terminate.side_effect = terminate
    spawn = Mock(return_value=process)
    monkeypatch.setattr(xhs.subprocess, 'Popen', spawn)
    monkeypatch.setattr(xhs, '_monitor', lambda *args: None)
    result = xhs.start_service(config)
    assert result['running'] and (root / 'xhs.pid').read_text() == '12345'
    args, options = spawn.call_args
    assert args[0] == [str(binary), '-port', '127.0.0.1:18060']
    assert options['start_new_session'] is True and options['cwd'] == root
    assert options['env']['HOME'] == str(root)
    xhs.start_service(config)
    spawn.assert_called_once()
    result = xhs.stop_service(config)
    assert not result['running'] and not (root / 'xhs.pid').exists()
    process.terminate.assert_called_once()
    # A stale/recycled PID is never a license to kill an unrelated process.
    (root / 'xhs.pid').write_text('42')
    xhs.stop_service(config)
    process.terminate.assert_called_once()


def test_windows_service_hidden_console(config, monkeypatch):
    monkeypatch.setattr(xhs.sys, 'platform', 'win32')
    root = xhs._root(config)
    (root / 'xiaohongshu-mcp.exe').write_bytes(b'binary')
    process = Mock(pid=12345)
    process.poll.return_value = None
    monkeypatch.setattr(xhs, '_monitor', lambda *args: None)
    spawn = Mock(return_value=process)
    monkeypatch.setattr(xhs.subprocess, 'Popen', spawn)
    xhs.start_service(config)
    assert spawn.call_args.kwargs['creationflags'] == 0x08000000
    assert 'start_new_session' not in spawn.call_args.kwargs
    xhs.stop_service(config)


def test_external_service_is_never_adopted(config, monkeypatch):
    root = xhs._root(config)
    (root / 'xiaohongshu-mcp').touch()
    monkeypatch.setattr(platform_auth, '_xiaohongshu_status', lambda: {'online': True, 'logged_in': False})
    monkeypatch.setattr(xhs.subprocess, 'Popen', lambda *a, **k: pytest.fail('must not start over external service'))
    assert not xhs.start_service(config)['running']
    assert xhs.stop_service(config)['online']


def test_startup_log_progress_is_safe(config, monkeypatch):
    root = xhs._root(config)
    (root / 'xhs.log').write_text('browser download 42% token=never-show-this\n')
    process = Mock()
    process.poll.side_effect = [None, 0, 0]
    monkeypatch.setattr(xhs.time, 'sleep', lambda _: None)
    xhs._monitor(root, process, 0)
    detail = xhs.get_status(config)['stage_detail']
    assert '42%' in detail and '181 MB' in detail and 'never-show' not in detail


TOOL_CASES = [
    ('get_setup_verify', {}, 'GET', '/setup/verify'),
    ('get_platform_status', {'refresh': True}, 'GET', '/platforms/status'),
    ('run_download_preflight', {'platforms': ['pixiv']}, 'POST', '/download/preflight'),
    ('start_platform_login', {'platform': 'pixiv', 'refresh': True}, 'POST', '/auth/pixiv/start'),
    ('poll_platform_login', {'platform': 'weibo'}, 'GET', '/auth/weibo/status'),
    ('get_xhs_service_status', {}, 'GET', '/xhs/service'),
    ('manage_xhs_service', {'action': 'install'}, 'POST', '/xhs/service/install'),
]


@pytest.mark.parametrize('name,arguments,method,path', TOOL_CASES)
def test_all_seven_mcp_tools_forward_fixed_routes_and_drop_secrets(name, arguments, method, path):
    calls = []
    def response(request):
        calls.append(request)
        assert request.method == method and request.url.path == '/api/art-collector' + path
        if name == 'get_platform_status':
            assert request.url.params['refresh'] == 'true'
        if name == 'run_download_preflight':
            assert json.loads(request.content) == {'platforms': ['pixiv']}
        if name == 'start_platform_login':
            assert json.loads(request.content) == {'refresh': True}
        return httpx.Response(200, json={'secret': 'private-value', 'cookie': 'private-value', 'token': 'private-value',
            'binary_path': '/private-value', 'detail': 'private-value', 'stage_detail': 'private-value',
            'state': 'private-value', 'install_state': 'starting', 'installed': True, 'bytes_downloaded': 42,
            'platforms': {'pixiv': {'state': 'logged_in', 'logged_in': True, 'detail': 'private-value', 'cookie': 'private-value'}},
            'stages': [{'id': 'app', 'state': 'ok', 'detail': 'private-value', 'secret': 'private-value'}],
            'hosts': [{'host': 'private-value', 'platform': 'pixiv', 'verdict': 'private-value', 'secret': 'private-value'}]})
    hub = ReferenceHubClient(transport=httpx.MockTransport(response))
    result = asyncio.run(create_server(hub).call_tool(name, arguments))[1]
    assert len(calls) == 1
    assert 'private-value' not in json.dumps(result)
    if name == 'get_xhs_service_status':
        assert result['bytes_downloaded'] == 42


@pytest.mark.parametrize('name,arguments', [
    ('start_platform_login', {'platform': '../pixiv'}), ('poll_platform_login', {'platform': 'xiaohongshu'}),
    ('manage_xhs_service', {'action': '../stop'}), ('manage_xhs_service', {'action': 'restart'}),
    ('run_download_preflight', {'platforms': ['unknown']}), ('run_download_preflight', {'platforms': []}),
    ('run_download_preflight', {'platforms': ['pixiv'] * 7}),
    ('get_platform_status', {'refresh': 'yes'}), ('start_platform_login', {'platform': 'pixiv', 'refresh': 1}),
])
def test_mcp_rejects_invalid_input_before_http(name, arguments):
    hub = ReferenceHubClient(transport=httpx.MockTransport(lambda req: pytest.fail('must not request HTTP')))
    with pytest.raises(Exception):
        asyncio.run(create_server(hub).call_tool(name, arguments))
    with pytest.raises(BridgeError):
        asyncio.run(getattr(hub, name)(**arguments))


def test_mcp_preflight_defaults_to_all_platforms():
    def response(request):
        assert json.loads(request.content)['platforms'] == list(platform_auth.PLATFORM_KEYS)
        return httpx.Response(200, json={})
    asyncio.run(ReferenceHubClient(transport=httpx.MockTransport(response)).run_download_preflight())


def test_bootstrap_contracts_and_documentation():
    ps = (ROOT / 'scripts/bootstrap.ps1').read_text(encoding='utf-8-sig')
    sh = (ROOT / 'scripts/bootstrap.sh').read_text()
    assert 'Get-FileHash' in ps and '-Algorithm SHA256' in ps and "-ArgumentList '/S'" in ps
    assert ps.index('if ($deskActual -ne $deskExpected)') < ps.index('Start-Process -FilePath $deskInstaller')
    assert 'shasum -a 256' in sh and 'hdiutil attach' in sh and 'ditto' in sh
    assert sh.index('== "$desk_actual"') < sh.index('hdiutil attach')
    assert '--progress-bar' in sh and "$ProgressPreference = 'Continue'" in ps
    for text in (ps, sh):
        assert 'REFERENCE_HUB_MIRRORS' in text and 'https://ghfast.top/' in text
        assert 'SHA256SUMS.txt' in text and 'releases/latest' in text
        assert 'mcp add visual-reference-hub' in text
        assert 'http://127.0.0.1:8766/' in text
        assert 'gh api' not in text and '/user/starred' not in text and 'Invoke-Expression' not in text
    for relative in ('README.md', 'docs/USER_GUIDE_CODEX.md'):
        text = (ROOT / relative).read_text()
        assert text.index('独立离线安装包') < text.index('开发者源码')
        assert '永久保持免再登' not in text and '微博、ShotDeck、新片场暂未接入' not in text
        assert '如果对你有帮助，欢迎前往 GitHub 点 Star 收藏支持本项目' in text
    assert (ROOT / '极速一键安装_macOS.command').stat().st_mode & 0o100
    assert "STAGE_DIRS = ('art_collector', 'art_collector_bundle')" in (ROOT / 'scripts/build_desktop.py').read_text()


def test_snapshot_placeholder_uses_canonical_registry(config, monkeypatch):
    # A cold background check must not claim Pixiv/Weibo are anonymous.
    monkeypatch.setattr(platform_auth.threading.Thread, 'start', lambda self: None)
    monkeypatch.setattr(platform_auth, '_snapshot_cache', {})
    monkeypatch.setattr(platform_auth, '_snapshot_inflight', set())
    monkeypatch.setattr(platform_auth.httpx.Client, '__module__', 'httpx')
    rows = platform_auth.platform_status_snapshot(config)['platforms']
    for platform, row in rows.items():
        assert row['access_mode'] == platform_auth.PLATFORM_CAPABILITIES[platform]['access_mode']


def test_mcp_preserves_preflight_outcomes_without_raw_diagnostics():
    def response(request):
        return httpx.Response(200, json={'network_mode': 'fake_ip_tun', 'summary': {'ok': False},
            'hosts': [{'platform': 'pixiv', 'host': 'i.pximg.net', 'resolved_class': 'fake_ip',
                       'verdict': 'blocked_fake_ip', 'technical_detail': 'secret-value'}]})
    result = asyncio.run(ReferenceHubClient(transport=httpx.MockTransport(response)).run_download_preflight())
    assert result['network_mode'] == 'fake_ip_tun' and not result['summary']['ok']
    assert result['hosts'][0]['verdict'] == 'blocked_fake_ip'
    assert 'secret-value' not in json.dumps(result)


def test_macos_bootstrap_checksum_mismatch_never_installs(tmp_path):
    import os
    import sys
    if sys.platform != 'darwin':
        pytest.skip('macOS bootstrap uses native plutil')
    commands = tmp_path / 'commands'
    commands.mkdir()
    marker = tmp_path / 'installation-was-run'
    for name, script in {
        'uname': 'if [ "$1" = -s ]; then echo Darwin; else echo x86_64; fi',
        'curl': '''desk_out=''
while [ "$#" -gt 0 ]; do
 case "$1" in -o) shift; desk_out=$1 ;; esac
 desk_url=$1
 shift
done
case "$desk_out" in
 /dev/null) printf '0.1' ;;
 *release.json.part) printf '{"tag_name":"v0.19.2"}' > "$desk_out" ;;
 *SHA256SUMS.txt.part) printf '%064d  ReferenceDesk-0.19.2-macos-x64.dmg\\n' 0 > "$desk_out" ;;
 *.dmg.part) printf 'untrusted installer' > "$desk_out" ;;
 *) exit 2 ;;
esac''',
        'hdiutil': 'touch "$DESK_TEST_MARKER"; exit 1',
        'ditto': 'touch "$DESK_TEST_MARKER"; exit 1',
    }.items():
        path = commands / name
        path.write_text('#!/bin/sh\n' + script + '\n')
        path.chmod(0o700)
    environment = dict(os.environ, PATH=str(commands) + os.pathsep + os.defpath,
        REFERENCE_HUB_MIRRORS='direct', DESK_TEST_MARKER=str(marker))
    result = subprocess.run(['/bin/bash', str(ROOT / 'scripts/bootstrap.sh')],
        env=environment, capture_output=True, text=True, timeout=10)
    assert result.returncode != 0 and 'SHA-256 校验失败' in result.stderr
    assert not marker.exists()


@pytest.mark.parametrize('location', [
    'http://127.0.0.1:8080/evil', 'http://169.254.169.254/latest',
    'https://127.0.0.1/evil', 'https://169.254.169.254/latest',
    'https://10.0.0.1/evil', 'https://[::1]/evil', 'https://private.example/evil',
])
@pytest.mark.parametrize('source', ['release', 'asset'])
def test_xhs_release_and_asset_redirects_reject_ssrf(config, monkeypatch, location, source):
    calls = []
    monkeypatch.setattr(xhs.socket, 'getaddrinfo', lambda host, *a, **k: [
        (2, 1, 6, '', ('192.168.1.1' if host == 'private.example' else '8.8.8.8', 443))])
    asset = 'https://github.com/xpzouying/xiaohongshu-mcp/releases/download/v1/xiaohongshu-mcp-darwin-arm64.zip'
    def response(request):
        calls.append(str(request.url))
        assert str(request.url) not in {location, 'https://private.example/evil'}
        if str(request.url) == xhs.RELEASE_API and source == 'asset':
            return httpx.Response(200, json={'assets': [{'name': asset.rsplit('/', 1)[1], 'browser_download_url': asset}]})
        return httpx.Response(302, headers={'location': location})
    # Even injected clients with automatic redirects enabled must not follow them.
    with httpx.Client(transport=httpx.MockTransport(response), follow_redirects=True) as http:
        xhs.start_install(config, mirrors=[], http_client=http)
        xhs._THREADS[str(xhs._root(config))].join(5)
    status = xhs.get_status(config)
    assert status['install_state'] == 'failed' and not status['installed']
    assert calls == ([xhs.RELEASE_API] if source == 'release' else [xhs.RELEASE_API, asset])


def test_xhs_redirects_allow_public_relative_hops_and_enforce_limit(config):
    calls = []
    def response(request):
        calls.append(str(request.url))
        return httpx.Response(302, headers={'location': '/next'})
    with httpx.Client(transport=httpx.MockTransport(response), follow_redirects=True) as http:
        with pytest.raises(ValueError, match='五次'):
            with xhs._download_stream(http, 'https://github.com/start'):
                pytest.fail('redirect loop must not yield a response')
    assert len(calls) == 6 and calls[1] == 'https://github.com/next'


@pytest.mark.parametrize('url', ['https://127.0.0.1/evil', 'https://169.254.169.254/latest', 'http://github.com/file'])
def test_xhs_validates_initial_download_url_before_connection(config, url):
    with httpx.Client(transport=httpx.MockTransport(lambda r: pytest.fail('unsafe initial URL connected'))) as http:
        with pytest.raises(ValueError):
            with xhs._download_stream(http, url):
                pytest.fail('unsafe initial URL accepted')


@pytest.mark.parametrize('state', ['downloading', 'installing'])
def test_xhs_progress_poll_never_calls_live_probe(config, monkeypatch, state):
    xhs._update(xhs._root(config), install_state=state, bytes_downloaded=42, progress_pct=12)
    monkeypatch.setattr(platform_auth, '_xiaohongshu_status', lambda: pytest.fail('progress polling must not probe HTTP'))
    result = xhs.get_status(config)
    assert result['install_state'] == state and result['bytes_downloaded'] == 42 and result['progress_pct'] == 12


@pytest.mark.parametrize('verdict', ['timeout', 'http_error'])
def test_mcp_diagnostic_enums_preserve_backend_values(verdict):
    def response(request):
        if request.url.path.endswith('/download/preflight'):
            return httpx.Response(200, json={'network_mode': 'fake_ip_tun', 'summary': {'ok': False},
                'hosts': [{'platform': 'pixiv', 'host': 'i.pximg.net', 'resolved_class': 'unresolvable', 'verdict': verdict}]})
        if request.url.path.endswith('/platforms/status'):
            return httpx.Response(200, json={'platforms': {'pixiv': {'state': 'checking'}, 'xiaohongshu': {'state': 'not_installed'}}})
        return httpx.Response(200, json={'overall': 'partial', 'stages': [{'id': 'daily_task', 'state': 'skipped'}]})
    hub = ReferenceHubClient(transport=httpx.MockTransport(response))
    preflight = asyncio.run(hub.run_download_preflight())
    assert preflight['network_mode'] == 'fake_ip_tun' and preflight['hosts'][0]['verdict'] == verdict
    status = asyncio.run(hub.get_platform_status())
    assert status['platforms']['pixiv']['state'] == 'checking'
    assert status['platforms']['xiaohongshu']['state'] == 'not_installed'
    setup = asyncio.run(hub.get_setup_verify())
    assert setup['stages'][0]['state'] == 'skipped'


def test_windows_bootstrap_launcher_uses_file_argument():
    text = (ROOT / '极速一键安装_Windows.bat').read_text()
    assert 'powershell.exe -NoProfile -File "%~dp0scripts\\bootstrap.ps1"' in text
    assert '-Command' not in text
