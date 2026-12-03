import asyncio
import json
from pathlib import Path

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import pytest
from starlette.testclient import TestClient

import desktop


@pytest.fixture(autouse=True)
def isolate_desktop_environment(monkeypatch):
    monkeypatch.setattr(desktop.os, 'environ', desktop.os.environ.copy())


def test_platform_state_directories_are_outside_the_install(tmp_path):
    assert desktop.state_directory('darwin', tmp_path, {}) == tmp_path / 'Library/Application Support/VisualReferenceHub'
    assert desktop.state_directory('win32', tmp_path, {'LOCALAPPDATA': str(tmp_path / '用户')}) == tmp_path / '用户/VisualReferenceHub'
    assert desktop.state_directory('linux', tmp_path, {}) == tmp_path / '.local/share/VisualReferenceHub'
    assert desktop.state_directory('darwin', tmp_path, {'REFERENCE_HUB_HOME': str(tmp_path / '自定义')}) == tmp_path / '自定义'


def test_bootstrap_preserves_explicit_settings(tmp_path, monkeypatch):
    monkeypatch.setenv('REFERENCE_HUB_HOME', str(tmp_path))
    monkeypatch.setenv('REFERENCE_HUB_DATA', str(tmp_path / '原图'))
    monkeypatch.delenv('REFERENCE_HUB_CONFIG', raising=False)
    assert desktop.configure_environment() == tmp_path
    assert desktop.os.environ['REFERENCE_HUB_DATA'] == str(tmp_path / '原图')
    assert desktop.os.environ['REFERENCE_HUB_CONFIG'] == str(tmp_path / 'config/ai.json')


def test_mcp_configuration_uses_argument_array_and_no_secrets(tmp_path):
    entry = tmp_path / '安装 有空格/desktop.py'
    python = tmp_path / '运行时/python.exe'
    config = desktop.mcp_configuration(tmp_path, python, entry)
    server = json.loads(json.dumps(config, ensure_ascii=False))['mcpServers']['visual-reference-hub']
    assert server['command'] == str(python)
    assert server['args'] == ['-B', '-X', 'utf8', str(entry), '--mcp']
    assert server['env'] == {'REFERENCE_HUB_HOME': str(tmp_path)}


def test_console_python_preserves_virtual_environment_symlinks(tmp_path, monkeypatch):
    base = tmp_path / 'base-python'
    base.touch()
    venv = tmp_path / 'venv/bin/python'
    venv.parent.mkdir(parents=True)
    venv.symlink_to(base)
    monkeypatch.setattr(desktop.sys, 'executable', str(venv))
    assert desktop.console_python() == venv


@pytest.mark.parametrize('record', [
    {'url': 'http://example.com', 'instance_id': 'a' * 32},
    {'url': 'http://127.0.0.1:8766/private', 'instance_id': 'a' * 32},
    {'url': 'http://user:pass@127.0.0.1:8766', 'instance_id': 'a' * 32},
    {'url': 'http://127.0.0.1:8766', 'instance_id': 'invalid'},
    {},
])
def test_discovery_never_reuses_untrusted_origins(tmp_path, record):
    (tmp_path / 'runtime.json').write_text(json.dumps(record), encoding='utf-8')
    assert desktop.discover_instance(tmp_path) is None


def test_discovery_checks_instance_identity(tmp_path):
    record = {'url': 'http://127.0.0.1:8767', 'instance_id': 'a' * 32}
    (tmp_path / 'runtime.json').write_text(json.dumps(record), encoding='utf-8')
    def reply(request):
        assert str(request.url) == record['url'] + '/api/desktop'
        return httpx.Response(200, json={'app': 'visual-reference-hub-desktop', 'instance_id': 'b' * 32})
    with httpx.Client(transport=httpx.MockTransport(reply)) as client:
        assert desktop.discover_instance(tmp_path, client) is None


def test_gateway_lifespan_mcp_and_local_origin_guard(tmp_path, monkeypatch):
    monkeypatch.setenv('REFERENCE_HUB_HOME', str(tmp_path))
    desktop.configure_environment()
    application = desktop.create_application(tmp_path, 8767, 'a' * 32)
    with TestClient(application, base_url='http://127.0.0.1:8767') as client:
        assert client.get('/api/desktop').json()['mcp_url'] == 'http://127.0.0.1:8767/mcp/'
        assert client.get('/').status_code == 200
        assert client.get('/desktop').status_code == 200
        assert 'MCP 接入' in client.get('/').text
        assert '--mcp' in client.get('/desktop/mcp.json').text
        assert client.get('/api/desktop', headers={'host': 'evil.example'}).status_code == 403
        assert client.get('/api/desktop', headers={'origin': 'https://evil.example'}).status_code == 403
        initialized = client.post('/mcp/', headers={'Accept': 'application/json, text/event-stream'}, json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
            'params': {'protocolVersion': '2025-11-25', 'capabilities': {}, 'clientInfo': {'name': 'pytest', 'version': '1'}},
        })
        assert initialized.status_code == 200, initialized.text
        assert initialized.json()['result']['serverInfo']['name'] == 'visual-reference-hub'


def test_stop_requires_instance_and_refuses_active_jobs(tmp_path, monkeypatch):
    import app
    monkeypatch.setattr(app, 'DATA', tmp_path / 'data')
    app.DATA.mkdir()
    application = desktop.create_application(tmp_path, 8767, 'a' * 32)
    stopped = []
    application.state.shutdown = lambda: stopped.append(True)
    with TestClient(application, base_url='http://127.0.0.1:8767') as client:
        assert client.post('/desktop/stop').status_code == 403
        record = app.DATA / ('1' * 32)
        record.mkdir()
        (record / 'job.json').write_text(json.dumps({'status': 'downloading'}), encoding='utf-8')
        headers = {'X-Reference-Instance': 'a' * 32}
        assert client.post('/desktop/stop', headers=headers).status_code == 409
        assert not stopped
        (record / 'job.json').write_text(json.dumps({'status': 'complete'}), encoding='utf-8')
        assert client.post('/desktop/stop', headers=headers).status_code == 200
        assert stopped == [True]


def test_concurrent_launch_waits_for_existing_backend(tmp_path, monkeypatch):
    sequence = iter([None, 'http://127.0.0.1:8767'])
    monkeypatch.setattr(desktop, 'discover_instance', lambda *args: next(sequence))
    class Child:
        def poll(self):
            return None
        def wait(self):
            return 0
    children = []
    def spawn(command, **kwargs):
        children.append((command, kwargs))
        return Child()
    monkeypatch.setattr(desktop.subprocess, 'Popen', spawn)
    monkeypatch.setattr(desktop, 'available_port', lambda: 8767)
    assert desktop.ensure_service(tmp_path) == 'http://127.0.0.1:8767'
    assert len(children) == 1
    assert '--serve' in children[0][0]
    assert children[0][1]['stdout'] is not None


def test_failed_backend_has_bounded_startup(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop, 'discover_instance', lambda *args: None)
    monkeypatch.setattr(desktop, 'available_port', lambda: 8767)
    class Child:
        def poll(self):
            return 2
    monkeypatch.setattr(desktop.subprocess, 'Popen', lambda *args, **kwargs: Child())
    with pytest.raises(RuntimeError, match='启动失败'):
        desktop.ensure_service(tmp_path)


def test_huaban_launcher_uses_a_separate_user_profile(tmp_path, monkeypatch):
    chrome = tmp_path / '程序 有空格/chrome.exe'
    monkeypatch.setattr(desktop, 'find_chrome', lambda: chrome, raising=False)
    connected = iter([False, True])
    monkeypatch.setattr(desktop, 'chrome_connected', lambda: next(connected), raising=False)
    class FreePort:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def bind(self, *args):
            pass
    monkeypatch.setattr(desktop.socket, 'socket', FreePort)
    commands = []
    monkeypatch.setattr(desktop.subprocess, 'Popen', lambda command, **kwargs: commands.append(command))
    desktop.start_huaban_browser(tmp_path)
    assert commands[0][0] == str(chrome)
    assert '--remote-debugging-address=127.0.0.1' in commands[0]
    assert f'--user-data-dir={tmp_path / "browser-bridge/huaban-profile"}' in commands[0]
    assert commands[0][-1] == 'https://huaban.com/'


def test_changing_build_cannot_silently_reuse_an_old_backend(tmp_path):
    record = {'url': 'http://127.0.0.1:8767', 'instance_id': 'a' * 32}
    (tmp_path / 'runtime.json').write_text(json.dumps(record), encoding='utf-8')
    result = {'app': 'visual-reference-hub-desktop', 'instance_id': 'a' * 32,
              'state_key': desktop.state_key(tmp_path), 'build_id': 'older-build'}
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=result))) as client:
        with pytest.raises(RuntimeError, match='其他版本'):
            desktop.discover_instance(tmp_path, client)
        assert desktop.discover_instance(tmp_path, client, check_build=False) == record['url']


def test_stop_refuses_a_visual_worker_before_external_job_exists(tmp_path, monkeypatch):
    import app
    monkeypatch.setattr(app, 'DATA', tmp_path)
    monkeypatch.setattr(app, 'VISUAL_RESULTS', {'1' * 32: (0, {'status': 'running'})})
    application = desktop.create_application(tmp_path, 8767, 'a' * 32)
    with TestClient(application, base_url='http://127.0.0.1:8767') as client:
        assert client.post('/desktop/stop', headers={'X-Reference-Instance': 'a' * 32}).status_code == 409


def test_stop_does_not_succeed_while_a_disconnected_process_keeps_runtime_open(tmp_path, monkeypatch):
    from file_lock import lock_file, unlock_file
    monkeypatch.setattr(desktop, 'discover_instance', lambda *args, **kwargs: None)
    clock = iter([0, 20])
    monkeypatch.setattr(desktop.time, 'monotonic', lambda: next(clock))
    with (tmp_path / 'service.lock').open('a+b') as live:
        lock_file(live)
        try:
            with pytest.raises(RuntimeError, match='尚未退出'):
                desktop.stop_service(tmp_path)
        finally:
            unlock_file(live)


def test_live_stdio_client_can_stop_its_owned_backend_without_leaving_a_zombie(tmp_path):
    environment = {name: value for name, value in desktop.os.environ.items()
                   if not name.startswith(('REFERENCE_HUB_', 'OPENAI_', 'HUABAN_BROWSER_'))}
    environment.update(REFERENCE_HUB_HOME=str(tmp_path))
    entry = Path(desktop.__file__).resolve()
    command = [desktop.sys.executable, '-X', 'utf8', str(entry), '--stop']

    async def exercise():
        parameters = StdioServerParameters(command=desktop.sys.executable,
            args=['-X', 'utf8', str(entry), '--mcp'], env=environment)
        try:
            async with stdio_client(parameters) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    stopped = await asyncio.to_thread(desktop.subprocess.run, command,
                        env=environment, capture_output=True, text=True, encoding='utf-8', timeout=16)
                    assert stopped.returncode == 0, stopped.stderr
                    # Stopping the backend must not forcibly terminate its MCP host.
                    assert (await session.list_tools()).tools
        finally:
            await asyncio.to_thread(desktop.subprocess.run, command, env=environment,
                capture_output=True, timeout=16)

    asyncio.run(exercise())


def test_windows_job_object_permission_error_falls_back_to_scheduler_and_cleans_up(tmp_path, monkeypatch):
    sequence = iter([None, 'http://127.0.0.1:8768'])
    monkeypatch.setattr(desktop, 'discover_instance', lambda *args: next(sequence))
    monkeypatch.setattr(desktop, 'available_port', lambda: 8768)
    monkeypatch.setattr(desktop.sys, 'platform', 'win32', raising=False)
    popen_calls = []

    def deny_breakaway(command, **kwargs):
        popen_calls.append((command, kwargs))
        raise PermissionError(13, 'Access is denied')

    scheduled = []
    deleted = []
    monkeypatch.setattr(desktop.subprocess, 'Popen', deny_breakaway)
    monkeypatch.setattr(desktop, '_launch_via_windows_scheduler',
                        lambda command, directory, log_path: scheduled.append((command, directory, log_path)) or 'VisualReferenceHub-Serve-test')
    monkeypatch.setattr(desktop, '_delete_windows_scheduler_task', lambda name: deleted.append(name))

    assert desktop.ensure_service(tmp_path) == 'http://127.0.0.1:8768'
    assert len(popen_calls) == 1
    assert popen_calls[0][1]['creationflags'] & 0x01000000
    assert len(scheduled) == 1
    assert '--home' in scheduled[0][0]
    assert deleted == ['VisualReferenceHub-Serve-test']
