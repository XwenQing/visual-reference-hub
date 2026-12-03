import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

import eagle_bridge


def test_eagle_state_write_does_not_open_windows_directory(tmp_path, monkeypatch):
    def forbidden(*args):
        raise AssertionError('Windows does not support POSIX directory fsync')
    monkeypatch.setattr(eagle_bridge, 'os', SimpleNamespace(name='nt', fsync=os.fsync, open=forbidden))
    path = tmp_path / '同步状态.json'
    eagle_bridge._save(path, {'note': '中文'})
    assert '中文' in path.read_text(encoding='utf-8')


def test_pid_probe_keeps_live_child_running_and_detects_exit():
    from process_utils import process_exists
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(15)'])
    try:
        assert process_exists(child.pid)
        assert child.poll() is None
    finally:
        child.terminate()
        child.wait(timeout=5)
    assert not process_exists(child.pid)
    assert not process_exists(-1)


def test_windows_workers_do_not_create_console_windows(monkeypatch):
    import process_utils
    monkeypatch.setattr(process_utils, 'os', SimpleNamespace(name='nt'))
    assert process_utils.quiet_subprocess() == {'creationflags': 0x08000000}
