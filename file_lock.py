"""Small cross-platform advisory locks; contention always raises BlockingIOError."""
from __future__ import annotations

import errno
import os
import time

_windows = os.name == 'nt'
if _windows:
    import msvcrt
else:
    import fcntl
    msvcrt = None


def lock_file(handle, blocking: bool = True) -> None:
    if not _windows:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        return
    # Windows locks byte ranges; keep the first byte present even in a new file.
    handle.seek(0, os.SEEK_END)
    if handle.tell() == 0:
        handle.write(b'\0')
        handle.flush()
    while True:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            return
        except OSError as exc:
            if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                raise
            if not blocking:
                raise BlockingIOError(exc.errno, 'File is locked') from None
            time.sleep(0.05)


def unlock_file(handle) -> None:
    if _windows:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
