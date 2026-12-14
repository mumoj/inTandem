"""Process and file-lock helpers whose implementation differs on Windows.

On POSIX these wrap ``os.kill(pid, 0)`` and ``fcntl.flock``. On Windows
``os.kill`` with any signal terminates the target, so liveness checks go
through ``OpenProcess``/``GetExitCodeProcess`` instead, locks use
``msvcrt.locking``, and child process trees are bound to a job object.
"""

from __future__ import annotations

import os
import sys
from typing import IO

WINDOWS = sys.platform == "win32"

_LOCK_OFFSET = 1 << 30
"""Windows locks one byte far past EOF so the lock file's contents stay readable."""


def pid_alive(pid: int) -> bool:
    """Return True if ``pid`` names a running process (or one we may not inspect)."""
    if sys.platform == "win32":
        return _win_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def image_name(pid: int) -> str | None:
    """Return the lowercase executable stem of ``pid`` on Windows, or ``None`` if unknown."""
    if sys.platform == "win32":
        return _win_image_name(pid)
    return None


def try_lock(stream: IO[str]) -> bool:
    """Take a non-blocking exclusive lock on ``stream``. Returns False if another holds it.

    The OS drops the lock when the process exits, so a crash never leaves it held.
    """
    fd = stream.fileno()
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def unlock(stream: IO[str]) -> None:
    fd = stream.fileno()
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        return
    import fcntl

    fcntl.flock(fd, fcntl.LOCK_UN)


class ProcessTree:
    """Windows job object holding a child process and everything it spawns.

    npm installs ``opencode`` as a ``.cmd`` shim, so the PID ``Popen`` returns
    belongs to ``cmd.exe`` and terminating it would orphan the real server.
    ``terminate()`` ends the whole tree; with ``kill_on_close`` the tree also
    dies when this process exits, which stands in for Linux's ``PR_SET_PDEATHSIG``.
    Processes the child starts before ``attach`` returns are not captured.
    On POSIX every method is a no-op.
    """

    def __init__(self, *, kill_on_close: bool) -> None:
        self._job: int | None = None
        if sys.platform == "win32":
            self._job = _win_create_job(kill_on_close)

    def attach(self, pid: int) -> None:
        if sys.platform == "win32" and self._job is not None:
            _win_assign(self._job, pid)

    def terminate(self) -> bool:
        """End every process in the tree. Returns False when there is no job to end."""
        if sys.platform == "win32" and self._job is not None:
            return _win_kernel32().TerminateJobObject(self._job, 1) != 0
        return False

    def close(self) -> None:
        if sys.platform == "win32" and self._job is not None:
            _win_kernel32().CloseHandle(self._job)
            self._job = None


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes
    from functools import cache

    _PROCESS_TERMINATE = 0x0001
    _PROCESS_SET_QUOTA = 0x0100
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _STILL_ACTIVE = 259
    _ERROR_ACCESS_DENIED = 5
    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000

    class _BasicLimits(ctypes.Structure):
        _fields_ = (
            ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
            ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        )

    class _IoCounters(ctypes.Structure):
        _fields_ = tuple(
            (name, ctypes.c_ulonglong)
            for name in (
                "ReadOperationCount",
                "WriteOperationCount",
                "OtherOperationCount",
                "ReadTransferCount",
                "WriteTransferCount",
                "OtherTransferCount",
            )
        )

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = (
            ("BasicLimitInformation", _BasicLimits),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        )

    @cache
    def _win_kernel32() -> ctypes.WinDLL:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        k32.QueryFullProcessImageNameW.argtypes = (
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        )
        k32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.SetInformationJobObject.argtypes = (
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
        )
        k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        k32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
        return k32

    def _win_alive(pid: int) -> bool:
        k32 = _win_kernel32()
        handle = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
        try:
            code = wintypes.DWORD()
            if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == _STILL_ACTIVE
        finally:
            k32.CloseHandle(handle)

    def _win_image_name(pid: int) -> str | None:
        k32 = _win_kernel32()
        handle = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return None
        try:
            size = wintypes.DWORD(32768)
            buffer = ctypes.create_unicode_buffer(size.value)
            if not k32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                return None
            name = buffer.value.rsplit("\\", 1)[-1].lower()
            return name.removesuffix(".exe")
        finally:
            k32.CloseHandle(handle)

    def _win_create_job(kill_on_close: bool) -> int:
        k32 = _win_kernel32()
        job = k32.CreateJobObjectW(None, None)
        if not job:
            raise ctypes.WinError(ctypes.get_last_error())
        if kill_on_close:
            limits = _ExtendedLimits()
            limits.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            ok = k32.SetInformationJobObject(
                job,
                _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(limits),
                ctypes.sizeof(limits),
            )
            if not ok:
                error = ctypes.get_last_error()
                k32.CloseHandle(job)
                raise ctypes.WinError(error)
        return int(job)

    def _win_assign(job: int, pid: int) -> None:
        k32 = _win_kernel32()
        handle = k32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not k32.AssignProcessToJobObject(job, handle):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            k32.CloseHandle(handle)
