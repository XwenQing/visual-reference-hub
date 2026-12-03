import io
import subprocess
import sys
from pathlib import Path

import pytest

import file_lock


def test_lock_contends_across_processes_and_releases(tmp_path):
    path = tmp_path / '含 空格.lock'
    program = ('from pathlib import Path; from file_lock import lock_file; import sys; '
               'f=Path(sys.argv[1]).open("a+b"); lock_file(f, blocking=False)')
    with path.open('a+b') as handle:
        file_lock.lock_file(handle)
        result = subprocess.run([sys.executable, '-c', program, str(path)], capture_output=True)
        assert result.returncode != 0
        assert b'BlockingIOError' in result.stderr
        file_lock.unlock_file(handle)
        result = subprocess.run([sys.executable, '-c', program, str(path)], capture_output=True)
        assert result.returncode == 0, result.stderr


def test_windows_locks_first_byte_and_normalizes_contention(monkeypatch):
    class Windows:
        LK_NBLCK = 2
        LK_UNLCK = 0

        @staticmethod
        def locking(fd, mode, count):
            assert handle.tell() == 0
            assert count == 1
            if mode == 2:
                raise PermissionError(13, 'locked')

    handle = io.BytesIO()
    handle.fileno = lambda: 9
    monkeypatch.setattr(file_lock, '_windows', True)
    monkeypatch.setattr(file_lock, 'msvcrt', Windows)
    with pytest.raises(BlockingIOError):
        file_lock.lock_file(handle, blocking=False)
    assert len(handle.getvalue()) >= 1
    file_lock.unlock_file(handle)


def test_windows_does_not_hide_unrelated_io_errors(monkeypatch):
    class Windows:
        LK_NBLCK = 2

        @staticmethod
        def locking(*args):
            raise OSError(9, 'bad file descriptor')

    handle = io.BytesIO(b'x')
    handle.fileno = lambda: 9
    monkeypatch.setattr(file_lock, '_windows', True)
    monkeypatch.setattr(file_lock, 'msvcrt', Windows)
    with pytest.raises(OSError) as exc:
        file_lock.lock_file(handle, blocking=False)
    assert not isinstance(exc.value, BlockingIOError)
