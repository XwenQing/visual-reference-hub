from __future__ import annotations

import importlib.util
import json
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

import app as hub
import art_collector_routes as routes
import local_service
from art_collector import scheduler
from art_collector.config import Config
from art_collector.service import AlreadyRunningError, RunCancelled
from art_collector.storage import FileLock

ROOT = Path(__file__).resolve().parents[1]


def test_windows_schedule_and_service_task_are_utf16le_bom(tmp_path, monkeypatch):
    config_root = ROOT / 'art_collector_bundle'
    data = tmp_path / 'state'
    data.mkdir()
    schedule_result = scheduler.schedule(config_root / 'config/pipeline.json', '09:00', os_name='windows',
        data_dir=data, root=config_root, output_dir=tmp_path / 'daily', runner=Mock(return_value=subprocess.CompletedProcess([],0)))
    schedule_bytes = Path(schedule_result['artifact_path']).read_bytes()
    assert schedule_bytes.startswith(b'\xff\xfe')
    schedule_xml = schedule_bytes.decode('utf-16')
    assert 'encoding="UTF-16"' in schedule_xml
    ET.fromstring(schedule_result['artifact'])

    service_dir = tmp_path / 'service'
    monkeypatch.setattr(local_service, 'windows_directory', lambda: service_dir)
    monkeypatch.setattr(local_service, 'windows_running', lambda: False)
    monkeypatch.setattr(local_service, 'port_available', lambda: True)
    monkeypatch.setattr(local_service, 'windows_task', lambda *a, **k: None)
    monkeypatch.setattr(local_service, 'wait_ready', lambda: {'version': '0.19.0'})
    local_service.install_windows(tmp_path / 'data', tmp_path / 'config.json', data)
    service_bytes = (service_dir / 'service-task.xml').read_bytes()
    assert service_bytes.startswith(b'\xff\xfe')
    service_xml = service_bytes.decode('utf-16')
    assert 'encoding="UTF-16"' in service_xml
    ET.fromstring(local_service.windows_artifacts(tmp_path / 'data', tmp_path / 'config.json')['service-task.xml'])


def test_schedule_health_windows_and_macos_and_status_is_subprocess_free(tmp_path, monkeypatch):
    data = tmp_path / 'data'
    data.mkdir()
    monkeypatch.setenv('ART_COLLECTOR_DATA_DIR', str(data))
    monkeypatch.setenv('ART_COLLECTOR_ROOT', str(ROOT / 'art_collector_bundle'))
    calls = []
    def powershell(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, json.dumps({'State':'Ready','Enabled':True,
            'NextRunTime':'2026-12-05T09:00:00','LastRunTime':'2026-12-04T09:00:00','LastTaskResult':0}), '')
    monkeypatch.setattr(routes.sys, 'platform', 'win32')
    monkeypatch.setattr(routes.subprocess, 'run', powershell)
    with TestClient(hub.app) as client:
        win_response = client.get('/api/art-collector/schedule/health?refresh=1')
    assert win_response.status_code == 200
    win = win_response.json()
    assert win['native_os'] == 'windows' and win['os_task']['state'] == 'Ready'
    assert win['os_task']['last_result_meaning'] == 'success'
    assert calls[0][0:4] == ['powershell','-NoProfile','-NonInteractive','-Command']
    assert calls[0][4].find(scheduler.LABEL) >= 0

    monkeypatch.setattr(routes.sys, 'platform', 'darwin')
    monkeypatch.setattr(routes.subprocess, 'run', lambda argv, **kwargs: subprocess.CompletedProcess(argv,0,'state = waiting\n',''))
    with TestClient(hub.app) as client:
        mac_response = client.get('/api/art-collector/schedule/health?refresh=1')
    assert mac_response.status_code == 200
    mac = mac_response.json()
    assert mac['native_os'] == 'macos' and mac['os_task']['exists'] is True
    assert mac['os_task']['state'] == 'waiting'

    # The status path may read this cached value but must never query launchctl.
    from art_collector.eagle_client import EagleClient
    monkeypatch.setattr(EagleClient, 'healthcheck', lambda self: {'online':False,'folders_complete':False})
    monkeypatch.setattr(hub, 'eagle_status', lambda: {'available':False})
    forbidden = Mock(side_effect=AssertionError('status spawned an OS query'))
    monkeypatch.setattr(routes.subprocess, 'run', forbidden)
    with TestClient(hub.app) as client:
        response = client.get('/api/art-collector/status')
    assert response.status_code == 200
    assert response.json()['schedule']['os_health']['native_os'] == 'macos'
    forbidden.assert_not_called()


def test_setup_verify_and_setup_codex_staged_recovery(tmp_path, monkeypatch):
    data = tmp_path / 'data'
    monkeypatch.setenv('ART_COLLECTOR_DATA_DIR', str(data))
    monkeypatch.setenv('ART_COLLECTOR_ROOT', str(ROOT / 'art_collector_bundle'))
    routes._schedule_health_cache = None
    with TestClient(hub.app) as client:
        response = client.get('/api/art-collector/setup/verify')
    assert response.status_code == 200
    stages = response.json()['stages']
    assert [s['id'] for s in stages] == ['app','dependencies','background_service','mcp','daily_task','eagle','platforms','download_path']
    assert all({'state','detail','error_code','next_action','checked_at'} <= set(s) for s in stages)

    schedule_config = Config(ROOT / 'art_collector_bundle', data)
    schedule_view = routes.schedule_status(schedule_config)
    assert schedule_view['defaults']['limit'] == 12 and schedule_view['saved_at'] is None
    (data / 'schedule_override.json').write_text('{}', encoding='utf-8')
    assert routes.schedule_status(schedule_config)['saved_at']

    spec = importlib.util.spec_from_file_location('setup_codex_step3', ROOT / 'scripts/setup_codex.py')
    setup = importlib.util.module_from_spec(spec); spec.loader.exec_module(setup)
    monkeypatch.setattr(setup, 'codex_readiness', lambda *a, **k: {'detail':'就绪','ready':True})
    monkeypatch.setattr(setup, 'codex_binary', lambda: '/usr/bin/codex')
    monkeypatch.setattr(setup.sys, 'platform', 'darwin')
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path / 'home'))
    monkeypatch.setenv('REFERENCE_HUB_DATA', str(tmp_path / 'setup-data'))
    monkeypatch.setattr(setup.subprocess, 'run', Mock(side_effect=[subprocess.CompletedProcess([],0),subprocess.CompletedProcess([],1)]))
    args = setup.parser().parse_args([])
    result = setup.setup(args)
    assert result['schedule']['limit'] == 12
    states = {s['id']:s['state'] for s in result['stages']}
    assert states['mcp'] == 'ok' and states['background_service'] == 'failed'
    assert states['daily_task'] == 'unknown' and result['configured'] is False


def test_async_auto_run_lifecycle_worker_owns_app_and_cancel(tmp_path, monkeypatch):
    instances = []
    class FakeApp:
        def __init__(self):
            self.config = SimpleNamespace(data_dir=tmp_path, root=ROOT / 'art_collector_bundle')
            self.eagle = SimpleNamespace(client=SimpleNamespace(close=lambda: None))
            instances.append((self, threading.get_ident()))
        def close(self): pass
        def auto_run(self, **kwargs):
            kwargs['progress_callback']({'stage':'discovery','current_platform':'pixiv'})
            event = kwargs['cancel_event']
            while not event.wait(.01):
                pass
            raise RunCancelled('cancelled')
    monkeypatch.setattr(routes, '_get_app', lambda *a, **k: FakeApp())
    with TestClient(hub.app) as client:
        started = client.post('/api/art-collector/auto-run/start', json={'platforms':['pixiv'],'limit':1}).json()
        run_id = started['run_id']
        progress = client.get(f'/api/art-collector/auto-run/{run_id}').json()
        assert progress['state'] in {'queued','running'}
        assert client.get('/api/art-collector/auto-run/active').json()['run_id'] == run_id
        assert client.post(f'/api/art-collector/auto-run/{run_id}/cancel').status_code == 200
        for _ in range(100):
            progress = client.get(f'/api/art-collector/auto-run/{run_id}').json()
            if progress['state'] == 'cancelled':
                break
            time.sleep(.01)
    assert progress['state'] == 'cancelled'
    worker_app, worker_thread = next((app, tid) for app, tid in instances if tid != threading.get_ident())
    assert worker_app is not None
    assert Path(tmp_path, 'runs', run_id + '.progress.json').is_file()


def test_async_terminal_result_has_preview_without_local_path(tmp_path, monkeypatch):
    class FakeApp:
        def __init__(self):
            self.config = SimpleNamespace(data_dir=tmp_path, root=ROOT / 'art_collector_bundle')
            self.eagle = SimpleNamespace(client=SimpleNamespace(close=lambda: None))
        def close(self): pass
        def auto_run(self, **kwargs):
            kwargs['progress_callback']({'state':'running','stage':'import'})
            return {'run_id':kwargs['run_id'],'outcome':'success','status':'completed',
                    'imported_items':[{'local_path':str(tmp_path / 'staging' / kwargs['run_id'] / 'image.jpg'),
                                       'name':'image.jpg'}],
                    'funnel':{'discovered':1,'downloaded':1,'inspected':1,'passed':1,'imported_verified':1},
                    'platform_breakdown':[]}
    monkeypatch.setattr(routes, '_get_app', lambda *a, **k: FakeApp())
    with TestClient(hub.app) as client:
        started = client.post('/api/art-collector/auto-run/start', json={'platforms':['pixiv'],'limit':1}).json()
        run_id = started['run_id']
        for _ in range(300):
            response = client.get(f'/api/art-collector/auto-run/{run_id}')
            progress = response.json()
            if progress['state'] in {'completed','failed','cancelled'}:
                break
            time.sleep(.005)
        assert progress['state'] == 'completed'
        item = progress['result']['imported_items'][0]
        assert item['preview_url'] == f"/api/art-collector/files/{run_id}/image.jpg"
        assert 'local_path' not in item


def test_auto_run_shared_lock_conflict_and_stale_progress(tmp_path, monkeypatch, capsys):
    data = tmp_path / 'data'; data.mkdir()
    config = Config(ROOT / 'art_collector_bundle', data)
    app = __import__('art_collector.service', fromlist=['Application']).Application(config)
    lock = FileLock(data / '.auto_run.lock'); lock.__enter__()
    try:
        with pytest.raises(AlreadyRunningError):
            app.auto_run(platforms=['pixiv'], limit=1)
        # The same lock protects CLI/scheduled runs as well as service calls.
        from art_collector.cli import main
        assert main(['--root', str(ROOT / 'art_collector_bundle'), '--data-dir', str(data),
                     'auto-run', '--limit', '1']) == 11
        assert json.loads(capsys.readouterr().out)['error_code'] == 'already_running'
    finally:
        lock.__exit__(None,None,None)
        app.close(); app.eagle.client.close()
    assert routes._progress_read(data, 'never-created') is None
    path = data / 'runs' / 'run_stale.progress.json'; path.parent.mkdir(parents=True, exist_ok=True)
    old = '2000-01-01T00:00:00+00:00'
    path.write_text(json.dumps({'run_id':'run_stale','state':'running','updated_at':old}), encoding='utf-8')
    assert routes._progress_read(data, 'run_stale')['state'] == 'interrupted'

    class FakeApp:
        def __init__(self):
            self.config = SimpleNamespace(data_dir=data)
            self.eagle = SimpleNamespace(client=SimpleNamespace(close=lambda: None))
        def close(self): pass
    monkeypatch.setattr(routes, '_get_app', lambda *a, **k: FakeApp())
    from fastapi.testclient import TestClient
    with FileLock(data / '.auto_run.lock'):
        with TestClient(hub.app) as client:
            response = client.post('/api/art-collector/auto-run/start', json={'platforms':['pixiv'],'limit':1})
    assert response.status_code == 409
    assert response.json()['error']['error_code'] == 'already_running'

