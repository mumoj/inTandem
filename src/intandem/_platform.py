"""OS-specific helpers for file locking, process checks, signals, and atomic moves.

Keeping platform branches here lets the rest of the package stay portable across
Linux, macOS, and native Windows without external dependencies.
"""

from __future__ import annotations

import ctypes
import os
import signal
import sys
import time
from pathlib import Path

_LOCK_OFFSET = 0x7FFF_0000
"""Byte offset used for Win32 LockFileEx so concurrent readers can still inspect byte 0."""

_LOCKFILE_FAIL_IMMEDIATELY = 0x0000_0001
_LOCKFILE_EXCLUSIVE_LOCK = 0x0000_0002
_ERROR_LOCK_VIOLATION = 33
_ERROR_IO_PENDING = 997
_ERROR_ACCESS_DENIED = 5
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_PROCESS_TERMINATE = 0x0001
_STILL_ACTIVE = 259
_PF_AVX2_INSTRUCTIONS_AVAILABLE = 40

_REPLACE_ATTEMPTS = 10
_REPLACE_DELAY = 0.02
_RENAME_ATTEMPTS = 20
_RENAME_DELAY = 0.05


if sys.platform == "win32":
    import msvcrt

    class _Overlapped(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_void_p),
            ("InternalHigh", ctypes.c_void_p),
            ("Offset", ctypes.c_uint32),
            ("OffsetHigh", ctypes.c_uint32),
            ("hEvent", ctypes.c_void_p),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _kernel32.LockFileEx.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.POINTER(_Overlapped),
    ]
    _kernel32.LockFileEx.restype = ctypes.c_int

    _kernel32.UnlockFileEx.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.POINTER(_Overlapped),
    ]
    _kernel32.UnlockFileEx.restype = ctypes.c_int

    _kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    _kernel32.OpenProcess.restype = ctypes.c_void_p

    _kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    _kernel32.GetExitCodeProcess.restype = ctypes.c_int

    _kernel32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    _kernel32.TerminateProcess.restype = ctypes.c_int

    _kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    _kernel32.CloseHandle.restype = ctypes.c_int

    _kernel32.QueryFullProcessImageNameW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_wchar_p,
        ctypes.POINTER(ctypes.c_uint32),
    ]
    _kernel32.QueryFullProcessImageNameW.restype = ctypes.c_int

    _kernel32.IsProcessorFeaturePresent.argtypes = [ctypes.c_uint32]
    _kernel32.IsProcessorFeaturePresent.restype = ctypes.c_int
else:
    import fcntl


def lock_file_nonblocking(fd: int) -> None:
    """Acquire an exclusive non-blocking lock on ``fd``, raising ``BlockingIOError`` if held."""
    if sys.platform == "win32":
        handle = msvcrt.get_osfhandle(fd)
        overlapped = _Overlapped(Offset=_LOCK_OFFSET)
        ok = _kernel32.LockFileEx(
            handle,
            _LOCKFILE_EXCLUSIVE_LOCK | _LOCKFILE_FAIL_IMMEDIATELY,
            0,
            1,
            0,
            ctypes.byref(overlapped),
        )
        if not ok:
            err = ctypes.get_last_error()
            if err in (_ERROR_LOCK_VIOLATION, _ERROR_IO_PENDING):
                raise BlockingIOError(err, "lock already held")
            raise ctypes.WinError(err)
    else:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def unlock_file(fd: int) -> None:
    """Release an exclusive lock previously acquired with ``lock_file_nonblocking``."""
    if sys.platform == "win32":
        handle = msvcrt.get_osfhandle(fd)
        overlapped = _Overlapped(Offset=_LOCK_OFFSET)
        _kernel32.UnlockFileEx(handle, 0, 1, 0, ctypes.byref(overlapped))
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)


def pid_alive(pid: int) -> bool:
    """Return ``True`` if a process with ``pid`` currently exists."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
        try:
            code = ctypes.c_uint32(0)
            if not _kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == _STILL_ACTIVE
        finally:
            _kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def terminate_pid(pid: int) -> bool:
    """Terminate ``pid``, returning ``True`` if the signal or termination succeeded."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        handle = _kernel32.OpenProcess(_PROCESS_TERMINATE, False, pid)
        if not handle:
            return False
        try:
            return bool(_kernel32.TerminateProcess(handle, 1))
        finally:
            _kernel32.CloseHandle(handle)
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return False
    return True


def process_image_name(pid: int) -> str | None:
    """Return the executable path for ``pid`` on Windows, or ``None`` if unavailable."""
    if sys.platform != "win32" or pid <= 0:
        return None
    handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        size = ctypes.c_uint32(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not _kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return None
        return buffer.value
    finally:
        _kernel32.CloseHandle(handle)


def has_avx2_windows() -> bool:
    """Return whether this Windows CPU advertises AVX2 support."""
    if sys.platform != "win32":
        return True
    return bool(_kernel32.IsProcessorFeaturePresent(_PF_AVX2_INSTRUCTIONS_AVAILABLE))


def append_private(path: Path, data: bytes) -> None:
    """Append ``data`` to ``path`` with 0600 permissions on POSIX and binary mode on Windows."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0)
    descriptor = os.open(path, flags, 0o600)
    try:
        os.write(descriptor, data)
    finally:
        os.close(descriptor)


def replace_file(source: Path, target: Path) -> None:
    """Atomically replace ``target`` with ``source``, retrying transient Windows sharing locks."""
    if sys.platform != "win32":
        source.replace(target)
        return
    for attempt in range(_REPLACE_ATTEMPTS):
        try:
            source.replace(target)
            return
        except PermissionError:
            if attempt == _REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(_REPLACE_DELAY)


def rename_dir(source: Path, target: Path) -> Path:
    """Rename ``source`` to ``target``, retrying brief Windows handle teardown delays."""
    if sys.platform != "win32":
        return source.rename(target)
    for attempt in range(_RENAME_ATTEMPTS):
        try:
            return source.rename(target)
        except PermissionError:
            if attempt == _RENAME_ATTEMPTS - 1:
                raise
            time.sleep(_RENAME_DELAY)
    return source.rename(target)


def same_directory(actual: str | None, expected: str) -> bool:
    """Return ``True`` if an event's directory matches ``expected`` (or is unset)."""
    if actual is None or actual == expected:
        return True
    if sys.platform == "win32":
        return os.path.normcase(os.path.normpath(actual)) == os.path.normcase(
            os.path.normpath(expected)
        )
    return False
