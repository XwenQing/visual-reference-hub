import json
import os
from pathlib import Path
import plistlib
import subprocess
from types import SimpleNamespace

import httpx
import pytest

import local_service as service


def test_launch_agent_uses_current_code_shared_state_and_no_parent_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-secret-must-not-be-copied")
    monkeypatch.setenv("UNRELATED_TOKEN", "unrelated-fixture-secret")
    monkeypatch.setattr(service.shutil, "which", lambda name: "/Applications/Example App/codex")
    data, config, logs = tmp_path / "旧 数据", tmp_path / "私有 config/ai.json", tmp_path / "logs"
    value = service.build_plist(data, config, logs)
    restored = plistlib.loads(plistlib.dumps(value))
    assert restored["ProgramArguments"] == [service.sys.executable, str(service.ROOT / "app.py"), "--port", "8766"]
    assert restored["EnvironmentVariables"]["REFERENCE_HUB_DATA"] == str(data)
    assert restored["EnvironmentVariables"]["REFERENCE_HUB_CONFIG"] == str(config)
    assert "/Applications/Example App" in restored["EnvironmentVariables"]["PATH"]
    assert "fixture-secret" not in json.dumps(restored)
    assert restored["KeepAlive"] and restored["RunAtLoad"]


@pytest.mark.parametrize("status", sorted(service.ACTIVE))
def test_service_changes_refuse_active_jobs(monkeypatch, status):
    original_client = httpx.Client
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=[{"status": status}]))
    monkeypatch.setattr(service.httpx, "Client", lambda **kw: original_client(transport=transport, **kw))
    with pytest.raises(RuntimeError, match="运行中任务"):
        service.require_idle()


def test_service_changes_refuse_unreadable_job_list(monkeypatch):
    original_client = httpx.Client
    transport = httpx.MockTransport(lambda request: httpx.Response(403, text="private response"))
    monkeypatch.setattr(service.httpx, "Client", lambda **kw: original_client(transport=transport, **kw))
    with pytest.raises(RuntimeError, match="无法核对"):
        service.require_idle()


def test_failed_install_restores_existing_plist_without_deleting_state(tmp_path, monkeypatch):
    plist, logs = tmp_path / "LaunchAgents/hub.plist", tmp_path / "Logs"
    plist.parent.mkdir()
    original = plistlib.dumps({"Label": "old-config"})
    plist.write_bytes(original)
    data = tmp_path / "data"
    data.mkdir()
    job = data / "existing-job.json"
    job.write_text('{"status":"complete"}')
    config = tmp_path / "config/ai.json"
    calls = []
    monkeypatch.setattr(service, "service_paths", lambda: (plist, logs))
    monkeypatch.setattr(service, "loaded", lambda: False)
    monkeypatch.setattr(service, "port_available", lambda: True)
    def launchctl(*args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(service, "launchctl", launchctl)
    monkeypatch.setattr(service, "wait_ready", lambda: (_ for _ in ()).throw(RuntimeError("not ready")))
    with pytest.raises(RuntimeError, match="not ready"):
        service.install(data, config)
    assert plist.read_bytes() == original
    assert job.read_text() == '{"status":"complete"}'
    assert any(call[0] == "bootout" for call in calls)
    assert not config.exists()


def test_install_refuses_unmanaged_port_owner(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "loaded", lambda: False)
    monkeypatch.setattr(service, "port_available", lambda: False)
    monkeypatch.setattr(service, "launchctl", lambda *args, **kw: pytest.fail("Must not replace an unmanaged process"))
    with pytest.raises(RuntimeError, match="端口已被占用"):
        service.install(tmp_path, tmp_path / "ai.json")


def launch_result(code=0, error=""):
    return subprocess.CompletedProcess(["launchctl", "bootstrap"], code, "", error)


def test_bootstrap_retries_transient_teardown_error_then_succeeds(tmp_path, monkeypatch):
    results = iter([launch_result(5, "Bootstrap failed: 5: Input/output error"),
                    launch_result(5, "Bootstrap failed: 5: Input/output error"), launch_result()])
    calls, sleeps = [], []

    def launchctl(*args, **kwargs):
        calls.append((args, kwargs))
        return next(results)

    monkeypatch.setattr(service, "launchctl", launchctl)
    monkeypatch.setattr(service.time, "sleep", sleeps.append)
    monkeypatch.setattr(service, "domain", lambda: "gui/501")
    plist = tmp_path / "LaunchAgents/旧 config.plist"
    assert service.bootstrap(plist).returncode == 0
    assert calls == [(("bootstrap", "gui/501", str(plist)), {"check": False})] * 3
    assert sleeps == [0.5, 1.0]


@pytest.mark.parametrize("check", [True, False])
def test_bootstrap_retry_is_bounded(tmp_path, monkeypatch, check):
    calls, sleeps = [], []

    def launchctl(*args, **kwargs):
        calls.append(args)
        return launch_result(5, "Bootstrap failed: 5: Input/output error")

    monkeypatch.setattr(service, "launchctl", launchctl)
    monkeypatch.setattr(service.time, "sleep", sleeps.append)
    if check:
        with pytest.raises(RuntimeError, match="launchctl bootstrap 失败"):
            service.bootstrap(tmp_path / "hub.plist")
    else:
        assert service.bootstrap(tmp_path / "hub.plist", check=False).returncode == 5
    assert len(calls) == 4
    assert sleeps == list(service.BOOTSTRAP_RETRY_DELAYS)


@pytest.mark.parametrize("code,error", [
    (5, "Bootstrap failed: 5: Operation not permitted"),
    (1, "Bootstrap failed: 1: Input/output error"),
    (37, "Bootstrap failed: 37: Operation already in progress"),
])
def test_bootstrap_does_not_retry_other_failures(tmp_path, monkeypatch, code, error):
    calls = []

    def launchctl(*args, **kwargs):
        calls.append(args)
        return launch_result(code, error)

    monkeypatch.setattr(service, "launchctl", launchctl)
    monkeypatch.setattr(service.time, "sleep", lambda _: pytest.fail("Must not retry this failure"))
    with pytest.raises(RuntimeError, match="launchctl bootstrap 失败"):
        service.bootstrap(tmp_path / "hub.plist")
    assert len(calls) == 1


def test_install_retries_bootstrap_after_stopping_old_service(tmp_path, monkeypatch):
    plist, logs = tmp_path / "LaunchAgents/hub.plist", tmp_path / "Logs"
    plist.parent.mkdir()
    plist.write_bytes(plistlib.dumps({"Label": service.LABEL, "WorkingDirectory": "previous-path"}))
    results = iter([launch_result(5, "Bootstrap failed: 5: Input/output error"), launch_result()])
    calls, sleeps = [], []

    def launchctl(*args, **kwargs):
        calls.append(args)
        return next(results) if args[0] == "bootstrap" else launch_result()

    monkeypatch.setattr(service, "service_paths", lambda: (plist, logs))
    monkeypatch.setattr(service, "loaded", lambda: True)
    monkeypatch.setattr(service, "require_idle", lambda: None)
    monkeypatch.setattr(service, "launchctl", launchctl)
    monkeypatch.setattr(service.time, "sleep", sleeps.append)
    monkeypatch.setattr(service, "wait_ready", lambda: {"version": "test"})
    data, config = tmp_path, tmp_path / "existing ai.json"
    result = service.install(data, config)
    assert result["installed"] and result["loaded"]
    assert [call[0] for call in calls] == ["bootout", "bootstrap", "bootstrap"]
    assert sleeps == [0.5]
    installed = plistlib.loads(plist.read_bytes())
    assert installed["EnvironmentVariables"]["REFERENCE_HUB_DATA"] == str(data)
    assert installed["EnvironmentVariables"]["REFERENCE_HUB_CONFIG"] == str(config)


def test_failed_install_retries_bootstrap_when_restoring_running_service(tmp_path, monkeypatch):
    plist, logs = tmp_path / "LaunchAgents/hub.plist", tmp_path / "Logs"
    plist.parent.mkdir()
    original = plistlib.dumps({"Label": service.LABEL, "EnvironmentVariables": {
        "REFERENCE_HUB_DATA": str(tmp_path / "旧 数据"), "REFERENCE_HUB_CONFIG": str(tmp_path / "旧 ai.json")}})
    plist.write_bytes(original)
    data = tmp_path / "新 数据"
    data.mkdir()
    untouched_job = data / "existing-job.json"
    untouched_job.write_text('{"status":"complete"}')
    results = iter([launch_result(1, "Bootstrap failed: 1: Operation not permitted"),
                    launch_result(5, "Bootstrap failed: 5: Input/output error"), launch_result()])
    snapshots, calls, sleeps = [], [], []

    def launchctl(*args, **kwargs):
        calls.append(args)
        if args[0] == "bootstrap":
            snapshots.append(plist.read_bytes())
            return next(results)
        return launch_result()

    monkeypatch.setattr(service, "service_paths", lambda: (plist, logs))
    monkeypatch.setattr(service, "loaded", lambda: True)
    monkeypatch.setattr(service, "require_idle", lambda: None)
    monkeypatch.setattr(service, "launchctl", launchctl)
    monkeypatch.setattr(service.time, "sleep", sleeps.append)
    monkeypatch.setattr(service, "wait_ready", lambda: pytest.fail("Failed bootstrap must not wait for readiness"))
    with pytest.raises(RuntimeError, match="Operation not permitted"):
        service.install(data, tmp_path / "新 ai.json")
    assert plist.read_bytes() == original
    assert snapshots[0] != original
    assert snapshots[1:] == [original, original]
    assert [call[0] for call in calls] == ["bootout", "bootstrap", "bootout", "bootstrap", "bootstrap"]
    assert sleeps == [0.5]
    assert untouched_job.read_text() == '{"status":"complete"}'


def test_failed_rollback_reports_service_is_not_restored(tmp_path, monkeypatch):
    plist, logs = tmp_path / "LaunchAgents/hub.plist", tmp_path / "Logs"
    plist.parent.mkdir()
    original = plistlib.dumps({"Label": service.LABEL, "WorkingDirectory": "previous-path"})
    plist.write_bytes(original)
    results = iter([launch_result(1, "Bootstrap failed: 1: Operation not permitted")]
                   + [launch_result(5, "Bootstrap failed: 5: Input/output error")] * 4)
    calls, sleeps = [], []

    def launchctl(*args, **kwargs):
        calls.append(args)
        return next(results) if args[0] == "bootstrap" else launch_result()

    monkeypatch.setattr(service, "service_paths", lambda: (plist, logs))
    monkeypatch.setattr(service, "loaded", lambda: True)
    monkeypatch.setattr(service, "require_idle", lambda: None)
    monkeypatch.setattr(service, "launchctl", launchctl)
    monkeypatch.setattr(service.time, "sleep", sleeps.append)
    with pytest.raises(RuntimeError, match="原配置已恢复，但原服务未能重新启动") as raised:
        service.install(tmp_path, tmp_path / "ai.json")
    assert "Operation not permitted" in str(raised.value)
    assert isinstance(raised.value.__cause__, RuntimeError)
    assert plist.read_bytes() == original
    assert sum(call[0] == "bootstrap" for call in calls) == 5
    assert sleeps == list(service.BOOTSTRAP_RETRY_DELAYS)
