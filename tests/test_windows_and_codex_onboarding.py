"""v0.19 portability contracts. All state is synthetic; native commands are mocked."""
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import shlex
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock
import xml.etree.ElementTree as ET

import httpx
import pytest
from fastapi.testclient import TestClient

import app as hub
import art_collector_routes as routes
from art_collector import cli, platform_auth as auth, scheduler
from art_collector.config import Config, DEFAULT_AUTO_RUN, saved_auto_run
from art_collector.storage import atomic_json
import codex_integration as codex
import local_service as service

ROOT = Path(__file__).resolve().parents[1]
NS = {'t': 'http://schemas.microsoft.com/windows/2004/02/mit/task'}


def load_setup():
    spec = importlib.util.spec_from_file_location('setup_codex_test', ROOT / 'scripts/setup_codex.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv('ART_COLLECTOR_DATA_DIR', str(tmp_path / 'state'))
    monkeypatch.setenv('REFERENCE_HUB_DATA', str(tmp_path / 'data'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'Local AppData'))
    monkeypatch.delenv('ART_COLLECTOR_ROOT', raising=False)
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path / 'home'))
    monkeypatch.setattr(codex, 'codex_binary', lambda: None)
    return Config(ROOT / 'art_collector_bundle', tmp_path / 'state')


@pytest.mark.parametrize('platform', ['darwin', 'win32', 'linux'])
def test_browser_override_is_first_and_must_be_a_regular_file(tmp_path, monkeypatch, platform):
    executable = tmp_path / 'Custom Browser'
    executable.touch()
    monkeypatch.setattr(auth.shutil, 'which', lambda name: None)
    monkeypatch.setattr(auth, '_regular_file', lambda p: p == executable)
    assert auth.find_chrome_executable(platform, {'REFERENCE_HUB_CHROME_PATH': str(executable)}) == executable


def test_browser_override_rejects_directory_and_symlink(tmp_path, monkeypatch):
    executable = tmp_path / 'real'
    executable.touch()
    link = tmp_path / 'link'
    link.symlink_to(executable)
    monkeypatch.setattr(auth.shutil, 'which', lambda name: None)
    for candidate in (tmp_path, link, tmp_path / 'missing'):
        assert auth.find_chrome_executable('linux', {'REFERENCE_HUB_CHROME_PATH': str(candidate)}) is None


@pytest.mark.parametrize('suffix', ['Google Chrome.app/Contents/MacOS/Google Chrome', 'Microsoft Edge.app/Contents/MacOS/Microsoft Edge'])
def test_macos_browser_discovery(suffix, monkeypatch):
    expected = Path('/Applications') / suffix
    monkeypatch.setattr(auth, '_regular_file', lambda path: path == expected)
    assert auth.find_chrome_executable('darwin', {}) == expected


@pytest.mark.parametrize('base,suffix', [
    ('ProgramFiles', 'Google/Chrome/Application/chrome.exe'),
    ('ProgramFiles(x86)', 'Google/Chrome/Application/chrome.exe'),
    ('LOCALAPPDATA', 'Google/Chrome/Application/chrome.exe'),
    ('ProgramFiles(x86)', 'Microsoft/Edge/Application/msedge.exe'),
    ('ProgramFiles', 'Microsoft/Edge/Application/msedge.exe'),
])
def test_windows_installed_browser_discovery(tmp_path, monkeypatch, base, suffix):
    env = {base: str(tmp_path)}
    expected = tmp_path / suffix
    expected.parent.mkdir(parents=True)
    expected.touch()
    monkeypatch.setattr(auth.shutil, 'which', lambda name: None)
    assert auth.find_chrome_executable('win32', env) == expected


@pytest.mark.parametrize('platform,name', [('win32', 'chrome'), ('win32', 'msedge'),
                                            ('linux', 'google-chrome'), ('linux', 'chromium'),
                                            ('linux', 'chromium-browser'), ('linux', 'microsoft-edge')])
def test_path_browser_discovery(tmp_path, monkeypatch, platform, name):
    expected = tmp_path / name
    expected.touch()
    monkeypatch.setattr(auth.shutil, 'which', lambda binary: str(expected) if binary == name else None)
    assert auth.find_chrome_executable(platform, {}) == expected


@pytest.mark.parametrize('profile,accepted', [(r'c:\USERS\Artist\profile\.', True),
                                            (r'C:\Users\Artist\other', False),
                                            (r'C:\Users\Artist\profile-extra', False)])
def test_windows_cdp_matches_only_the_exact_case_normalized_profile(monkeypatch, profile, accepted):
    browser = object.__new__(auth._Browser)
    browser.profile, browser.port = r'C:\Users\Artist\Profile', 9336
    browser._json = Mock(return_value={'webSocketDebuggerUrl': 'ws://127.0.0.1:9336/devtools/browser/test'})
    cdp = Mock()
    cdp.call.return_value = {'arguments': ['--user-data-dir=' + profile]}
    monkeypatch.setattr(auth, '_CDP', lambda *a: cdp)
    monkeypatch.setattr(auth.sys, 'platform', 'win32')
    if accepted:
        assert browser.verify()
    else:
        with pytest.raises(RuntimeError):
            browser.verify()
    cdp.close.assert_called_once()


def test_windows_background_auth_hides_console_and_preserves_chrome_monkeypatch(isolated, tmp_path, monkeypatch):
    executable = tmp_path / 'chrome.exe'
    executable.touch()
    monkeypatch.setattr(auth, 'CHROME', executable)
    monkeypatch.setattr(auth, '_active', {})
    monkeypatch.setattr(auth._Browser, 'verify', Mock(side_effect=[httpx.ConnectError('offline'), {}]))
    popen = Mock()
    monkeypatch.setattr(auth.subprocess, 'Popen', popen)
    monkeypatch.setattr(auth.sys, 'platform', 'win32')
    monkeypatch.setattr(auth.os, 'chmod', Mock(side_effect=PermissionError('Windows ACL')))
    auth._browser(isolated, launch=True)
    assert popen.call_args.args[0][0] == str(executable)
    assert '--no-startup-window' in popen.call_args.args[0]
    assert popen.call_args.kwargs['creationflags'] == 0x08000000


def test_windows_service_wrappers_and_xml_are_hidden_and_credential_free(isolated, monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', 'do-not-copy-this-key')
    artifacts = service.windows_artifacts(isolated.data_dir.parent / 'data', isolated.data_dir.parent / 'config/ai.json', isolated.data_dir)
    cmd, vbs = artifacts['run-hub.cmd'], artifacts['run-hub.vbs']
    assert 'DisableDelayedExpansion' in cmd and 'PYTHONUTF8=1' in cmd
    for name in ('REFERENCE_HUB_DATA', 'REFERENCE_HUB_CONFIG', 'ART_COLLECTOR_DATA_DIR', 'HUABAN_BROWSER_CDP_PORT=9335'):
        assert name in cmd
    assert 'WScript.Shell' in vbs and ', 0, False' in vbs
    assert 'do-not-copy' not in json.dumps(artifacts)
    task = ET.fromstring(artifacts['service-task.xml'])
    assert task.find('t:Triggers/t:LogonTrigger', NS) is not None
    assert task.findtext('t:Actions/t:Exec/t:Command', namespaces=NS) == 'wscript.exe'
    assert task.findtext('t:Principals/t:Principal/t:RunLevel', namespaces=NS) == 'LeastPrivilege'
    assert service.windows_command('install', Path('task.xml')) == ['schtasks', '/Create', '/TN', 'VisualReferenceHub', '/XML', 'task.xml', '/F']


@pytest.mark.parametrize('action,flag', [('status', '/Query'), ('start', '/Run'), ('stop', '/End'), ('uninstall', '/Delete')])
def test_windows_task_commands_use_arrays_without_shell(monkeypatch, action, flag):
    run = Mock(return_value=subprocess.CompletedProcess([], 0, '', ''))
    monkeypatch.setattr(service.subprocess, 'run', run)
    service.windows_task(action)
    assert run.call_args.args[0][:2] == ['schtasks', flag]
    assert run.call_args.kwargs['creationflags'] == 0x08000000
    assert not run.call_args.kwargs.get('shell')


@pytest.mark.parametrize('bad', ['bad%PATH%', 'bad!path', 'bad&whoami', 'bad"path', 'bad\npath', 'bad|path', 'bad^path', 'bad<path', 'bad\x00path'])
def test_windows_service_rejects_script_metacharacters(isolated, monkeypatch, bad):
    monkeypatch.setattr(service, 'ROOT', Path(bad))
    with pytest.raises(ValueError):
        service.windows_artifacts(isolated.data_dir, isolated.data_dir / 'ai.json')


def test_windows_install_rollback_retains_files_and_data(isolated, monkeypatch):
    directory = service.windows_directory()
    directory.mkdir(parents=True)
    originals = {'run-hub.cmd': b'old cmd', 'run-hub.vbs': b'old vbs', 'service-task.xml': b'old xml'}
    for name, content in originals.items():
        (directory / name).write_bytes(content)
    isolated.data_dir.mkdir()
    keep = isolated.data_dir / 'keep.json'
    keep.write_text('keep')
    monkeypatch.setattr(service, 'windows_running', lambda: False)
    monkeypatch.setattr(service, 'port_available', lambda: True)
    calls = []
    monkeypatch.setattr(service, 'windows_task', lambda action, *a, **kw: calls.append(action))
    monkeypatch.setattr(service, 'wait_ready', Mock(side_effect=RuntimeError('health failed')))
    with pytest.raises(RuntimeError):
        service.install_windows(isolated.data_dir, isolated.data_dir / 'ai.json')
    assert {name: (directory / name).read_bytes() for name in originals} == originals
    assert keep.read_text() == 'keep'
    assert calls.count('install') == 2


def test_windows_install_writes_unicode_vbs_and_starts_the_registered_task(isolated, monkeypatch):
    monkeypatch.setattr(service, 'windows_running', lambda: False)
    monkeypatch.setattr(service, 'port_available', lambda: True)
    task = Mock()
    monkeypatch.setattr(service, 'windows_task', task)
    monkeypatch.setattr(service, 'wait_ready', lambda: {'version': '0.19.0'})
    result = service.install_windows(isolated.data_dir, isolated.data_dir / 'ai.json')
    vbs = service.windows_directory() / 'run-hub.vbs'
    assert vbs.read_bytes().startswith(b'\xff\xfe')
    assert ', 0, False' in vbs.read_text(encoding='utf-16')
    assert result['loaded'] and result['installed']
    assert [call.args[0] for call in task.call_args_list] == ['install', 'start']


def test_windows_worker_stops_only_its_child_handle_and_cleans_runtime_state(isolated, monkeypatch):
    monkeypatch.setattr(service, 'port_available', lambda: True)
    child = Mock()
    child.poll.return_value = None
    popen = Mock(return_value=child)
    monkeypatch.setattr(service.subprocess, 'Popen', popen)
    monkeypatch.setattr(service.time, 'sleep', lambda seconds: (service.windows_directory() / 'stop.request').touch())
    service.windows_serve()
    child.terminate.assert_called_once()
    child.wait.assert_called_once_with(timeout=15)
    child.kill.assert_not_called()
    assert popen.call_args.kwargs['creationflags'] == 0x08000000
    assert not (service.windows_directory() / 'worker.json').exists()
    assert not (service.windows_directory() / 'stop.request').exists()


def test_windows_stop_refuses_to_signal_when_jobs_are_active(isolated, monkeypatch):
    service.windows_directory().mkdir(parents=True)
    monkeypatch.setattr(service, 'windows_running', lambda: True)
    monkeypatch.setattr(service, 'require_idle', Mock(side_effect=RuntimeError('运行中任务')))
    monkeypatch.setattr(service, 'windows_task', Mock(side_effect=AssertionError('Must not terminate')))
    with pytest.raises(RuntimeError, match='运行中任务'):
        service.windows_stop()
    assert not (service.windows_directory() / 'stop.request').exists()


@pytest.mark.parametrize('action', ['install', 'status', 'start', 'restart', 'stop', 'uninstall'])
def test_windows_service_lifecycle_uses_task_scheduler(isolated, monkeypatch, action, capsys):
    directory = service.windows_directory()
    directory.mkdir(parents=True)
    for name in ('service-task.xml', 'run-hub.cmd', 'run-hub.vbs'):
        (directory / name).write_text('synthetic')
    isolated.data_dir.mkdir()
    calls = []
    monkeypatch.setattr(service.sys, 'platform', 'win32')
    monkeypatch.setattr(service, 'windows_running', lambda: False)
    monkeypatch.setattr(service, 'port_available', lambda: True)
    monkeypatch.setattr(service, 'windows_task', lambda action, *a, **kw: calls.append(action) or subprocess.CompletedProcess([], 0, '', ''))
    monkeypatch.setattr(service, 'service_health', lambda: {'version': '0.19.0'})
    monkeypatch.setattr(service, 'wait_ready', lambda: {'version': '0.19.0'})
    monkeypatch.setattr(service.sys, 'argv', ['local_service.py', action, '--data', str(isolated.data_dir)])
    assert service.main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result.get('url', service.BASE_URL) == service.BASE_URL
    assert action in calls or (action == 'restart' and 'stop' in calls and 'start' in calls)
    if action == 'uninstall':
        assert isolated.data_dir.is_dir()
        assert not (directory / 'run-hub.cmd').exists()


def test_macos_optional_collector_data_is_passed_without_parent_secrets(isolated):
    env = service.build_plist(Path('/data'), Path('/config'), Path('/logs'), isolated.data_dir)['EnvironmentVariables']
    assert env['ART_COLLECTOR_DATA_DIR'] == str(isolated.data_dir)


@pytest.mark.parametrize('target', ['macos', 'windows'])
def test_schedule_preferences_survive_reload_and_drive_native_launchers(isolated, target, tmp_path):
    prefs = {'platforms': ['pinterest', 'pixiv'], 'limit': 83, 'target_folder_id': 'folder_123',
             'query': '人物 "构图" & 色彩 %PATH%'}
    runner = Mock(return_value=subprocess.CompletedProcess([], 0, '', ''))
    result = scheduler.schedule(isolated.root / 'config/pipeline.json', '08:10,21:20', os_name=target,
                                data_dir=isolated.data_dir, root=isolated.root,
                                output_dir=tmp_path / 'schedule', runner=runner, **prefs)
    assert saved_auto_run(isolated.data_dir) == prefs
    reloaded = Config(isolated.root, isolated.data_dir)
    assert reloaded.auto_run == prefs
    assert reloaded.pipeline['schedule']['runs'] == ['08:10', '21:20']
    artifact = Path(result['artifact_path']).read_text(encoding='utf-16' if target == 'windows' else 'utf-8')
    if target == 'macos':
        arguments = plistlib.loads(artifact.encode())['ProgramArguments']
        assert arguments[arguments.index('--limit') + 1] == '83'
        assert '--use-saved-prefs' in arguments
    else:
        wrapper = (isolated.data_dir / 'schedule-run.cmd').read_text()
        assert '--limit 83 --use-saved-prefs' in wrapper
        assert prefs['query'] not in wrapper
    assert runner.call_count == (2 if target == 'macos' else 1)


@pytest.mark.parametrize('bad', [{'platforms': ['unsupported']}, {'platforms': []}, {'limit': True},
                                  {'limit': 0}, {'limit': 101}, {'target_folder_id': '../escape'},
                                  {'query': 'x' * 501}, {'query': 'line\nfeed'}, {'query': 'null\x00'}])
def test_invalid_schedule_preferences_never_write_or_execute(isolated, tmp_path, bad):
    runner = Mock()
    with pytest.raises(ValueError):
        scheduler.schedule(isolated.root / 'config/pipeline.json', '09:00', 'windows',
                           data_dir=isolated.data_dir, root=isolated.root, runner=runner, **bad)
    runner.assert_not_called()
    assert not isolated.data_dir.exists()


def test_schedule_partial_update_keeps_other_preferences_and_dry_run_is_readonly(isolated, tmp_path):
    original = {'platforms': ['pixiv'], 'limit': 71, 'query': '背光', 'target_folder_id': 'folder1'}
    atomic_json(isolated.data_dir / 'schedule_override.json', {'auto_run': original})
    before = (isolated.data_dir / 'schedule_override.json').read_bytes()
    result = scheduler.schedule(isolated.root / 'config/pipeline.json', '09:00', 'windows', True,
                                data_dir=isolated.data_dir, root=isolated.root, limit=72)
    assert result['auto_run'] == dict(original, limit=72)
    assert (isolated.data_dir / 'schedule_override.json').read_bytes() == before
    assert not (isolated.data_dir / 'schedule-run.cmd').exists()


@pytest.mark.parametrize('override', [[], ['--limit', '22'], ['--query', 'override'], ['--platforms', 'weibo'], ['--target-folder-id', 'other']])
def test_cli_auto_run_uses_saved_preferences_with_explicit_overrides(isolated, override):
    original = {'platforms': ['pixiv'], 'limit': 79, 'query': '光影', 'target_folder_id': 'target'}
    atomic_json(isolated.data_dir / 'schedule_override.json', {'auto_run': original})
    run = Mock(return_value={'status': 'completed', 'compliance_status': {'captcha_or_ban_detected': False}})
    app = SimpleNamespace(config=isolated, auto_run=run)
    result, code = cli.execute(cli.parser().parse_args(['auto-run', '--use-saved-prefs', *override]), app)
    expected = dict(original)
    if override:
        key = override[0][2:].replace('-', '_')
        expected[key] = int(override[1]) if key == 'limit' else [override[1]] if key == 'platforms' else override[1]
    assert run.call_args.kwargs == dict(expected, slot='manual', dry_run=False)
    assert code == 0


def test_cli_default_platforms_include_pinterest(isolated):
    run = Mock(return_value={'status': 'completed', 'compliance_status': {'captcha_or_ban_detected': False}})
    cli.execute(cli.parser().parse_args(['auto-run']), SimpleNamespace(config=isolated, auto_run=run))
    assert 'pinterest' in run.call_args.kwargs['platforms']


@pytest.mark.parametrize('target', ['macos', 'windows'])
def test_schedule_api_roundtrips_all_preferences_to_status(isolated, monkeypatch, target):
    from art_collector.eagle_client import EagleClient
    monkeypatch.setattr(EagleClient, 'healthcheck', lambda self: {'online': False})
    monkeypatch.setattr(EagleClient, 'list_items', lambda *a, **kw: [])
    native = 'darwin' if target == 'macos' else 'win32'
    monkeypatch.setattr(routes.sys, 'platform', native)
    def apply(config_path, times, **kwargs):
        return scheduler.schedule(config_path, times, runner=Mock(), **kwargs)
    monkeypatch.setattr(routes, 'schedule', apply)
    payload = {'times': '07:30,19:15', 'os': target, 'dry_run': False, 'platforms': ['pinterest', 'pixiv'],
               'limit': 98, 'target_folder_id': 'chosen-folder', 'query': '暖光 人物'}
    with TestClient(hub.app) as client:
        response = client.post('/api/art-collector/schedule', json=payload)
        assert response.status_code == 200
        response = client.get('/api/art-collector/status')
    assert response.status_code == 200
    value = response.json()['schedule']
    for key in ('platforms', 'limit', 'target_folder_id', 'query'):
        assert value[key] == payload[key]
    assert value['times'] == ['07:30', '19:15'] and value['installed']
    assert value['target_folder_name'] == ''


def test_saved_preferences_reject_symlink_inputs(isolated, tmp_path):
    isolated.data_dir.mkdir()
    external = tmp_path / 'external.json'
    atomic_json(external, {'auto_run': {'limit': 99}})
    (isolated.data_dir / 'schedule_override.json').symlink_to(external)
    assert saved_auto_run(isolated.data_dir) == DEFAULT_AUTO_RUN


@pytest.mark.parametrize('target', ['darwin', 'win32'])
def test_schedule_status_reads_installation_artifact_without_native_calls(isolated, monkeypatch, target):
    atomic_json(isolated.data_dir / 'schedule_override.json', {'auto_run': {'limit': 45, 'platforms': ['pinterest'], 'target_folder_id': 'folder'}})
    config = Config(isolated.root, isolated.data_dir)
    artifact = Path.home() / 'Library/LaunchAgents' / (scheduler.LABEL + '.plist') if target == 'darwin' else isolated.data_dir / 'art-collector-task.xml'
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_text('synthetic')
    eagle = SimpleNamespace(list_folders=lambda: [{'id': 'folder', 'name': '指定素材'}])
    monkeypatch.setattr(routes.sys, 'platform', target)
    monkeypatch.setattr(subprocess, 'run', Mock(side_effect=AssertionError('No native status subprocess allowed')))
    result = routes.schedule_status(config, eagle, True)
    assert result['installed'] is True and result['limit'] == 45
    assert result['target_folder_name'] == '指定素材'
    assert result['platforms'] == ['pinterest']
    assert set(result) >= {'times', 'timezone', 'native_os'}


@pytest.mark.parametrize('target', ['darwin', 'win32', 'linux'])
def test_onboarding_schema_is_local_only_and_redacts_all_details(isolated, monkeypatch, target):
    atomic_json(isolated.data_dir / 'schedule_override.json', {'auto_run': {'limit': 37, 'platforms': ['pinterest']}})
    monkeypatch.setenv('SYNTHETIC_API_TOKEN', 'hidden-secret-value')
    monkeypatch.setattr(hub, 'eagle_status', lambda: {'available': True, 'library_name': 'Library token=leaked hidden-secret-value'})
    monkeypatch.setattr(auth, 'get_all_status', lambda config: {'chrome_available': True, 'pixiv': {'logged_in': True, 'cookie': 'dont-return'}, 'weibo': {'logged_in': False}, 'xiaohongshu': {'online': True}})
    monkeypatch.setattr(hub.sys, 'platform', target)
    with TestClient(hub.app) as client:
        response = client.get('/api/onboarding/status')
        assert response.status_code == 200
        assert client.get('/api/onboarding/status', headers={'host': 'evil.example'}).status_code == 403
    body = response.json()
    assert body['version'] == '0.20.1'
    assert body['os'] == {'darwin': 'macos', 'win32': 'windows', 'linux': 'linux'}[target]
    assert body['root_dir'] == str(ROOT) and body['python_executable'] == sys.executable
    assert body['mcp_entry'] == str(ROOT / 'reference_mcp.py')
    assert set(body['codex_cli']) == {'installed', 'logged_in', 'detail', 'mcp_command'}
    assert set(body['auth']) == {'pixiv_logged_in', 'weibo_logged_in', 'xhs_online', 'chrome_available'}
    assert body['schedule']['limit'] == 37 and body['schedule']['platforms'] == ['pinterest']
    assert body['eagle']['online'] is True
    assert all(text not in response.text for text in ('leaked', 'hidden-secret-value', 'dont-return'))
    quote = '"' if target == 'win32' else "'"
    assert quote + sys.executable + quote in body['codex_cli']['mcp_command']
    assert body['install_commands']['windows_ps1'].startswith('irm https://raw.githubusercontent.com/')


def test_posix_mcp_command_roundtrips_spaces_and_single_quotes():
    root = Path("/Example App/Artist's Desk")
    executable = "/Python's Folder/python"
    command = shlex.split(codex.mcp_command(root, executable, 'darwin'))
    assert command == ['codex', *codex.mcp_arguments(root, executable)]


@pytest.mark.parametrize('returncode,output,logged_in', [(0, 'Logged in using ChatGPT secret=abc', True), (1, 'not logged in token=abc', False)])
def test_codex_login_probe_never_returns_child_output(monkeypatch, returncode, output, logged_in):
    monkeypatch.setattr(codex, 'codex_binary', lambda: 'codex')
    run = Mock(return_value=subprocess.CompletedProcess([], returncode, output, ''))
    monkeypatch.setattr(codex.subprocess, 'run', run)
    result = codex.codex_readiness(platform='win32')
    assert result['installed'] and result['logged_in'] == logged_in
    assert 'abc' not in json.dumps(result)
    assert run.call_args.kwargs['creationflags'] == 0x08000000


def test_setup_dry_run_json_has_no_side_effects(isolated, monkeypatch, capsys):
    setup = load_setup()
    monkeypatch.setattr(setup, 'codex_binary', lambda: 'codex')
    monkeypatch.setattr(setup.sys, 'platform', 'win32')
    monkeypatch.setattr(setup.subprocess, 'run', Mock(side_effect=AssertionError('Dry run must not spawn commands')))
    assert setup.main(['--dry-run', '--json', '--times', '21:00,09:00', '--limit', '60', '--platforms', 'pinterest,pixiv']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['schedule']['times'] == ['09:00', '21:00']
    assert result['schedule']['limit'] == 60 and result['dry_run']
    assert len(result['skill_copies']) == 4
    assert any(command[1:4] == ['mcp', 'add', 'visual-reference-hub'] for command in result['commands'])
    schedule = next(command for command in result['commands'] if 'install-schedule' in command)
    assert schedule[schedule.index('--platforms') + 1] == 'pinterest,pixiv'
    assert not isolated.data_dir.exists() and not Path.home().exists()


def test_setup_skip_flags_and_skill_copy_are_idempotent(isolated, monkeypatch):
    setup = load_setup()
    monkeypatch.setattr(setup, 'codex_binary', lambda: None)
    args = setup.parser().parse_args(['--skip-service', '--skip-schedule'])
    first = setup.setup(args)
    second = setup.setup(args)
    assert first['configured'] and second['configured']
    assert not first['commands']
    for path in first['skill_copies']:
        skill_name = Path(path).parent.name
        assert Path(path).read_bytes() == (ROOT / 'skills' / skill_name / 'SKILL.md').read_bytes()


def test_setup_cli_subprocess_dry_run_json(tmp_path):
    env = dict(os.environ, HOME=str(tmp_path), ART_COLLECTOR_DATA_DIR=str(tmp_path / 'state'), PYTHONUTF8='1')
    result = subprocess.run([sys.executable, str(ROOT / 'scripts/setup_codex.py'), '--dry-run', '--json'],
                            capture_output=True, text=True, env=env, check=True)
    assert json.loads(result.stdout)['dry_run'] is True
    assert not (tmp_path / '.codex').exists()


def test_installer_release_contracts_and_frontend_are_version_synced():
    import yaml
    workflow = yaml.safe_load((ROOT / '.github/workflows/desktop-installers.yml').read_text())
    jobs = workflow['jobs']
    assert jobs['release']['permissions'] == {'contents': 'write'}
    assert jobs['release']['needs'] == ['macos', 'windows']
    assert 'startsWith(github.ref' in jobs['release']['if']
    content = (ROOT / '.github/workflows/desktop-installers.yml').read_text()
    assert '0.12.0' not in content
    assert 'sha256sum --check' in content and 'gh release upload' in content
    for script in ('scripts/install.sh', 'scripts/install.ps1'):
        text = (ROOT / script).read_text()
        assert 'REFERENCE_HUB_INSTALL_DIR' in text
        assert 'requirements-mcp.txt' in text and 'setup_codex.py' in text
        assert '--ff-only' in text and '3.12' in text
    assert (ROOT / '一键配置Codex接入与每日自动搜集_macOS.command').stat().st_mode & 0o111
