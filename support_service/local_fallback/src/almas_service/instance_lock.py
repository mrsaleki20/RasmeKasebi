# -*- coding: utf-8 -*-
"""Cross-platform single-instance lock for the local support service."""
from __future__ import annotations

import os
from pathlib import Path


class AlreadyRunningError(RuntimeError):
    pass


class InstanceLock:
    def __init__(self, path):
        self.path = Path(path)
        self._handle = None
        self._windows = os.name == "nt"

    def acquire(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._handle = open(str(self.path), "a+b")
        self._handle.seek(0, os.SEEK_END)
        if self._handle.tell() == 0:
            self._handle.write(b"0")
            self._handle.flush()
        self._handle.seek(0)
        try:
            if self._windows:
                import msvcrt
                msvcrt.locking(self._handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (OSError, IOError):
            self._handle.close()
            self._handle = None
            raise AlreadyRunningError("یک نمونه دیگر از الماس سرویس در حال اجراست.")
        self._handle.seek(0)
        self._handle.truncate()
        self._handle.write(str(os.getpid()).encode("ascii"))
        self._handle.flush()
        return self

    def release(self):
        if not self._handle:
            return
        try:
            self._handle.seek(0)
            if self._windows:
                import msvcrt
                msvcrt.locking(self._handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
        finally:
            self._handle.close()
            self._handle = None

    def __enter__(self):
        return self.acquire()

    def __exit__(self, exc_type, exc, tb):
        self.release()
        return False
